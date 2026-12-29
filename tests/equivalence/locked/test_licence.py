"""Tests of licences: resolving each output's record, measuring a moved library and refusing growth."""

from __future__ import annotations

import datetime
import platform
from pathlib import Path

import numpy as np
import pytest

from hydro_fetch.equivalence import environment as env
from hydro_fetch.equivalence import extraction_store as es
from hydro_fetch.equivalence import licence
from hydro_fetch.equivalence import lift_runner as lr

from .._support import LEGACY, make_repo

A = f"{LEGACY}/a.py"
SYSTEM = "fitness"
SOURCE = "import numpy as np\ny = np.mean(x)\n"


def _x_values():
    return {"x": np.array([1.0, 2.0, 3.0])}


def _x_build(values, folder):
    return {"x": values["x"]}


def pick_y(namespace):
    return {"y": float(namespace["y"])}


def _lock_text(python: str) -> str:
    return f"# python: {python}\n# machine: {platform.machine()}\nnumpy==2.0.0\nxarray==2026.1.0\n"


def _fake_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "environment"
    folder.mkdir(exist_ok=True)
    test_lock = folder / "lock.txt"
    old_lock = folder / "old-lock.txt"
    test_lock.write_text(_lock_text(platform.python_version()), encoding="utf-8")
    old_lock.write_text(_lock_text(platform.python_version()), encoding="utf-8")
    settings = folder / "settings.toml"
    settings.write_text(env.SETTINGS_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(env, "LOCK_PATHS", {"test": test_lock, "old": old_lock})
    monkeypatch.setattr(env, "SETTINGS_PATH", settings)
    monkeypatch.setattr(env, "compare", lambda *args, **kwargs: [])
    return test_lock


def _repo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    source: str = SOURCE,
    *,
    system: str = SYSTEM,
    table: str = '[functions]\n"numpy.mean" = "reduction"\n"numpy.abs" = "elementwise"\n',
    register: bool = True,
) -> tuple[Path, str, str]:
    test_lock = _fake_environment(tmp_path, monkeypatch)
    lock_digest = env.read_lock(test_lock).digest
    whole = f"{A}:1-{len(source.splitlines())}"
    root = make_repo(tmp_path / "repo", {A: source})
    es.write(root, [whole])
    (root / "tests/equivalence/call_classes.toml").write_text(table, encoding="utf-8")
    if register:
        register_file = root / "tests/equivalence/register" / f"{A}.toml"
        register_file.parent.mkdir(parents=True, exist_ok=True)
        register_file.write_text(
            f'legacy_file = "{A}"\n\n[[item]]\nlines = [1, {len(source.splitlines())}]\n'
            f'verdict = "scope-in"\nsystem = "{system}"\n',
            encoding="utf-8",
        )
    return root, whole, lock_digest


def _declaration(item: str, *, cases=None) -> lr.Declaration:
    chosen = {"default": lr.Case(_x_values, _x_build)} if cases is None else cases

    def prepare(loaded):
        return {"x": loaded["x"]}, {}

    return lr.Declaration(item, (), chosen, False, prepare)


def _case_digest(declaration: lr.Declaration, case: str = "default") -> str:
    return lr._case_spec(declaration.cases[case])[1]


def _record(whole: str, lock_digest: str, declaration: lr.Declaration, **changes) -> licence.Record:
    fields = {
        "item": whole,
        "output": "y",
        "step": "numpy.mean",
        "reason": "The averaging sums in a different order.",
        "confirmed_by": "A. Reviewer",
        "confirmed_at": datetime.date(2026, 12, 27),
        "library": "numpy",
        "from_version": "2.0.0",
        "to_version": "2.0.1",
        "lock_digest": lock_digest,
        "cases": (licence.CaseDigest("default", _case_digest(declaration)),),
        "measured_difference": 2e-7,
        "difference_64bit": 1e-16,
    }
    fields.update(changes)
    return licence.Record(**fields)


def _write(root: Path, system: str, records) -> Path:
    path = licence.licence_path(root, system)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(licence.format_system(system, records), encoding="utf-8")
    return path


