"""Tests of the decorator, the generated list of pairs, the swap and the resting activation."""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import cast

import numpy as np
import pytest
import xarray as xr

from hydro_fetch.equivalence import divergence_ledger, method_pairs
from hydro_fetch.equivalence.method_pairs import Pair
from hydro_fetch.markers import replaces
from hydro_fetch.product import options as option_registry
from hydro_fetch.product.container import FIELD_PREFIX, open_artifact
from hydro_fetch.product.emit import Artifact, FromRequest, RunContext, emit
from hydro_fetch.product.identity import Final, MethodStep, SourceEntry, reconstruct_identity
from hydro_fetch.product.options import KnownIssueWarning, OptionRefused, load_registry
from hydro_fetch.product.record import ROOT_ID, SIDECAR_SUFFIX, Retrieval
from hydro_fetch.product.relation import declare_relation

from . import ledger_package
from .ledger_package import Package

ROOT = Path(__file__).resolve().parents[2]
SPAN = {"valid_time": ["2026-01-01T00:00Z", "2026-02-01T00:00Z"]}
PHYSICAL = {
    "units": "mm",
    "timestep": "PT1H",
    "timezone": "UTC",
    "crs": "EPSG:4326",
    "time_stamp_position": "interval_start",
    "quantity_kind": "amount",
}
RETRIEVAL = Retrieval(
    "https://example.org/unit.grib",
    "2026-02-02T00:00:00Z",
    10,
    "0" * 64,
    "gauges",
    "unit.grib",
    ("2026-01-01", "2026-01-31"),
    "crs=EPSG:4326; x=0..1; y=0..1",
    None,
)


@pytest.fixture
def package(tmp_path):
    return ledger_package.build(tmp_path / "base")


def _steps(package: Package) -> list[MethodStep]:
    registry = package.registry
    first = replace(
        option_registry.resolve("choose_a", "current", {"scale": 2.5}, registry=registry),
        produces=("rain",),
        final=Final(("rain",)),
    )
    second = replace(option_registry.resolve("choose_b", "current", registry=registry), produces=("rain",))
    third = replace(option_registry.resolve("choose_c", "current", registry=registry), produces=("rain",))
    return [first, second, third]


def _emit_product(path: Path, steps, statement) -> Path:
    data = xr.Dataset({"rain": ("x", np.full(3, 1.0, dtype="float32"))})
    artifact = Artifact(data, path, "grid", "netcdf", SPAN, SPAN, ["rain"], physical=PHYSICAL)
    origin = FromRequest(SourceEntry("gauges", "1", "observed"), [RETRIEVAL], steps, lost_days={})
    return emit(artifact, origin=origin, run_context=RunContext("abc123", cast(str, statement)))


def test_replaces_returns_the_function_unchanged():
    def current(value):
        return value

    assert replaces("other.module:legacy", pair_id="p")(current) is current
    for legacy, pair_id in (("", "p"), ("other.module:legacy", "")):
        with pytest.raises(ValueError):
            replaces(legacy, pair_id=pair_id)


def test_the_real_tree_is_consistent_whatever_it_holds():
    registry = load_registry()
    pairs = method_pairs.load_pairs()
    ledger = divergence_ledger.load()
    assert method_pairs.PAIRS_PATH.read_text(encoding="utf-8") == method_pairs.pairs_text(method_pairs.scan_pairs(ROOT))
    assert method_pairs.unpaired_methods(registry, pairs) == ()
    assert method_pairs.pairs_without_rows(pairs, ledger) == ()
    assert method_pairs.rows_without_pair(pairs, ledger) == ()
    assert divergence_ledger.lagging_options(registry, ledger) == ()
    assert ledger.version == divergence_ledger.version_of(ledger.path.read_bytes())
    assert ledger.unmeasured == sum(1 for row in ledger.rows if row.measured_consequence == "unmeasured")
    assert method_pairs.activation_gaps(ROOT) == []


