"""Preserved methods: replaced while the file is checked, and stated with the ledger version."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml

from hydro_fetch.equivalence import divergence_ledger, method_pairs
from hydro_fetch.failures import ConfigurationError
from hydro_fetch.product.options import Registry, implementation, load_registry
from hydro_fetch.query import command
from hydro_fetch.query.config import schema_bytes
from hydro_fetch.query.request import Request, read_request, resolve_project

from .test_command import write_estate
from .test_request import entry, fetch, listing

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")

HERE = Path(__file__).parent
PAIRS = (
    method_pairs.Pair("pair-a", f"{__name__}:new_a", f"{__name__}:old_a"),
    method_pairs.Pair("pair-b", f"{__name__}:new_b", f"{__name__}:old_b"),
)


def new_a(values: list[float], **settings: Any) -> list[float]:
    raise AssertionError("the current method ran")


def old_a(values: list[float], *, upper: float, scale: float, extra: float) -> list[float]:
    return [min(value * scale, upper) + extra for value in values]


def new_b(values: list[float | None], **settings: Any) -> list[float]:
    raise AssertionError("the current method ran")


def old_b(values: list[float | None]) -> list[float]:
    return [0.0 if value is None else value for value in values]


def _number(**changes: Any) -> dict[str, Any]:
    return {"text": "an entry of a test", "type": "float", **changes}


def _contested(low: float, high: float) -> dict[str, Any]:
    return _number(contested={"range": [low, high]})


@pytest.fixture
def registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Registry:
    """The configuration tests' registry with two current options and their preserved ones."""
    monkeypatch.setattr(method_pairs, "load_pairs", lambda: PAIRS)
    raw = yaml.safe_load((HERE / "registry.yaml").read_text(encoding="utf-8"))
    estimator = raw["decisions"]["estimator"]["options"]
    fill = raw["decisions"]["fill"]["options"]
    ratio = {key: value for key, value in estimator["ratio"].items() if key not in ("settings", "known_issues")}
    estimator["new_a"] = {
        **ratio,
        "implementation": f"{__name__}:new_a",
        "settings": {
            "upper": _contested(10, 100),
            "scale": _number(default=2.0, ground="the current scale"),
            "flavour": _contested(0, 1),
        },
    }
    estimator["old_a"] = {
        **ratio,
        "implementation": f"{__name__}:old_a",
        "margins": {"input": {"cells": 0, "days_before": 0, "days_after": 1}},
        "settings": {
            "upper": _contested(10, 100),
            "scale": _number(default=1.0, ground="the old scale"),
            "extra": _contested(0, 1),
        },
    }
    for name in ("new_b", "old_b"):
        fill[name] = {**fill["missing"], "implementation": f"{__name__}:{name}"}
    path = tmp_path / "preserved.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return load_registry(path)


def two_entries(settings: Mapping[str, Any] | None = None, **changes: Any) -> dict[str, Any]:
    """An entry with a paired step that reads an entry with another."""
    base = entry(steps=[{"decision": "fill", "option": "new_b"}])
    rain = entry(steps=[{"decision": "estimator", "option": "new_a", "settings": settings or {"upper": 20}}])
    del rain["datasets"]
    rain["input"] = "base"
    return fetch(products={"base": base, "rain": rain}, **changes)


def resolve(
    folder: Path,
    data: Mapping[str, Any],
    registry: Registry,
    *,
    preserved: bool = True,
    settings: Mapping[str, Mapping[str, Any]] | None = None,
) -> Request:
    estate = write_estate(folder, data)
    return resolve_project(
        "demo",
        "demo",
        [listing()],
        estate=estate,
        machine="desk",
        registry=registry,
        pre_refactor_method=preserved,
        preserved_settings=settings,
    )


EXTRA = {"pair-a": {"extra": 0.5}}


def test_two_preserved_methods_are_resolved_run_and_read_back(tmp_path: Path, registry: Registry):
    made = resolve(tmp_path / "estate", two_entries(), registry, settings=EXTRA)
    saved = tmp_path / "request.json"
    made.save(saved)
    back = read_request(saved)

    ledger = {
        "version": divergence_ledger.load().version,
        "pairs": {"base": ["pair-b"], "rain": ["pair-a", "pair-b"]},
    }
    assert json.loads(back.configuration())["ledger"] == ledger
    (filled,), (scaled,) = back.steps("base"), back.steps("rain")
    assert (filled.option, scaled.option) == ("old_b", "old_a")
    # `flavour` is missing and only the current option has it; `scale` keeps the current default.
    assert scaled.settings == {"upper": 20.0, "scale": 2.0, "extra": 0.5}
    values = implementation(filled, registry=registry)([1.0, None, 30.0], **filled.settings)
    assert implementation(scaled, registry=registry)(values, **scaled.settings) == [2.5, 0.5, 20.5]
    # The margins are those of the preserved option.
    read = back.document["products"]["entries"]["rain"]["inputs"][0]["days"]
    assert read == ["2024-06-10", "2024-06-13"]


def test_without_the_argument_the_file_is_checked_as_stated(tmp_path: Path, registry: Registry):
    with pytest.raises(ConfigurationError, match="'flavour' is missing"):
        resolve(tmp_path, two_entries(), registry, preserved=False, settings=EXTRA)


def test_an_ordinary_request_states_no_ledger_and_a_run_without_a_pair_an_empty_list(
    tmp_path: Path, registry: Registry
):
    data = fetch(
        products={"rain": entry(steps=[{"decision": "estimator", "option": "ratio", "settings": {"upper": 20}}])}
    )
    ordinary = resolve(tmp_path / "ordinary", data, registry, preserved=False)
    preserved = resolve(tmp_path / "preserved", data, registry)

    assert "ledger" not in ordinary.document["products"]
    assert preserved.document["products"]["ledger"]["pairs"] == {"rain": []}
    stated = {key: value for key, value in preserved.document["products"].items() if key not in ("ledger", "digest")}
    assert stated == {key: value for key, value in ordinary.document["products"].items() if key != "digest"}


def test_every_fault_comes_in_one_message(tmp_path: Path, registry: Registry):
    data = two_entries({"upper": 20, "nobody": 1}, lost_days=[{"dataset": "no_such", "day": "2024-06-10"}])
    data["products"]["other"] = entry(steps=[{"decision": "estimator", "option": "ratio", "settings": {}}])

    with pytest.raises(ConfigurationError) as caught:
        resolve(tmp_path, data, registry)

    message = str(caught.value)
    for expected in (
        "entry 'rain', estimator=new_a: unknown setting 'nobody'",
        "replaced by the preserved estimator=old_a",
        "'extra' is missing",
        "no_such",
        # A step that is not replaced still needs its settings.
        "entry 'other', estimator=ratio",
        "'upper' is missing",
    ):
        assert expected in message
    assert "flavour" not in message


def test_the_schema_the_help_and_the_command_do_not_name_the_argument(capsys):
    with pytest.raises(SystemExit):
        command.main(["--help"])

    assert "preserved" not in capsys.readouterr().out
    assert b"pre_refactor" not in schema_bytes()
    assert "pre_refactor" not in Path(command.__file__).read_text(encoding="utf-8")
    assert "pre_refactor_method" in (resolve_project.__doc__ or "")