def _raw_record(**overrides: str) -> str:
    fields = {
        "item": f'"{A}:1-2"',
        "output": '"y"',
        "step": '"numpy.mean"',
        "reason": '"The averaging sums in a different order."',
        "confirmed_by": '"A. Reviewer"',
        "confirmed_at": "2026-12-27",
        "library": '"numpy"',
        "from_version": '"2.0.0"',
        "to_version": '"2.0.1"',
        "lock_digest": '"abc"',
        "cases": '[{ case = "default", digest = "def" }]',
        "measured_difference": "2e-7",
        "difference_64bit": "1e-16",
    }
    fields.update(overrides)
    body = "\n".join(f"{name} = {value}" for name, value in fields.items() if value is not None)
    return "[[licence]]\n" + body + "\n"


def _moved(extra: float, output: str = "y"):
    def moved(root, declaration, picker, *, case, library, version, lock):
        return {output: 2.0 + extra}

    return moved


def _moved_value(value):
    def moved(root, declaration, picker, *, case, library, version, lock):
        return {"y": value}

    return moved


# ---- resolve: a tolerance comes from its record ----


def test_an_output_without_a_tolerance_is_exact_and_never_blocked(tmp_path, monkeypatch):
    root, whole, lock_digest = _repo(tmp_path, monkeypatch, register=False)
    declaration = _declaration(whole)

    resolved = licence.resolve(root, declaration, pick_y)

    assert resolved.holds and resolved.voids == ()
    assert dict(resolved.licences) == {}

    resolved = licence.resolve(root, declaration, pick_y, {"y": licence.Exact()})
    assert resolved.holds and isinstance(resolved.licences["y"], licence.Exact)


def test_a_tolerance_resolves_to_ten_times_the_measured_difference(tmp_path, monkeypatch):
    root, whole, lock_digest = _repo(tmp_path, monkeypatch)
    declaration = _declaration(whole)
    _write(root, SYSTEM, [_record(whole, lock_digest, declaration, measured_difference=2e-7)])

    resolved = licence.resolve(root, declaration, pick_y, {"y": licence.Tolerance()})

    assert resolved.holds, resolved.cause
    allowed = resolved.licences["y"]
    assert isinstance(allowed, licence.Tolerance)
    assert allowed.atol == pytest.approx(2e-6) and allowed.rtol == 0.0
    assert allowed.admits(np.array([1.0]), np.array([1.0 + 1.5e-6]))
    assert not allowed.admits(np.array([1.0]), np.array([1.0 + 3e-6]))


def test_the_records_are_read_from_the_system_file(tmp_path, monkeypatch):
    root, whole, lock_digest = _repo(tmp_path, monkeypatch)
    declaration = _declaration(whole)
    _write(root, SYSTEM, [_record(whole, lock_digest, declaration)])

    systems = licence.read_all(root)

    assert set(systems) == {SYSTEM}
    (record,) = systems[SYSTEM]
    assert record.item == whole and record.output == "y" and record.measured_difference == 2e-7


@pytest.mark.parametrize(
    "field",
    ["item", "output", "step", "reason", "confirmed_by", "library", "from_version", "to_version", "lock_digest"],
)
def test_an_empty_text_field_gives_void(tmp_path, monkeypatch, field):
    root, whole, lock_digest = _repo(tmp_path, monkeypatch)
    declaration = _declaration(whole)
    path = licence.licence_path(root, SYSTEM)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_raw_record(**{field: '""'}), encoding="utf-8")

    resolved = licence.resolve(root, declaration, pick_y, {"y": licence.Tolerance()})

    assert not resolved.holds and resolved.voids[0][0] == "y"
    cause = resolved.voids[0][1]
    if field in ("item", "output"):
        assert "no licence record" in cause
    else:
        assert "empty" in cause and field in cause


@pytest.mark.parametrize(
    "overrides",
    [
        {"reason": None},
        {"confirmed_by": None},
        {"confirmed_at": None},
        {"cases": "[]"},
        {"measured_difference": None},
        {"difference_64bit": None},
        {"cases": '[{ case = "default", digest = "" }]'},
    ],
)
def test_a_missing_or_blank_field_gives_void(tmp_path, monkeypatch, overrides):
    root, whole, lock_digest = _repo(tmp_path, monkeypatch)
    declaration = _declaration(whole)
    path = licence.licence_path(root, SYSTEM)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_raw_record(**overrides), encoding="utf-8")

    resolved = licence.resolve(root, declaration, pick_y, {"y": licence.Tolerance()})

    assert not resolved.holds and "empty" in resolved.voids[0][1]


