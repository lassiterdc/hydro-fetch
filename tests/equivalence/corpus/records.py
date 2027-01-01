"""Whole-corpus checks over the declared tests and stored records (chunk C7).

- The citation join closes the corpus in both directions; the capability census has no
  gap in either direction; and one test changes a value, a gap and a label of every declared
  comparison's legacy result and requires a refusal. The changes are made directly on the arrays,
  never by the comparator.
- Every stored reference value of every corpus module is checked against its declaration,
  picker, case and environment, and no stored record lies outside the declared tests.
- The reach report over every declared case is clean for every system.

These tests are not decorated by ``equivalence``: they check the corpus as a whole, not one
legacy item, so the run report leaves them out of every system's counts.
"""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import xarray as xr

from hydro_fetch.equivalence import capability_census, citation_join, compare, reach, reference_values, register
from hydro_fetch.equivalence.corpus_record import Clean, Void
from hydro_fetch.equivalence.decorator import Evidence
from hydro_fetch.equivalence.lift_runner import Declaration

ROOT = Path(__file__).resolve().parents[3]
CORPUS = ROOT / "tests" / "equivalence" / "corpus"
_SKIPPED = {"__init__.py", "conftest.py"}


def _corpus_files() -> list[Path]:
    folder = CORPUS
    found = set(folder.glob("*.py")) | set(folder.glob("*/*.py"))
    return [path for path in sorted(found) if path.name not in _SKIPPED]


@functools.lru_cache(maxsize=1)
def _modules() -> tuple[tuple[Path, Any], ...]:
    loaded = []
    for path in _corpus_files():
        module = reference_values.load_module_file(path, prefix="_records")
        loaded.append((path, module))
    return tuple(loaded)


@dataclass(frozen=True)
class _Comparison:
    """One declared comparison: its corpus location and the stored legacy result it compares."""

    where: str
    item: str
    case: str


def _expected_targets() -> list[reference_values.Expected]:
    found: dict[tuple[str, str, str], reference_values.Expected] = {}
    for path, module in _modules():
        declared = getattr(module, "EXPECTED", None)
        if declared is None:
            continue
        if not declared:
            raise AssertionError(f"{path.relative_to(ROOT).as_posix()}: declares no EXPECTED stored values")
        for target in declared:
            if not isinstance(target, reference_values.Expected):
                raise AssertionError(f"{path.relative_to(ROOT).as_posix()}: EXPECTED holds {type(target).__name__}")
            found.setdefault((target.declaration.item, target.case, target.side), target)
    return list(found.values())


def _declared_comparisons() -> list[_Comparison]:
    found: dict[tuple[str, str], _Comparison] = {}
    for path, module in _modules():
        relative = path.relative_to(ROOT).as_posix()
        for name, value in vars(module).items():
            if not inspect.isfunction(value):
                continue
            try:
                closure = inspect.getclosurevars(value)
            except (TypeError, ValueError):
                continue
            local = closure.nonlocals
            evidence = local.get("evidence")
            declaration = local.get("declaration")
            if not isinstance(evidence, Evidence) or not isinstance(declaration, Declaration):
                continue
            case = local.get("case")
            if not isinstance(case, str) or case not in declaration.cases:
                case = next(iter(declaration.cases))
            found.setdefault(
                (declaration.item, case),
                _Comparison(f"{relative}::{name}", declaration.item, case),
            )
    return [found[key] for key in sorted(found)]


def _stored_records() -> set[tuple[str, str, str]]:
    folder = ROOT / reference_values.RECORDS_DIR
    if not folder.is_dir():
        return set()
    found: set[tuple[str, str, str]] = set()
    for path in sorted(folder.rglob("*.json")):
        relative = path.relative_to(folder).parts
        if len(relative) < 3:
            continue
        for side in reference_values.SIDES:
            suffix = f".{side}.json"
            if relative[-1].endswith(suffix):
                found.add(
                    (
                        f"{'/'.join(relative[:-2])}:{relative[-2]}",
                        relative[-1][: -len(suffix)],
                        side,
                    )
                )
                break
    return found


# ---------------------------------------------------------------------------
# Citations, census and refusal of changed values


def test_the_whole_corpus_citation_join_is_clean():
    result = citation_join.check(ROOT)
    assert isinstance(result, Clean), result
    verdicts = register.verdicts(ROOT)
    scope_in = {key for key, verdict in verdicts.items() if verdict == "scope-in"}
    declared = citation_join.declared(ROOT)
    cited = {entry.item for entry in declared}
    assert scope_in == cited
    assert result.figures["scope_in"] == len(scope_in)
    assert result.figures["citations"] == len(declared)


