"""What an option gives, and whether given products fit an option for a result."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import xarray as xr
import yaml

from hydro_fetch.product import options
from hydro_fetch.product.emit import Artifact, EmitError, FromRequest, RunContext, emit
from hydro_fetch.product.identity import MethodStep, SourceEntry
from hydro_fetch.product.options import (
    Kind,
    OptionRefused,
    RegistryError,
    check_products,
    follow_kind,
    load_registry,
    resolve,
)
from hydro_fetch.product.record import Retrieval
from hydro_fetch.product.relation import declare_relation
from tests.product.option_paths import ResultPath
from tests.product.test_add_without_edit import OPTIONS, REPO, _copy_package, _digests, _edit_yaml

RATE_INSTANT = {"kind": "rate", "time": "instant"}
RATE_PERIOD = {"kind": "rate", "time": "period"}
AMOUNT_PERIOD = {"kind": "amount", "time": "period"}
LEVEL_INSTANT = {"kind": "level", "time": "instant"}
LEVEL_PERIOD = {"kind": "level", "time": "period"}

SHARED = {
    "value_version": "1",
    "libraries": {
        "numpy": ["1.0"],
        "xarray": ["1.0"],
        "zarr": ["1.0"],
        "netcdf4": ["1.0"],
        "shapely": ["1.0"],
        "rioxarray": ["1.0"],
        "rasterio": ["1.0"],
        "pandas": ["1.0"],
        "pint": ["1.0"],
        "geopandas": ["1.0"],
        "eccodes": ["1.0"],
        "eccodeslib": ["1.0"],
        "pyproj": ["1.0"],
    },
}
UNITS = {"rate": "mm/h", "amount": "mm", "level": "m"}


def _product_option(**changes: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "text": "an entry of a test",
        "state": "supported",
        "gives": "product",
        "value_version": "1",
        "implementation": "json:dumps",
        "window_dependence": {"temporal": "independent", "spatial": "independent"},
        "margins": {"input": {"cells": 0, "days_before": 0, "days_after": 0}},
        "result_grid": {"input": "input"},
        "kinds": [{"accepts": {"input": AMOUNT_PERIOD}, "gives": AMOUNT_PERIOD}],
    }
    entry.update(changes)
    return entry


def _result_option(**changes: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "text": "an entry of a test",
        "state": "supported",
        "gives": "result",
        "value_version": "1",
        "implementation": "json:dumps",
        "roles": {"left": "at_most_one", "right": "at_most_one"},
        "kinds": [
            {"accepts": {"left": AMOUNT_PERIOD, "right": AMOUNT_PERIOD}},
            {"accepts": {"left": LEVEL_INSTANT, "right": LEVEL_INSTANT}},
        ],
        "vertical_datum": "accepted",
    }
    entry.update(changes)
    return entry


def _decision(**entries: Any) -> dict[str, Any]:
    return {"text": "an entry of a test", "owner": "test", "policy": "selection_required", "options": entries}


def _document(decisions: dict[str, Any] | None = None, datasets: dict[str, Any] | None = None) -> dict[str, Any]:
    shared = {**SHARED, "libraries": {name: list(versions) for name, versions in SHARED["libraries"].items()}}
    return {"decisions": decisions or {}, "datasets": datasets or {}, "shared": shared, "units": dict(UNITS)}


def _write(tmp_path: Path, document: dict[str, Any], name: str = "options") -> Path:
    path = tmp_path / f"{name}.yaml"
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return path


def _load(tmp_path: Path, decisions: dict[str, Any] | None = None) -> Any:
    return load_registry(_write(tmp_path, _document(decisions)))


def _refused(tmp_path: Path, document: dict[str, Any], match: str) -> None:
    with pytest.raises(RegistryError, match=match):
        load_registry(_write(tmp_path, document))


# What an option gives.


def test_a_result_option_reads_back_its_roles_kinds_datum_settings_issues_and_label(tmp_path):
    option = _result_option(
        vertical_datum="refused",
        value_version="agreement-3",
        settings={"amount": {"text": "an entry of a test", "type": "float", "contested": {"range": [0, 100]}}},
        known_issues=["needs two products"],
    )
    registry = _load(tmp_path, {"compare": _decision(score=option)})
    loaded = registry.decisions["compare"].options["score"]
    assert loaded.gives == "result"
    assert loaded.value_version == "agreement-3"
    assert dict(loaded.roles) == {"left": "at_most_one", "right": "at_most_one"}
    assert [dict(row.accepts) for row in loaded.kinds] == [
        {"left": Kind("amount", "period"), "right": Kind("amount", "period")},
        {"left": Kind("level", "instant"), "right": Kind("level", "instant")},
    ]
    assert [row.gives for row in loaded.kinds] == [None, None]
    assert loaded.vertical_datum == "refused"
    assert loaded.settings["amount"].type == "float"
    assert loaded.known_issues == ("needs two products",)
    assert loaded.margins == {}
    assert loaded.result_grid is None
    assert loaded.window_dependence == {}


def test_a_supported_option_without_gives_is_refused(tmp_path):
    entry = _product_option()
    del entry["gives"]
    _refused(tmp_path, _document({"d": _decision(o=entry)}), r"decisions\.d\.options\.o: missing gives")


@pytest.mark.parametrize("gives", ["nothing", 1, "results"])
def test_an_unknown_gives_is_refused(tmp_path, gives):
    entry = _product_option(gives=gives)
    _refused(tmp_path, _document({"d": _decision(o=entry)}), r"decisions\.d\.options\.o.*gives")


@pytest.mark.parametrize("key", ["roles", "kinds", "vertical_datum"])
def test_a_result_option_without_a_required_key_is_refused(tmp_path, key):
    entry = _result_option()
    del entry[key]
    _refused(tmp_path, _document({"d": _decision(o=entry)}), rf"decisions\.d\.options\.o: missing {key}")


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("margins", {"input": {"cells": 0, "days_before": 0, "days_after": 0}}),
        ("result_grid", "none"),
        ("window_dependence", {"temporal": "independent", "spatial": "independent"}),
        ("datum_from", "none"),
    ],
)
def test_a_result_option_states_none_of_the_product_facts(tmp_path, key, value):
    entry = _result_option(**{key: value})
    _refused(tmp_path, _document({"d": _decision(o=entry)}), rf"decisions\.d\.options\.o: unknown key\(s\) {key}")


def test_a_result_option_states_no_kind_of_its_outcome(tmp_path):
    entry = _result_option(kinds=[{"accepts": {"left": AMOUNT_PERIOD, "right": AMOUNT_PERIOD}, "gives": AMOUNT_PERIOD}])
    _refused(
        tmp_path, _document({"d": _decision(o=entry)}), r"decisions\.d\.options\.o\.kinds\[0\]: unknown key\(s\) gives"
    )


@pytest.mark.parametrize(("key", "value"), [("roles", {"input": "one"}), ("vertical_datum", "accepted")])
def test_a_product_option_states_no_result_facts(tmp_path, key, value):
    entry = _product_option(**{key: value})
    _refused(tmp_path, _document({"d": _decision(o=entry)}), rf"decisions\.d\.options\.o: unknown key\(s\) {key}")


def _all_any(**changes: Any) -> dict[str, Any]:
    entry = _result_option(
        roles={"left": "any_number", "right": "at_most_one"},
        kinds=[{"accepts": {"left": "any", "right": "any"}}],
        **changes,
    )
    return entry


def test_a_result_option_whose_roles_all_state_any_loads_without_a_datum_rule(tmp_path):
    entry = _all_any()
    del entry["vertical_datum"]
    registry = _load(tmp_path, {"d": _decision(o=entry)})
    assert registry.decisions["d"].options["o"].vertical_datum is None


def test_a_result_option_whose_roles_all_state_any_refuses_a_datum_rule(tmp_path):
    _refused(tmp_path, _document({"d": _decision(o=_all_any())}), r"vertical_datum")


# The number of products a role takes.


@pytest.mark.parametrize(
    ("count", "number", "fits"),
    [
        ("one", 0, False),
        ("one", 1, True),
        ("one", 2, False),
        ("at_most_one", 0, True),
        ("at_most_one", 1, True),
        ("at_most_one", 2, False),
        ("one_or_more", 0, False),
        ("one_or_more", 1, True),
        ("one_or_more", 3, True),
        ("any_number", 0, True),
        ("any_number", 3, True),
    ],
)
def test_a_role_takes_the_number_of_products_it_states(tmp_path, count, number, fits):
    entry = _result_option(
        roles={"left": count, "right": "any_number"},
        kinds=[{"accepts": {"left": AMOUNT_PERIOD, "right": AMOUNT_PERIOD}}],
    )
    registry = _load(tmp_path, {"d": _decision(fit=entry)})
    products = {"left": [AMOUNT_PERIOD] * number, "right": [AMOUNT_PERIOD]}
    if fits:
        assert check_products("d", "fit", products, registry=registry) is True
    else:
        with pytest.raises(OptionRefused) as refused:
            check_products("d", "fit", products, registry=registry)
        message = str(refused.value)
        assert "fit" in message and "left" in message and str(number) in message


def test_a_product_in_a_role_the_option_does_not_have_is_refused(tmp_path):
    registry = _load(tmp_path, {"compare": _decision(agreement=_result_option())})
    with pytest.raises(OptionRefused) as refused:
        check_products("compare", "agreement", {"middle": [AMOUNT_PERIOD]}, registry=registry)
    message = str(refused.value)
    assert "agreement" in message and "middle" in message


# The kinds a result option accepts.


def test_two_amounts_and_two_levels_fit_and_rain_beside_a_level_does_not(tmp_path):
    registry = _load(tmp_path, {"compare": _decision(agreement=_result_option())})
    fit = {"left": [AMOUNT_PERIOD], "right": [AMOUNT_PERIOD]}
    levels = {"left": [LEVEL_INSTANT], "right": [LEVEL_INSTANT]}
    assert check_products("compare", "agreement", fit, registry=registry) is True
    assert check_products("compare", "agreement", levels, registry=registry) is True
    mixed = {"left": [AMOUNT_PERIOD], "right": [LEVEL_INSTANT]}
    with pytest.raises(OptionRefused) as refused:
        check_products("compare", "agreement", mixed, registry=registry)
    message = str(refused.value)
    assert "left" in message and "right" in message and "amount" in message and "level" in message


@pytest.mark.parametrize(
    "accepts",
    [
        {"left": AMOUNT_PERIOD},
        {"left": AMOUNT_PERIOD, "right": AMOUNT_PERIOD, "middle": AMOUNT_PERIOD},
    ],
    ids=["leaves_a_role_out", "names_another_role"],
)
def test_a_row_must_name_every_role_and_no_other(tmp_path, accepts):
    entry = _result_option(kinds=[{"accepts": accepts}])
    _refused(tmp_path, _document({"d": _decision(o=entry)}), r"decisions\.d\.options\.o\.kinds\[0\]")


def test_two_rows_that_accept_the_same_facts_are_refused(tmp_path):
    row = {"accepts": {"left": AMOUNT_PERIOD, "right": AMOUNT_PERIOD}}
    entry = _result_option(kinds=[row, {"accepts": {"left": AMOUNT_PERIOD, "right": AMOUNT_PERIOD}}])
    _refused(tmp_path, _document({"d": _decision(o=entry)}), r"same facts")


def test_an_empty_role_is_not_matched(tmp_path):
    registry = _load(tmp_path, {"compare": _decision(agreement=_result_option())})
    assert check_products("compare", "agreement", {"left": [LEVEL_INSTANT]}, registry=registry) is True
    assert check_products("compare", "agreement", {"right": [AMOUNT_PERIOD]}, registry=registry) is True


def test_a_role_that_states_any_takes_a_level_beside_two_rainfall_products(tmp_path):
    entry = _result_option(
        roles={"left": "any_number", "right": "at_most_one"},
        kinds=[{"accepts": {"left": "any", "right": AMOUNT_PERIOD}}],
    )
    registry = _load(tmp_path, {"d": _decision(o=entry)})
    products = {"left": [RATE_INSTANT, AMOUNT_PERIOD, LEVEL_INSTANT], "right": [AMOUNT_PERIOD]}
    assert check_products("d", "o", products, registry=registry) is True


# The vertical datum of the products a result option takes.


def _agreement() -> dict[str, Any]:
    kinds = [
        {"accepts": {"left": AMOUNT_PERIOD, "right": AMOUNT_PERIOD}},
        {"accepts": {"left": LEVEL_INSTANT, "right": LEVEL_INSTANT}},
    ]
    roles = {"left": "at_most_one", "right": "at_most_one"}
    amount = {"amount": {"text": "an entry of a test", "type": "float", "contested": {"range": [0, 100]}}}
    return {
        "agreement_amount": _result_option(roles=roles, kinds=kinds, vertical_datum="accepted", settings=amount),
        "agreement": _result_option(
            roles=roles,
            kinds=kinds,
            vertical_datum="refused",
            settings={
                **amount,
                "percentage": {"text": "an entry of a test", "type": "float", "contested": {"range": [0, 100]}},
            },
        ),
    }


def test_agreement_amount_accepts_two_levels_with_a_datum_and_refuses_a_percentage(tmp_path):
    registry = _load(tmp_path, {"compare": _decision(**_agreement())})
    levels = {"left": [{**LEVEL_INSTANT, "datum": True}], "right": [{**LEVEL_INSTANT, "datum": True}]}
    assert check_products("compare", "agreement_amount", levels, registry=registry) is True
    step = resolve("compare", "agreement_amount", {"amount": 0.1}, registry=registry)
    assert step.settings == {"amount": 0.1}
    with pytest.raises(OptionRefused, match="percentage"):
        resolve("compare", "agreement_amount", {"amount": 0.1, "percentage": 10.0}, registry=registry)


def test_agreement_refuses_two_levels_with_a_datum_and_takes_residuals_and_rainfall(tmp_path):
    registry = _load(tmp_path, {"compare": _decision(**_agreement())})
    levels = {"left": [{**LEVEL_INSTANT, "datum": True}], "right": [{**LEVEL_INSTANT, "datum": True}]}
    with pytest.raises(OptionRefused) as refused:
        check_products("compare", "agreement", levels, registry=registry)
    message = str(refused.value)
    assert "agreement" in message and "datum" in message
    residuals = {"left": [LEVEL_INSTANT], "right": [LEVEL_INSTANT]}
    assert check_products("compare", "agreement", residuals, registry=registry) is True
    rain = {"left": [AMOUNT_PERIOD], "right": [AMOUNT_PERIOD]}
    assert check_products("compare", "agreement", rain, registry=registry) is True


def test_a_level_with_a_datum_in_a_role_that_states_any_is_not_refused_for_its_datum(tmp_path):
    entry = _result_option(
        roles={"left": "any_number", "right": "at_most_one"},
        kinds=[{"accepts": {"left": "any", "right": AMOUNT_PERIOD}}],
        vertical_datum="refused",
    )
    registry = _load(tmp_path, {"d": _decision(o=entry)})
    products = {"left": [{**LEVEL_INSTANT, "datum": True}], "right": [AMOUNT_PERIOD]}
    assert check_products("d", "o", products, registry=registry) is True


# The datum of a product a step gives.


def _mean() -> dict[str, Any]:
    return _product_option(
        datum_from="input",
        kinds=[
            {"accepts": {"input": LEVEL_INSTANT}, "gives": LEVEL_PERIOD},
            {"accepts": {"input": LEVEL_PERIOD}, "gives": LEVEL_PERIOD},
        ],
    )


def _tide() -> dict[str, Any]:
    return _product_option(
        datum_from="none",
        margins={
            "level": {"cells": 0, "days_before": 0, "days_after": 0},
            "prediction": {"cells": 0, "days_before": 0, "days_after": 0},
        },
        result_grid={"input": "level"},
        kinds=[
            {"accepts": {"level": LEVEL_INSTANT, "prediction": LEVEL_INSTANT}, "gives": LEVEL_PERIOD},
            {"accepts": {"level": LEVEL_PERIOD, "prediction": LEVEL_PERIOD}, "gives": LEVEL_PERIOD},
        ],
    )


def test_a_chain_of_three_options_follows_the_datum_through_the_registry_alone(tmp_path):
    registry = _load(tmp_path, {"reducer": _decision(mean=_mean()), "correction": _decision(tide=_tide())})
    fact = {**LEVEL_INSTANT, "datum": True}
    first = follow_kind("reducer", "mean", {"input": fact}, registry=registry)
    second = follow_kind("reducer", "mean", {"input": first}, registry=registry)
    third = follow_kind("correction", "tide", {"level": second, "prediction": LEVEL_PERIOD}, registry=registry)
    assert first == Kind("level", "period", True)
    assert second == Kind("level", "period", True)
    assert third == Kind("level", "period")
    other = follow_kind("correction", "tide", {"prediction": LEVEL_PERIOD, "level": second}, registry=registry)
    assert other == third


@pytest.mark.parametrize(
    ("changes", "match"),
    [
        ({}, r"decisions\.d\.options\.o: missing datum_from"),
        ({"datum_from": "elsewhere"}, r"decisions\.d\.options\.o\.datum_from"),
    ],
    ids=["no_statement", "another_role"],
)
def test_a_product_option_that_gives_a_level_states_where_its_datum_comes_from(tmp_path, changes, match):
    entry = _product_option(kinds=[{"accepts": {"input": LEVEL_INSTANT}, "gives": LEVEL_PERIOD}], **changes)
    _refused(tmp_path, _document({"d": _decision(o=entry)}), match)


def test_datum_from_on_an_option_that_gives_no_level_is_refused(tmp_path):
    entry = _product_option(datum_from="input")
    _refused(tmp_path, _document({"d": _decision(o=entry)}), r"decisions\.d\.options\.o: datum_from")


# No option code is imported by the function that answers a fit.


def test_check_products_reads_plain_facts_and_imports_no_option_code(tmp_path):
    entry = _result_option(implementation="no_such_module:no_such_function")
    registry = _load(tmp_path, {"compare": _decision(agreement=entry)})
    products = {"left": [AMOUNT_PERIOD], "right": [AMOUNT_PERIOD]}
    assert check_products("compare", "agreement", products, registry=registry) is True


# A result option is no step of a product.


def _registry_with_result(tmp_path: Path, monkeypatch) -> Path:
    document = _document({"compare": _decision(agreement=_result_option())})
    document["datasets"]["gauges"] = {
        "text": "an entry of a test",
        "state": "supported",
        "quantities": {"rain": {"kind": "amount", "time": "period", "closing_file": "same_day"}},
        "classes": ["grid"],
        "axes": ["valid_time"],
        "arose": "observed",
        "version": "1",
        "first_day": "2026-01-01",
        "grid": {"crs": "EPSG:4326", "x": [0, 1], "y": [0, 1], "nx": 2, "ny": 2},
    }
    path = _write(tmp_path, document)
    monkeypatch.setattr(options, "REGISTRY_PATH", path)
    return path


def test_emit_refuses_a_result_option_as_a_step_of_a_product_and_leaves_no_file(tmp_path, monkeypatch):
    _registry_with_result(tmp_path, monkeypatch)
    out = tmp_path / "out"
    out.mkdir()
    data = xr.Dataset({"rain": ("x", np.ones(3, dtype="float32"))})
    span = {"valid_time": ["2026-01-01T00:00Z", "2026-02-01T00:00Z"]}
    artifact = Artifact(data, out / "a.nc", "grid", "netcdf", span, span, ["rain"])
    step = MethodStep("compare", "agreement", produces=("rain",))
    retrieval = Retrieval(
        "https://example.org/unit.nc",
        "2026-02-02T00:00:00Z",
        10,
        "0" * 64,
        "gauges",
        "unit.nc",
        ("2026-01-01", "2026-02-01"),
        "coverage of the gauges",
        "mark-1",
    )
    origin = FromRequest(SourceEntry("gauges", "1", "observed"), [retrieval], [step], {})
    with pytest.raises(EmitError) as refused:
        emit(artifact, origin=origin, run_context=RunContext("code", "config"))
    assert "agreement" in str(refused.value)
    assert list(out.iterdir()) == []


def test_declare_relation_refuses_a_result_option_as_a_step(tmp_path):
    registry = _load(
        tmp_path, {"compare": _decision(agreement=_result_option()), "product": _decision(ratio=_product_option())}
    )
    product_step = resolve("product", "ratio", registry=registry)
    declared = declare_relation([product_step], registry=registry)
    assert declared.window_dependence == {"temporal": "independent", "spatial": "independent"}
    result_step = resolve("compare", "agreement", registry=registry)
    with pytest.raises(OptionRefused) as refused:
        declare_relation([result_step], registry=registry)
    assert "agreement" in str(refused.value)


# Units, and the comments of the shipped registry.


def test_the_registry_gives_one_unit_for_each_kind(tmp_path):
    registry = _load(tmp_path)
    assert dict(registry.units) == {"rate": "mm/h", "amount": "mm", "level": "m"}


def test_units_missing_a_kind_are_refused(tmp_path):
    document = _document()
    del document["units"]["level"]
    _refused(tmp_path, document, r"registry\.units: missing level")


def test_an_unknown_kind_of_unit_is_refused(tmp_path):
    document = _document()
    document["units"]["drizzle"] = "mm"
    _refused(tmp_path, document, r"registry\.units: unknown key\(s\) drizzle")


def test_the_head_comment_of_the_registry_says_what_the_units_hold_for():
    text = (REPO / "src" / "hydro_fetch" / "product" / "options.yaml").read_text(encoding="utf-8")
    lines = text.split("\ndecisions:", 1)[0].splitlines()
    head = " ".join(line.removeprefix("# ").strip() for line in lines)
    assert "product to be made from registered datasets" in head
    assert "finished product is read for its unit" in head


# Adding a result option changes the registry file and its one new module.


RESULT_DECISION = "made_up_compare"
RESULT_MODULE = "made_up_result.py"


def _run_result_option(selection: str) -> tuple[bool, MethodStep]:
    from hydro_fetch.product.options import check_products, implementation, resolve

    step = resolve(RESULT_DECISION, selection)
    assert callable(implementation(step))
    facts = {"left": [AMOUNT_PERIOD], "right": [AMOUNT_PERIOD]}
    return check_products(RESULT_DECISION, selection, facts), step


RESULT_PATH = ResultPath("def option(products):\n    return True\n", _run_result_option)


def test_a_result_option_is_added_by_its_entry_and_module(tmp_path):
    root = _copy_package(tmp_path)
    package = root / "hydro_fetch"
    before = _digests(package)

    def add(directory: Path) -> None:
        (directory / RESULT_MODULE).write_text(RESULT_PATH.module_source, encoding="utf-8")
        entry = _result_option(implementation=f"hydro_fetch.{Path(RESULT_MODULE).stem}:option")
        decision = _decision(made_up=entry)
        _edit_yaml(directory / OPTIONS, lambda doc: doc["decisions"].update({RESULT_DECISION: decision}))

    add(package)
    spec = {"copy": str(root), "decision": RESULT_DECISION, "selection": "made_up"}
    search = os.pathsep.join(filter(None, (str(root), os.environ.get("PYTHONPATH"))))
    result = subprocess.run(
        [sys.executable, "-m", "tests.product.test_result_options", json.dumps(spec)],
        cwd=REPO,
        env={**os.environ, "PYTHONPATH": search, "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    after = _digests(package)
    assert {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)} == {
        OPTIONS,
        RESULT_MODULE,
    }


if __name__ == "__main__":
    spec = json.loads(sys.argv[1])
    import hydro_fetch

    assert Path(hydro_fetch.__file__).resolve().is_relative_to(Path(spec["copy"]).resolve()), hydro_fetch.__file__
    fits, step = RESULT_PATH.run(spec["selection"])
    assert fits is True
    assert (step.decision, step.option) == (spec["decision"], spec["selection"])