def test_a_second_lock_makes_a_tolerance_void_and_leaves_exact_usable(tmp_path, monkeypatch):
    root, whole, lock_digest = _repo(tmp_path, monkeypatch)
    declaration = _declaration(whole)
    _write(root, SYSTEM, [_record(whole, lock_digest, declaration)])
    assert licence.resolve(root, declaration, pick_y, {"y": licence.Tolerance()}).holds

    test_lock = env.lock_path("test")
    test_lock.write_text(test_lock.read_text(encoding="utf-8") + "# a new lock\n", encoding="utf-8")

    resolved = licence.resolve(root, declaration, pick_y, {"y": licence.Tolerance(), "z": licence.Exact()})

    assert not resolved.holds and [output for output, _ in resolved.voids] == ["y"]
    assert "lock" in resolved.voids[0][1]
    assert isinstance(resolved.licences["z"], licence.Exact)


def test_a_step_that_is_not_measured_or_is_elementwise_gives_void(tmp_path, monkeypatch):
    root, whole, lock_digest = _repo(tmp_path, monkeypatch)
    declaration = _declaration(whole)

    _write(root, SYSTEM, [_record(whole, lock_digest, declaration, step="numpy.std")])
    resolved = licence.resolve(root, declaration, pick_y, {"y": licence.Tolerance()})
    assert not resolved.holds and "not among the measured calls" in resolved.voids[0][1]

    elementwise = "import numpy as np\ny = np.abs(x)\n"
    root, whole, lock_digest = _repo(tmp_path, monkeypatch, source=elementwise)
    declaration = _declaration(whole)
    _write(root, SYSTEM, [_record(whole, lock_digest, declaration, step="numpy.abs")])
    resolved = licence.resolve(root, declaration, pick_y, {"y": licence.Tolerance()})
    assert not resolved.holds and "elementwise" in resolved.voids[0][1]


def test_an_unknown_call_blocks_a_tolerance_and_leaves_exact_outputs_usable(tmp_path, monkeypatch):
    source = "import numpy as np\ny = np.clip(x, 0, 1)\n"
    root, whole, lock_digest = _repo(tmp_path, monkeypatch, source=source)
    declaration = _declaration(whole)
    _write(root, SYSTEM, [_record(whole, lock_digest, declaration)])

    resolved = licence.resolve(root, declaration, pick_y, {"y": licence.Tolerance(), "z": licence.Exact()})

    assert not resolved.holds and [output for output, _ in resolved.voids] == ["y"]
    assert "unknown call" in resolved.voids[0][1] and "numpy.clip" in resolved.voids[0][1]
    assert isinstance(resolved.licences["z"], licence.Exact)


def test_a_changed_case_digest_or_a_missing_record_gives_void(tmp_path, monkeypatch):
    root, whole, lock_digest = _repo(tmp_path, monkeypatch)
    declaration = _declaration(whole)

    resolved = licence.resolve(root, declaration, pick_y, {"y": licence.Tolerance()})
    assert not resolved.holds and "no licence record" in resolved.voids[0][1]

    _write(root, SYSTEM, [_record(whole, lock_digest, declaration, cases=(licence.CaseDigest("default", "0" * 64),))])
    resolved = licence.resolve(root, declaration, pick_y, {"y": licence.Tolerance()})
    assert not resolved.holds and "digest" in resolved.voids[0][1]


def test_a_record_must_cover_every_declared_case(tmp_path, monkeypatch):
    root, whole, lock_digest = _repo(tmp_path, monkeypatch)
    cases = {
        "default": lr.Case(_x_values, _x_build),
        "other": lr.Case(_x_values, _x_build),
    }
    declaration = _declaration(whole, cases=cases)
    _write(root, SYSTEM, [_record(whole, lock_digest, declaration)])

    resolved = licence.resolve(root, declaration, pick_y, {"y": licence.Tolerance()})

    assert not resolved.holds and "does not cover" in resolved.voids[0][1] and "other" in resolved.voids[0][1]


