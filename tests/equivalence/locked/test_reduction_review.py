"""Review tests: each reduction and delivery picker returns everything its legacy item produces.

A picker's named outputs are all that the new code is compared on (DR-3), so two results that
differ in what a consumer reads must give different outputs. Each test hands a picker two such
results and requires a difference.
"""

from __future__ import annotations

import builtins
import types
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from hydro_fetch.equivalence.lift_runner import run_lift

from ..corpus import delivery, reduction

TIMES = pd.to_datetime(["2015-01-01T00:00:00", "2015-01-01T00:05:00"])


def _picked(monkeypatch: pytest.MonkeyPatch, test: Any, case: dict[str, Any], namespace: dict[str, Any]) -> dict:
    monkeypatch.setattr(builtins, "_hydro_fetch_case", case, raising=False)
    return dict(test.__wrapped__(namespace))


def _differ(left: dict, right: dict) -> bool:
    if set(left) != set(right):
        return True
    return any(not np.array_equal(np.asarray(left[name]), np.asarray(right[name])) for name in left)


@pytest.mark.parametrize("name", ["test_swmm_files_plain", "test_swmm_files_with_mean_and_flag"])
def test_the_rainfall_file_contents_are_compared(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str):
    seen = []
    for depth in ("0.1", "9.9"):
        folder = tmp_path / depth
        folder.mkdir()
        (folder / "rain_101.dat").write_text(
            f";;MRMS Precipitation Data\n;;Rainfall (in/hr)\n01/01/2015\t00:00:00\t{depth}\n", encoding="utf-8"
        )
        seen.append(_picked(monkeypatch, getattr(delivery, name), {"folder": str(folder), "gage_ids": ["101"]}, {}))
    assert _differ(*seen)


@pytest.mark.parametrize("name", ["test_aorc_csv", "test_mrms_csv"])
def test_the_cell_ids_of_a_written_series_are_compared(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str):
    seen = []
    for index, ids in enumerate((("10", "3"), ("3", "10"))):
        path = tmp_path / f"{index}.csv"
        pd.DataFrame([[1.0, 2.0, 1.5]], index=TIMES[:1], columns=[*ids, "rain_mean"]).to_csv(path)
        seen.append(_picked(monkeypatch, getattr(reduction, name), {"csv": str(path)}, {}))
    assert _differ(*seen)


@pytest.mark.parametrize("name", ["test_series_plain", "test_series_flagged"])
def test_the_cell_ids_of_a_series_are_compared(monkeypatch: pytest.MonkeyPatch, name: str):
    seen = []
    for ids in ((10, 3), (3, 10)):
        frame = pd.DataFrame([[1.0, 2.0, 1.5]], index=TIMES[:1], columns=[*ids, "rain_mean"])
        namespace = {"create_time_series": lambda ds, cells, frame=frame: frame}
        case = {"ds_rain": None, "df_rain_at_subs_unique": None}
        seen.append(_picked(monkeypatch, getattr(reduction, name), case, namespace))
    assert _differ(*seen)


@pytest.mark.parametrize("name", ["test_nearest_cells_two_subs", "test_nearest_cells_shared_cell"])
def test_the_ids_of_the_nearest_cells_are_compared(monkeypatch: pytest.MonkeyPatch, name: str):
    seen = []
    for ids in ([0, 3], [10, 13]):
        frame = pd.DataFrame({"x_lon": [260.0, 261.0], "y_lat": [30.0, 31.0]}, index=ids)
        namespace = {"return_gridcells_nearest_subcatchments": lambda ds, subs, frame=frame: (frame, frame)}
        seen.append(_picked(monkeypatch, getattr(reduction, name), {"ds_rain": None, "gdf_subs": None}, namespace))
    assert _differ(*seen)


@pytest.mark.parametrize("name", ["test_nearest_aorc_distinct", "test_nearest_aorc_shared_cell"])
def test_the_ids_of_the_nearest_aorc_cells_are_compared(monkeypatch: pytest.MonkeyPatch, name: str):
    seen = []
    for ids in ([0, 3], [10, 13]):
        frame = pd.DataFrame({"x_lon": [260.0, 261.0], "y_lat": [30.0, 31.0]}, index=ids)
        namespace = {"df_aorc_at_subs_unique": frame, "sys": types.SimpleNamespace(calls=[])}
        seen.append(_picked(monkeypatch, getattr(reduction, name), {}, namespace))
    assert _differ(*seen)


def test_the_column_names_of_the_subcatchment_table_are_compared(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    seen = []
    for index, header in enumerate((",subcatchment_id,raingage_id", ",raingage_id,subcatchment_id")):
        path = tmp_path / f"{index}.csv"
        path.write_text(f"{header}\n0,A,10\n1,B,3\n", encoding="utf-8")
        case = {"f_out_b_csv_subs_w_mrms_grid": str(path)}
        seen.append(_picked(monkeypatch, reduction.test_subs_table, case, {}))
    assert _differ(*seen)


def test_the_corrected_file_set_holds_the_gages_only():
    gages = np.asarray(["rain_101.dat", "rain_102.dat", "rain_103.dat"])
    old = np.asarray([*gages, "rain_bias_corrected.dat", "rain_rain_mean.dat"])
    assert delivery._right_files_with_mean_and_flag(gages)
    assert not delivery._right_files_with_mean_and_flag(old)


def test_a_series_case_reaches_the_bias_correction_refusal():
    """The legacy series step stops a flagged input with a gap, so one case has to record that stop."""
    root = Path(__file__).resolve().parents[3]
    reached = []
    for target in reduction.EXPECTED:
        if target.declaration is not reduction._prepare_series or target.side != "today":
            continue
        outputs = run_lift(root, target.declaration, target.picker, case=target.case).outputs
        reached.extend(name for name, value in outputs.items() if "misalignment" in str(value))
    assert reached, "no case's outputs record the legacy 'misalignment in bias correction status' exit"


def test_a_refused_series_case_compares_the_refusal_only():
    """The legacy step returns no table once it exits, so what runs on after a stand-in is not its result.

    A table compared there makes new code that refuses like the legacy step fail, and the number of
    messages follows the legacy loop over ordered cell pairs rather than anything a caller reads.
    """
    root = Path(__file__).resolve().parents[3]
    refused = 0
    for target in reduction.EXPECTED:
        if target.declaration is not reduction._prepare_series or target.side != "today":
            continue
        outputs = run_lift(root, target.declaration, target.picker, case=target.case).outputs
        messages = sum(str(value).count("misalignment") for value in outputs.values())
        if not messages:
            continue
        refused += 1
        assert not {"series", "rain_mean", "bias_corrected"} & set(outputs), target.case
        assert messages == 1, target.case
    assert refused