def test_the_generated_list_equals_the_committed_one_and_each_defect_is_named(tmp_path):
    package = ledger_package.build(tmp_path / "base")
    assert package.pairs_path.read_text(encoding="utf-8") == method_pairs.pairs_text(
        method_pairs.scan_pairs(package.root)
    )
    assert [pair.pair_id for pair in package.pairs] == ["pair-a", "pair-b", "pair-c"]

    added = package.copy(tmp_path / "added")
    source = added.root / "src/smallpkg/methods.py"
    source.write_text(
        source.read_text(encoding="utf-8").replace(
            "def plain_step",
            '@replaces("smallpkg.methods:legacy_a", pair_id="pair-z")\ndef plain_step',
        ),
        encoding="utf-8",
    )
    assert added.pairs_path.read_text(encoding="utf-8") != method_pairs.pairs_text(method_pairs.scan_pairs(added.root))

    removed = package.copy(tmp_path / "removed")
    source = removed.root / "src/smallpkg/methods.py"
    source.write_text(
        source.read_text(encoding="utf-8").replace('@replaces("smallpkg.methods:legacy_a", pair_id="pair-a")\n', ""),
        encoding="utf-8",
    )
    registry = load_registry(removed.registry_path)
    assert method_pairs.unpaired_methods(registry, method_pairs.scan_pairs(removed.root)) == ("choose_a=legacy_a",)

    empty = divergence_ledger.parse("# no row\n")
    assert method_pairs.pairs_without_rows(package.pairs, empty) == ("pair-a", "pair-b", "pair-c")
    fewer = tuple(pair for pair in package.pairs if pair.pair_id != "pair-c")
    assert method_pairs.pairs_without_rows(fewer, package.ledger) == ()
    assert method_pairs.rows_without_pair(fewer, package.ledger) == ("pair-c",)


def test_write_pairs_writes_the_generated_file(tmp_path):
    package = ledger_package.build(tmp_path / "base")
    package.pairs_path.write_text("[]\n", encoding="utf-8")
    path = method_pairs.write_pairs(package.root)
    assert path == package.pairs_path
    assert path.read_text(encoding="utf-8") == method_pairs.pairs_text(method_pairs.scan_pairs(package.root))
    assert [pair.pair_id for pair in method_pairs.load_pairs(path)] == ["pair-a", "pair-b", "pair-c"]