# ---- measure: one library moved to a neighbouring version ----


def test_measure_moves_one_library_and_records_ten_times_the_difference(tmp_path, monkeypatch):
    root, whole, lock_digest = _repo(tmp_path, monkeypatch)
    declaration = _declaration(whole)

    measured = licence.measure(
        root,
        declaration,
        pick_y,
        library="numpy",
        to_version="2.0.1",
        step="numpy.mean",
        reason="The averaging sums in a different order.",
        confirmed_by="A. Reviewer",
        confirmed_at=datetime.date(2026, 12, 27),
        moved=_moved(3e-7),
    )

    (result,) = measured
    assert result.output == "y" and result.structural is None
    assert result.difference == pytest.approx(3e-7)
    assert result.difference_64bit is not None
    record = result.record
    assert record is not None
    assert record.allowed == pytest.approx(3e-6)
    assert record.library == "numpy" and record.from_version == "2.0.0" and record.to_version == "2.0.1"
    assert record.lock_digest == lock_digest
    assert record.cases == (licence.CaseDigest("default", _case_digest(declaration)),)

    licence.record_measurement(root, SYSTEM, record)
    resolved = licence.resolve(root, declaration, pick_y, {"y": licence.Tolerance()})
    assert resolved.holds, resolved.cause
    allowed = resolved.licences["y"]
    assert isinstance(allowed, licence.Tolerance)
    assert allowed.atol == pytest.approx(3e-6)


def test_no_difference_gives_no_record_and_the_output_is_exact(tmp_path, monkeypatch):
    root, whole, lock_digest = _repo(tmp_path, monkeypatch)
    declaration = _declaration(whole)

    (result,) = licence.measure(
        root,
        declaration,
        pick_y,
        library="numpy",
        to_version="2.0.1",
        step="numpy.mean",
        reason="The averaging sums in a different order.",
        confirmed_by="A. Reviewer",
        confirmed_at=datetime.date(2026, 12, 27),
        moved=_moved(0.0),
    )

    assert result.structural is None and result.record is None
    assert result.difference == 0.0


@pytest.mark.parametrize(
    "value, cause",
    [
        (float("nan"), "missing values"),
        (np.float32(2.0), "coordinates, dtype or text"),
        (np.array(["2.0"]), "coordinates, dtype or text"),
    ],
)
def test_a_change_besides_numbers_gives_no_tolerance(tmp_path, monkeypatch, value, cause):
    root, whole, lock_digest = _repo(tmp_path, monkeypatch)
    declaration = _declaration(whole)

    (result,) = licence.measure(
        root,
        declaration,
        pick_y,
        library="numpy",
        to_version="2.0.1",
        step="numpy.mean",
        reason="The averaging sums in a different order.",
        confirmed_by="A. Reviewer",
        confirmed_at=datetime.date(2026, 12, 27),
        moved=_moved_value(value),
    )

    assert result.structural is not None and cause in result.structural
    assert result.record is None and result.difference is None


@pytest.mark.parametrize(
    "moved_outputs, changed",
    [
        ({}, "y"),
        ({"y": 2.0, "z": 1.0}, "z"),
    ],
)
def test_a_change_in_the_named_outputs_gives_no_tolerance(tmp_path, monkeypatch, moved_outputs, changed):
    root, whole, lock_digest = _repo(tmp_path, monkeypatch)
    declaration = _declaration(whole)

    def moved(root, declaration, picker, *, case, library, version, lock):
        return moved_outputs

    (result,) = licence.measure(
        root,
        declaration,
        pick_y,
        library="numpy",
        to_version="2.0.1",
        step="numpy.mean",
        reason="The averaging sums in a different order.",
        confirmed_by="A. Reviewer",
        confirmed_at=datetime.date(2026, 12, 27),
        moved=moved,
    )

    assert result.structural is not None and changed in result.structural
    assert result.record is None and result.difference is None