def test_the_capability_census_has_no_gaps():
    rows = []
    for legacy_path, file in register.register_files(ROOT).items():
        rows.extend(register.read_file(file, legacy_path))
    claims: dict[str, set[str]] = {}
    for entry in citation_join.declared(ROOT):
        claims.setdefault(entry.capability, set()).update({entry.item, *entry.rejected})
    verdicts = {
        row.item.key: str(row.get("verdict")) for row in rows if str(row.get("verdict")) in ("discard", "scope-out")
    }
    result = capability_census.census([row.item.key for row in rows], claims, verdicts)
    assert not isinstance(result, Void), result
    assert result.unclaimed == (), result.unclaimed
    assert result.empty == (), result.empty
    assert result.read == len(rows)


def _changed_value_scalar(value: Any) -> Any:
    if isinstance(value, bool | np.bool_):
        return not bool(value)
    if isinstance(value, int | np.integer):
        return int(value) + 1
    if isinstance(value, float | np.floating):
        old = float(value)
        if not np.isfinite(old):
            return 0.0
        return old + 1.0 if old + 1.0 != old else old - 1.0
    if isinstance(value, complex | np.complexfloating):
        old = complex(value)
        return old + 1.0 if np.isfinite(old) else 1.0 + 0j
    if isinstance(value, str):
        return value + "_changed"
    if isinstance(value, np.datetime64 | np.timedelta64):
        return value + (np.timedelta64(1, "D") if isinstance(value, np.datetime64) else np.timedelta64(1, "h"))
    return None


def _changed_array_value(data: np.ndarray) -> np.ndarray | None:
    baseline = np.array(data, copy=True)
    if baseline.size == 0:
        return None
    array = baseline.copy().reshape(-1)
    kind = baseline.dtype.kind
    if kind in "fc":
        finite = np.flatnonzero(np.isfinite(array))
        if finite.size:
            index = int(finite[0])
            old = array[index]
            new = old + (1.0 if kind == "f" else 1.0 + 1.0j)
            if new == old:
                new = old - 1.0 if old != 0 else old + 1.0
            array[index] = new
        else:
            array[0] = 0.0 if kind == "f" else 0.0 + 0.0j
    elif kind in "iu":
        array[0] = array[0] + 1
    elif kind == "b":
        array[0] = not bool(array[0])
    elif kind == "M":
        array[0] = array[0] + np.timedelta64(1, "D")
    elif kind == "m":
        array[0] = array[0] + np.timedelta64(1, "h")
    elif kind in "US":
        text = str(array[0])
        replacement = ("y" if text.startswith("x") else "x") + text[1:] if text else "x"
        array[0] = replacement
    elif kind == "O":
        element = array[0]
        changed = _changed_value_scalar(element)
        array[0] = changed if changed is not None else f"changed:{type(element).__name__}"
    else:
        return None
    changed = array.reshape(baseline.shape)
    return changed if changed.tobytes() != baseline.tobytes() else None


def _changed_array_gap(data: np.ndarray) -> np.ndarray | None:
    baseline = np.array(data, copy=True)
    if baseline.size == 0:
        return None
    array = baseline.copy().reshape(-1)
    kind = baseline.dtype.kind
    if kind in "fc":
        missing = np.flatnonzero(np.isnan(array))
        if missing.size:
            array[int(missing[0])] = 1.0
        else:
            array[0] = np.nan
    elif kind in "Mm":
        missing = np.flatnonzero(np.isnat(array))
        if missing.size:
            present = np.flatnonzero(~np.isnat(array))
            if present.size:
                array[int(missing[0])] = array[int(present[0])]
            else:
                array[int(missing[0])] = np.array("2000-01-01" if kind == "M" else 1, dtype=baseline.dtype)
        else:
            array[0] = (
                np.array("NaT", dtype=baseline.dtype)
                if kind == "M"
                else np.array(np.timedelta64("NaT"), dtype=baseline.dtype)
            )
    elif kind == "O":
        missing = [
            index
            for index, element in enumerate(array)
            if element is None
            or (isinstance(element, float | np.floating) and np.isnan(element))
            or (isinstance(element, np.datetime64 | np.timedelta64) and np.isnat(element))
        ]
        if missing:
            array[missing[0]] = 1.0
        else:
            array[0] = None
    else:
        return None
    changed = array.reshape(baseline.shape)
    return changed if changed.tobytes() != baseline.tobytes() else None


def _changed_xarray_value(value: xr.DataArray | xr.Dataset, mutate: Callable[[np.ndarray], np.ndarray | None]):
    if isinstance(value, xr.DataArray):
        changed = mutate(np.asarray(value.values))
        if changed is None:
            return None
        return xr.DataArray(changed, coords=value.coords, dims=value.dims, attrs=dict(value.attrs), name=value.name)
    for name in sorted(value.data_vars, key=str):
        variable = value[name]
        changed = mutate(np.asarray(variable.values))
        if changed is None:
            continue
        out = value.copy(deep=True)
        out[name] = variable.copy(data=changed)
        return out
    return None