def test_the_command_prints_the_generated_list():
    done = subprocess.run(
        [sys.executable, "-m", "hydro_fetch.equivalence.method_pairs"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    assert done.stdout == method_pairs.PAIRS_PATH.read_text(encoding="utf-8")


def test_the_argument_is_absent_from_the_advertised_surface():
    assert "pre_refactor_method" in (method_pairs.swap_preserved.__doc__ or "")
    surfaces = [
        ROOT / "README.md",
        ROOT / "src/hydro_fetch/product/options.yaml",
        *sorted((ROOT / "docs").rglob("*")),
    ]
    for path in surfaces:
        if path.is_file():
            assert "pre_refactor_method" not in path.read_text(encoding="utf-8", errors="replace"), path
    done = subprocess.run(
        [sys.executable, "-m", "hydro_fetch.equivalence.method_pairs", "--help"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "pre_refactor_method" not in done.stdout


def test_without_the_argument_the_steps_are_unchanged(package, capsys):
    steps = _steps(package)
    swapped = method_pairs.swap_preserved(steps, registry=package.registry, pairs=package.pairs, ledger=package.ledger)
    assert swapped.steps == tuple(steps)
    assert swapped.pairs is None
    assert swapped.ledger_version is None
    assert swapped.stays == ()
    assert swapped.statement() is None
    assert capsys.readouterr().out == ""


def test_swap_replaces_paired_steps_keeps_shared_settings_and_prints_the_rows(package, capsys):
    steps = _steps(package)
    with pytest.warns(KnownIssueWarning, match="differs from the old code"):
        swapped = method_pairs.swap_preserved(
            steps,
            pre_refactor_method=True,
            preserved_settings={"pair-a": {"extra": "one"}},
            registry=package.registry,
            pairs=package.pairs,
            ledger=package.ledger,
        )
    assert [step.option for step in swapped.steps] == ["legacy_a", "legacy_b", "current"]
    assert swapped.pairs == ("pair-a", "pair-b")
    assert swapped.ledger_version == package.ledger.version
    assert swapped.stays == ("pair-c",)
    first = swapped.steps[0]
    assert first.decision == "choose_a"
    assert first.settings["scale"] == 2.5
    assert first.settings["extra"] == "one"
    assert first.settings["pair_id"] == "pair-a"
    assert first.settings["ledger_version"] == package.ledger.version
    assert "flavour" not in first.settings
    assert first.inputs == steps[0].inputs
    assert first.produces == steps[0].produces
    assert first.final == steps[0].final
    second = swapped.steps[1]
    assert second.settings["span"] == 1
    assert second.settings["pair_id"] == "pair-b"
    assert swapped.statement() == {"ledger_version": package.ledger.version, "pairs": ["pair-a", "pair-b"]}
    assert json.loads(json.dumps(swapped.statement())) == swapped.statement()
    printed = capsys.readouterr().out
    assert "pair-a" in printed and "the product wanted a scale, not an offset" in printed
    assert "pair-b" in printed and "the output order is part of the product" in printed
    assert "pair-c" not in printed
    with_inputs = replace(
        option_registry.resolve("choose_b", "current", registry=package.registry),
        inputs={"input": ("a",)},
        produces=("rain",),
    )
    swapped_part = method_pairs.swap_preserved(
        [with_inputs],
        pre_refactor_method=True,
        registry=package.registry,
        pairs=package.pairs,
        ledger=package.ledger,
    )
    assert swapped_part.steps[0].inputs == {"input": ("a",)}


def test_a_setting_only_the_preserved_option_needs_is_named(package):
    with pytest.raises(OptionRefused, match="extra"):
        method_pairs.swap_preserved(
            _steps(package)[:1],
            pre_refactor_method=True,
            registry=package.registry,
            pairs=package.pairs,
            ledger=package.ledger,
        )


def test_a_pair_whose_preserved_method_is_no_option_is_refused(package):
    pairs = (Pair("pair-a", "smallpkg.methods:current_a", "smallpkg.methods:legacy_b"),)
    with pytest.raises(OptionRefused, match="pair-a"):
        method_pairs.swap_preserved(
            _steps(package)[:1],
            pre_refactor_method=True,
            registry=package.registry,
            pairs=pairs,
            ledger=package.ledger,
        )


def test_steps_without_a_pair_give_an_empty_set_and_the_version(package, capsys):
    steps = [replace(option_registry.resolve("choose_plain", "fixed", registry=package.registry), produces=("rain",))]
    swapped = method_pairs.swap_preserved(
        steps,
        pre_refactor_method=True,
        registry=package.registry,
        pairs=package.pairs,
        ledger=package.ledger,
    )
    assert swapped.steps == tuple(steps)
    assert swapped.pairs == ()
    assert swapped.ledger_version == package.ledger.version
    assert swapped.stays == ()
    assert swapped.statement() == {"ledger_version": package.ledger.version, "pairs": []}
    assert capsys.readouterr().out == ""


def test_both_settled_settings_are_not_compared(package):
    swapped = method_pairs.swap_preserved(
        _steps(package),
        pre_refactor_method=True,
        preserved_settings={"pair-a": {"extra": "one"}},
        registry=package.registry,
        pairs=package.pairs,
        ledger=package.ledger,
    )
    declaration = declare_relation(swapped.steps, registry=package.registry)
    assert declaration.settings[("choose_a", "legacy_a", "pair_id")] == "not_compared"
    assert declaration.settings[("choose_a", "legacy_a", "ledger_version")] == "not_compared"


def test_a_product_reads_back_the_preserved_options_and_the_ledger_version(package, tmp_path, monkeypatch):
    monkeypatch.setattr(option_registry, "REGISTRY_PATH", package.registry_path)
    swapped = method_pairs.swap_preserved(
        _steps(package),
        pre_refactor_method=True,
        preserved_settings={"pair-a": {"extra": "one"}},
        registry=package.registry,
        pairs=package.pairs,
        ledger=package.ledger,
    )
    statement = {"ledger_version": package.ledger.version, "pairs": ["pair-a", "pair-b"]}
    path = _emit_product(tmp_path / "out.nc", swapped.steps, cast(str, statement))
    sidecar = path.with_name(path.name + SIDECAR_SUFFIX)
    sidecar_bytes = sidecar.read_bytes()
    sidecar.unlink()

    identity = reconstruct_identity(path)
    assert [step.option for step in identity.steps] == ["legacy_a", "legacy_b", "current"]
    paired = [step for step in identity.steps if "pair_id" in step.settings]
    assert [step.settings["pair_id"] for step in paired] == ["pair-a", "pair-b"]
    assert {step.settings["ledger_version"] for step in paired} == {package.ledger.version}
    with open_artifact(path) as data:
        config = json.loads(str(data[FIELD_PREFIX + "config_identity"].values.item()))
    assert config == statement

    sidecar.write_bytes(sidecar_bytes)
    root = next(entity for entity in json.loads(sidecar_bytes)["@graph"] if entity["@id"] == ROOT_ID)
    assert json.loads(root["config_identity"]) == statement
    steps = json.loads(root["step_list"])
    assert [step["option"] for step in steps] == ["legacy_a", "legacy_b", "current"]
    assert steps[0]["settings"]["pair_id"] == "pair-a"


def test_an_ordinary_product_without_the_argument_shows_none_of_it(tmp_path, monkeypatch):
    package = ledger_package.build(tmp_path / "base")
    monkeypatch.setattr(option_registry, "REGISTRY_PATH", package.registry_path)
    steps = _steps(package)
    assert all("pair_id" not in step.settings for step in steps)
    swapped = method_pairs.swap_preserved(steps, registry=package.registry, pairs=package.pairs, ledger=package.ledger)
    path = _emit_product(tmp_path / "plain.nc", swapped.steps, cast(str, None))
    identity = reconstruct_identity(path)
    assert [step.option for step in identity.steps] == ["current", "current", "current"]
    assert all("pair_id" not in step.settings for step in identity.steps)


def test_every_activation_gap_is_named_on_its_own(package, tmp_path):
    assert method_pairs.activation_gaps(package.root) == []

    resting = package.copy(tmp_path / "resting")
    (resting.root / method_pairs.PAIRS_RELATIVE).write_text("[]\n", encoding="utf-8")
    (resting.root / method_pairs.LEDGER_RELATIVE).write_text("# no row\n", encoding="utf-8")
    assert method_pairs.activation_gaps(resting.root) == []

    def gaps(name: str, change) -> list[str]:
        copy = package.copy(tmp_path / name)
        change(copy.root)
        return method_pairs.activation_gaps(copy.root)

    def write_workflow(root: Path, text: str) -> None:
        (root / method_pairs.WORKFLOW).write_text(text, encoding="utf-8")

    found = gaps("workflow-file", lambda root: (root / method_pairs.WORKFLOW).unlink())
    assert any("workflow file" in gap for gap in found)

    found = gaps(
        "job",
        lambda root: write_workflow(
            root, ledger_package.WORKFLOW.replace("jobs:\n  divergence-ledger:", "jobs:\n  other:")
        ),
    )
    assert any("job divergence-ledger" in gap for gap in found)

    found = gaps(
        "job-name",
        lambda root: write_workflow(
            root, ledger_package.WORKFLOW.replace("    name: divergence-ledger\n", "    name: other\n")
        ),
    )
    assert any("name is" in gap for gap in found)

    found = gaps(
        "step",
        lambda root: write_workflow(
            root,
            ledger_package.WORKFLOW.replace(
                "run: python3 src/hydro_fetch/equivalence/ledger_check.py", "run: echo done"
            ),
        ),
    )
    assert any("no step that starts ledger_check.py" in gap for gap in found)

    found = gaps(
        "step-continue",
        lambda root: write_workflow(
            root,
            ledger_package.WORKFLOW.replace(
                "        run: python3 src/hydro_fetch/equivalence/ledger_check.py\n",
                "        run: python3 src/hydro_fetch/equivalence/ledger_check.py\n        continue-on-error: true\n",
            ),
        ),
    )
    assert any("continue-on-error" in gap for gap in found)

    found = gaps(
        "step-if",
        lambda root: write_workflow(
            root,
            ledger_package.WORKFLOW.replace(
                "        run: python3 src/hydro_fetch/equivalence/ledger_check.py\n",
                "        run: python3 src/hydro_fetch/equivalence/ledger_check.py\n        if: false\n",
            ),
        ),
    )
    assert any(" if or continue-on-error" in gap for gap in found)

    found = gaps(
        "job-continue",
        lambda root: write_workflow(
            root,
            ledger_package.WORKFLOW.replace(
                "    runs-on: ubuntu-latest\n", "    continue-on-error: true\n    runs-on: ubuntu-latest\n", 1
            ),
        ),
    )
    assert any("continue-on-error" in gap for gap in found)

    found = gaps(
        "pull-request",
        lambda root: write_workflow(root, ledger_package.WORKFLOW.replace("  pull_request:\n", "")),
    )
    assert any("pull_request" in gap for gap in found)

    found = gaps(
        "develop",
        lambda root: write_workflow(
            root, ledger_package.WORKFLOW.replace("branches: [develop, main]", "branches: [main]")
        ),
    )
    assert any("push to develop" in gap for gap in found)

    found = gaps(
        "tags",
        lambda root: write_workflow(root, ledger_package.WORKFLOW.replace("  workflow_call:\n", "")),
    )
    assert any("workflow_call" in gap for gap in found)

    for name, old, new, expected in (
        ("needs", "needs: [divergence-ledger]", "needs: []", "does not need divergence-ledger"),
        ("always", "    if: always()\n", "", "if: always()"),
        ("required-job", "  checks-passed:\n", "  other:\n", "job checks-passed is missing"),
    ):
        text = ledger_package.WORKFLOW.replace(old, new)
        found = gaps(name, lambda root, text=text: write_workflow(root, text))
        assert any(expected in gap for gap in found), name

    found = gaps("settings", lambda root: (root / method_pairs.SETTINGS).unlink())
    assert any("settings file" in gap for gap in found)

    def drop_develop(root: Path) -> None:
        settings = json.loads((root / method_pairs.SETTINGS).read_text(encoding="utf-8"))
        del settings["public_repository"]["rules"]["develop"]
        (root / method_pairs.SETTINGS).write_text(json.dumps(settings), encoding="utf-8")

    found = gaps("settings-develop", drop_develop)
    assert any("on develop" in gap for gap in found) and not any("on main" in gap for gap in found)

    found = gaps("hook-missing", lambda root: (root / ".pre-commit-config.yaml").unlink())
    assert any("pre-commit hook divergence-ledger is missing" in gap for gap in found)

    found = gaps(
        "hook-manual",
        lambda root: (root / ".pre-commit-config.yaml").write_text(
            ledger_package.PRE_COMMIT + "        stages: [manual]\n", encoding="utf-8"
        ),
    )
    assert any("does not run on every commit" in gap for gap in found)