def test_an_unclear_cause_gives_no_tolerance(tmp_path, monkeypatch):
    root, whole, lock_digest = _repo(tmp_path, monkeypatch)
    declaration = _declaration(whole)
    arguments = {
        "library": "numpy",
        "to_version": "2.0.1",
        "reason": "The averaging sums in a different order.",
        "confirmed_by": "A. Reviewer",
        "confirmed_at": datetime.date(2026, 12, 27),
        "moved": _moved(3e-7),
    }

    (result,) = licence.measure(root, declaration, pick_y, step="numpy.std", **arguments)
    assert result.structural is not None and "not among the measured calls" in result.structural
    assert result.record is None

    elementwise = "import numpy as np\ny = float(np.abs(x[0]))\n"
    root, whole, lock_digest = _repo(tmp_path, monkeypatch, source=elementwise)
    (result,) = licence.measure(root, _declaration(whole), pick_y, step="numpy.abs", **arguments)
    assert result.structural is not None and "elementwise" in result.structural
    assert result.record is None

    unknown = "import numpy as np\ny = float(np.clip(x[0], 0, 1))\n"
    root, whole, lock_digest = _repo(tmp_path, monkeypatch, source=unknown)
    (result,) = licence.measure(root, _declaration(whole), pick_y, step="numpy.mean", **arguments)
    assert result.structural is not None and "unknown call" in result.structural
    assert result.record is None


def test_the_first_measurement_is_refused_when_new_code_is_registered(tmp_path, monkeypatch):
    root, whole, lock_digest = _repo(tmp_path, monkeypatch)
    declaration = _declaration(whole)
    new_code = root / "tests/equivalence/new_code" / f"{SYSTEM}.py"
    new_code.parent.mkdir(parents=True, exist_ok=True)
    new_code.write_text(f'REGISTERED = "{whole}"\n', encoding="utf-8")
    arguments = {
        "library": "numpy",
        "to_version": "2.0.1",
        "step": "numpy.mean",
        "reason": "The averaging sums in a different order.",
        "confirmed_by": "A. Reviewer",
        "confirmed_at": datetime.date(2026, 12, 27),
        "moved": _moved(3e-7),
    }

    with pytest.raises(licence.LicenceError, match="already registered"):
        licence.measure(root, declaration, pick_y, **arguments)

    _write(root, SYSTEM, [_record(whole, lock_digest, declaration)])
    (result,) = licence.measure(root, declaration, pick_y, **arguments)
    assert result.record is not None


def test_a_larger_difference_without_a_ruling_is_refused(tmp_path, monkeypatch):
    root, whole, lock_digest = _repo(tmp_path, monkeypatch)
    declaration = _declaration(whole)
    _write(root, SYSTEM, [_record(whole, lock_digest, declaration, measured_difference=1e-7)])
    grown = _record(whole, lock_digest, declaration, measured_difference=3e-7)

    with pytest.raises(licence.LicenceError, match="without a ruling"):
        licence.record_measurement(root, SYSTEM, grown)

    kept = licence.find(licence.read_system(root, SYSTEM), whole, "y")
    assert kept is not None and kept.measured_difference == 1e-7

    rulings_file = root / "tests/equivalence/rulings.toml"
    rulings_file.write_text(
        "[[ruling]]\n"
        'kind = "tolerance"\n'
        f'item = "{whole}"\n'
        'output = "y"\n'
        'cases = ["default"]\n'
        'decision = "the larger difference is rounding"\n'
        "date = 2026-12-27\n"
        'words = "agreed"\n',
        encoding="utf-8",
    )
    licence.record_measurement(root, SYSTEM, grown)
    replaced = licence.find(licence.read_system(root, SYSTEM), whole, "y")
    assert replaced is not None and replaced.measured_difference == 3e-7


def test_a_smaller_difference_replaces_the_record_without_a_ruling(tmp_path, monkeypatch):
    root, whole, lock_digest = _repo(tmp_path, monkeypatch)
    declaration = _declaration(whole)
    _write(root, SYSTEM, [_record(whole, lock_digest, declaration, measured_difference=3e-7)])

    licence.record_measurement(root, SYSTEM, _record(whole, lock_digest, declaration, measured_difference=1e-7))

    replaced = licence.find(licence.read_system(root, SYSTEM), whole, "y")
    assert replaced is not None and replaced.measured_difference == 1e-7
