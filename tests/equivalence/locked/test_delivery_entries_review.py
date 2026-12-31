"""Reviewer's tests of the delivery comparisons, the pairs and the gate of the ledger."""

from __future__ import annotations

import tomllib
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

from hydro_fetch.equivalence import method_pairs
from hydro_fetch.equivalence import red_on_arrival as red

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = "_old_code_to_refactor/from_multidriver_swg"
RAIN_TABLE = f"{SCRIPTS}/_b_gen_wshed-precip-tseries-from-mrms.py:308-335"
RAIN_FILES = f"{SCRIPTS}/_b_gen_wshed-precip-tseries-from-mrms.py:336-346"
LEVELS = f"{SCRIPTS}/_a_dwnld_and_process_water-level-data.py:207-273"

# Each pair of the delivery system and the function that carries its marker.
PAIRS = {
    "swmm-dry-rows": "swmm_series:write",
    "swmm-rain-files": "swmm_series:write",
    "swmm-missing-rain": "deliver:_check_missing",
    "swmm-negative-rain": "rain_gage:check",
    "swmm-rain-stamps": "rain_gage:interval_start",
    "swmm-level-file": "swmm_series:write",
    "swmm-missing-level": "deliver:_check_missing",
    "csv-level-table": "tables:write_csv",
    "shapefile-gage-point": "shapes:write_shapefile",
    "json-station": "tables:write_json",
}


def _new_side(item, inputs, lines=()):
    """Run the registered new side; a missing entry raises, where the corpus test would only wait."""
    return red.new_side(item, ROOT, lines=lines)(inputs)


def test_wet_rows_of_a_new_case_match_the_old_rule():
    """Through `deliver`, two-minute rates keep the positive readings, in inches per hour."""
    frame = pd.DataFrame(
        {"7": [0.0, 50.8, np.nan, 0.254], "8": [-1.0, 0.0, 12.7, 0.0], "9": [0.0, 0.0, 0.0, 0.0]},
        index=pd.date_range("2020-03-01 23:56", periods=4, freq="2min", name="time"),
    )

    found = _new_side(RAIN_TABLE, {"df_mrms_tseries": frame, "mm_per_inch": 25.4})

    rows = sorted(zip(found["station_id"], found["date"], found["time"], strict=True))
    assert rows == [("7", "03/01/2020", "23:58:00"), ("7", "03/02/2020", "00:02:00"), ("8", "03/02/2020", "00:00:00")]
    order = np.lexsort((found["time"], found["date"], found["station_id"]))
    np.testing.assert_allclose(found["precip_in"][order], [2.0, 0.01, 0.5])


def test_a_dry_gage_gets_a_file_and_the_mean_gets_none():
    """The set of files is that of the gages, and a gage without rain holds the two header lines."""
    table = pd.DataFrame(
        {
            "station_id": ["7", "7", "rain_mean"],
            "date": ["03/01/2020"] * 3,
            "time": ["00:00:00", "00:05:00", "00:00:00"],
            "precip_in": [0.4, 0.2, 0.2],
        }
    )
    found = _new_side(RAIN_FILES, {"df_long": table, "gage_ids": ["7", "9", "rain_mean", "bias_corrected"]})

    header = ";;MRMS Precipitation Data\n;;Rainfall (in/hr)\n"
    assert list(found["written_rainfall_files"]) == ["rain_7.dat", "rain_9.dat"]
    assert str(found["content_7"]) == f"{header}03/01/2020\t00:00:00\t0.4\n03/01/2020\t00:05:00\t0.2\n"
    assert str(found["content_9"]) == header


def test_filled_levels_are_taken_away_and_read_ones_stay():
    """Two missing readings in a row are treated, and only the rows that were read are compared."""

    def frames(values):
        index = pd.date_range("2020-06-01 22:00", periods=len(values), freq="6min")
        return [pd.DataFrame({"v": values}, index=index)]

    class Station:
        metadata = {"name": "Duck", "lat": 36.18, "lng": -75.75}

    inputs = {
        "sta": Station(),
        "lst_dfs_wl": frames([1.5, np.nan, np.nan, -0.25]),
        "lst_dfs_tide_pred": frames([1.0, 1.1, 1.2, 1.3]),
        "lst_dfs_hourly_height": frames([2.5]),
    }

    found = _new_side(LEVELS, inputs, lines=((246, 272),))

    assert list(found["swmm_lines"][2:]) == ["06/02/2020\t03:00:00\t1.5", "06/02/2020\t03:18:00\t-0.25"]
    assert list(found["csv_waterlevel"]) == [1.5, -0.25]
    assert list(found["csv_tide"]) == [1.0, 1.3]
    assert list(found["csv_hourly_waterlevel"]) == [2.5]
    assert list(found["gage_point_coordinates"]) == [-75.75, 36.18]


def test_every_delivery_pair_is_listed_marked_and_measured():
    """The ten pairs stand in the committed list and the ledger, and no row of them is unmeasured."""
    listed = {pair.pair_id: pair.current for pair in method_pairs.load_pairs()}
    ledger = tomllib.loads((ROOT / "src/hydro_fetch/equivalence/divergence_ledger.toml").read_text(encoding="utf-8"))

    for pair_id, function in PAIRS.items():
        assert listed.get(pair_id) == f"hydro_fetch.delivery.{function}", pair_id
        measured = [row["measured_consequence"] for row in ledger["row"] if row["pair_id"] == pair_id]
        assert measured, pair_id
        assert all(text.strip() and "unmeasured" not in text for text in measured), pair_id


def test_the_workflow_runs_on_every_branch():
    """No filter narrows the branches, so a commit can pass its checks before it reaches `develop`."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/checks.yml").read_text(encoding="utf-8"))
    triggers = workflow[True]  # YAML 1.1 reads the key `on` as a boolean.

    assert triggers["pull_request"] is None
    assert triggers["push"]["branches"] == ["**"]


def test_the_required_check_needs_the_job_and_the_hook_runs_on_commit():
    """The one required check of both branches needs the job, and the hook has no manual stage."""
    jobs = yaml.safe_load((ROOT / ".github/workflows/checks.yml").read_text(encoding="utf-8"))["jobs"]
    settings = yaml.safe_load((ROOT / ".github/settings.yaml").read_text(encoding="utf-8"))
    rulesets = settings["public_repository"]["rules"]
    hooks = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    hook = next(h for repo in hooks["repos"] for h in repo["hooks"] if h["id"] == "divergence-ledger")

    assert "divergence-ledger" in jobs["checks-passed"]["needs"]
    for branch in ("develop", "main"):
        ruleset = rulesets[branch]
        required = [rule["parameters"] for rule in ruleset["rules"] if rule["type"] == "required_status_checks"]
        checks = [check["context"] for parameters in required for check in parameters["required_status_checks"]]
        assert checks == [jobs["checks-passed"]["name"]]
        assert ruleset["conditions"]["ref_name"]["include"] == [f"refs/heads/{branch}"]
        assert ruleset["enforcement"] == "active"
    assert "stages" not in hook
    assert "default_stages" not in hooks