def _mutated_value(value: Any, mutate: Callable[[np.ndarray], np.ndarray | None]) -> Any:
    if isinstance(value, xr.DataArray | xr.Dataset):
        return _changed_xarray_value(value, mutate)
    if type(value) is np.ndarray:
        return mutate(value)
    if isinstance(value, np.generic):
        changed = mutate(np.asarray([value]))
        if changed is None:
            return None
        return np.asarray(changed).reshape(())[()]
    if type(value) in (bool, int, float, complex, str):
        changed = mutate(np.asarray([value]))
        if changed is None:
            return None
        return type(value)(np.asarray(changed).reshape(()).item())
    return None


def _with_changed_value(outputs: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
    for name in sorted(outputs, key=str):
        changed = _mutated_value(outputs[name], _changed_array_value)
        if changed is not None:
            return name, {**outputs, name: changed}
    return None


def _with_value_where_empty(outputs: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """A legacy result that is empty holds no value to change, so a value put into it has to be refused."""
    for name in sorted(outputs, key=str):
        value = outputs[name]
        if isinstance(value, xr.DataArray) and value.size == 0:
            filled = xr.DataArray(np.zeros((1,) * value.ndim, value.dtype), dims=value.dims, name=value.name)
            return name, {**outputs, name: filled}
    return None


def _with_changed_gap(outputs: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
    for name in sorted(outputs, key=str):
        changed = _mutated_value(outputs[name], _changed_array_gap)
        if changed is not None:
            return name, {**outputs, name: changed}
    return None


def _with_changed_label(outputs: Mapping[str, Any]) -> tuple[str, str, dict[str, Any]] | None:
    for name in sorted(outputs, key=str):
        renamed = f"{name}_label_changed"
        changed = {key: value for key, value in outputs.items() if key != name}
        changed[renamed] = outputs[name]
        return str(name), renamed, changed
    return None


def _changed_coordinate(value: Any) -> Any:
    if isinstance(value, xr.DataArray | xr.Dataset):
        for name in sorted(value.coords, key=str):
            coordinate = value.coords[name]
            if coordinate.size == 0 or coordinate.ndim == 0:
                continue
            changed = _changed_array_value(np.asarray(coordinate.values))
            if changed is None:
                continue
            return value.assign_coords({name: (coordinate.dims, changed)})
        if isinstance(value, xr.DataArray):
            return value.rename(f"{value.name or 'value'}_label_changed")
    return None


def _refused_output(old_value: Any, new_value: Any) -> bool:
    comparison = compare.compare({}, {"value": old_value}, {"value": new_value})
    result = comparison.outputs.get("value")
    return result is None or not result.agrees


def test_every_declared_comparison_refuses_a_changed_value():
    comparisons = _declared_comparisons()
    assert comparisons
    gap_changes = 0
    for comparison in comparisons:
        record = reference_values.load(ROOT, comparison.item, comparison.case, "today")
        assert record.outputs is not None, f"{comparison.where}: no legacy result is stored"
        outputs = dict(record.outputs)

        value_change = _with_changed_value(outputs) or _with_value_where_empty(outputs)
        assert value_change is not None, f"{comparison.where}: no output can hold a changed value"
        name, mutated = value_change
        assert _refused_output(outputs[name], mutated[name]), (
            f"{comparison.where}: changed value of output {name!r} was accepted"
        )

        gap_change = _with_changed_gap(outputs)
        if gap_change is not None:
            gap_changes += 1
            name, mutated = gap_change
            assert _refused_output(outputs[name], mutated[name]), (
                f"{comparison.where}: changed gap of output {name!r} was accepted"
            )

        label_change = _with_changed_label(outputs)
        assert label_change is not None, f"{comparison.where}: no output can hold a changed label"
        old_name, new_name, mutated = label_change
        comparison_changed = compare.compare({}, outputs, mutated)
        assert not comparison_changed.agrees, (
            f"{comparison.where}: renamed output {old_name!r} to {new_name!r} was accepted"
        )

        for name in sorted(outputs, key=str):
            coordinate_change = _changed_coordinate(outputs[name])
            if coordinate_change is None:
                continue
            assert _refused_output(outputs[name], coordinate_change), (
                f"{comparison.where}: changed label of output {name!r} was accepted"
            )
    assert gap_changes > 0


# ---------------------------------------------------------------------------
# Stored values


def test_every_stored_reference_value_is_valid():
    targets = _expected_targets()
    assert targets
    result = reference_values.check(ROOT, targets)
    assert isinstance(result, Clean), result
    declared = {(target.declaration.item, target.case, target.side) for target in targets}
    assert _stored_records() == declared, "a stored record lies outside the declared tests"


# ---------------------------------------------------------------------------
# The reach report over the whole corpus


def test_the_whole_corpus_reach_report_is_clean():
    result = reach.check(ROOT)
    assert isinstance(result, Clean), result
    figures = result.figures
    assert figures["reached"] > 0
    assert isinstance(figures["not_measured"], tuple)
