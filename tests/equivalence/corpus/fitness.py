"""Equivalence tests of the 32 fitness rows (chunk C5).

Each test declares its legacy item, its preparation, its named cases and its picker. The old text
runs on a fresh build of the case; the picker returns the named outputs in the common form. The
stored values and their check live beside these declarations.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import xarray as xr

from hydro_fetch.equivalence import corpus_record, reference_values
from hydro_fetch.equivalence import red_on_arrival as red
from hydro_fetch.equivalence.capability_census import RejectedArms
from hydro_fetch.equivalence.decorator import Evidence, equivalence
from hydro_fetch.equivalence.licence import Exact
from hydro_fetch.equivalence.lift_runner import Case, lift
from hydro_fetch.equivalence.range_cutter import RULE, cut_range, label
from hydro_fetch.equivalence.reference_values import Expected

ROOT = Path(__file__).resolve().parents[3]

LEGACY = "_old_code_to_refactor"
UTILS = f"{LEGACY}/hpc/__utils.py"
WL = f"{LEGACY}/from_multidriver_swg/_a_dwnld_and_process_water-level-data.py"
BGEN = f"{LEGACY}/from_multidriver_swg/_b_gen_wshed-precip-tseries-from-mrms.py"
CGEN = f"{LEGACY}/from_multidriver_swg/_c_gen_ncei_hrly_and_daily_data.py"
DA2 = f"{LEGACY}/hpc/_da2_resampling_to_same_tstep.py"
DA3 = f"{LEGACY}/hpc/_da3_qaqc_resampling.py"
DA3B = f"{LEGACY}/hpc/_da3b_qaqc_preprocessing.py"
CMB = f"{LEGACY}/hpc/_da_cmbn_to_dly_ncs_frmtd_for_RainyDay.py"
HB2 = f"{LEGACY}/hpc/_hb2_generate_annual_statistics_plots_stageIV.py"
A0 = f"{LEGACY}/local/a0_qaqc_bias_corrected_mrms_data.py"
A2 = f"{LEGACY}/local/a2_create_mrms_vs_gage_csv.py"
BGENV = f"{LEGACY}/local/b_generate_visualizations_of_gaga_vs_mrms_events.py"
DCMP = f"{LEGACY}/local/d_compare_gaga_vs_mrms_events_vs_stageIV.py"

UTILS_PATHS = f"{UTILS}:6-18"
WL_TEST = f"{WL}:308-317"
WL_COMPARE = f"{WL}:318-346"
WL_SUCCEEDED = f"{WL}:347-355"
WL_LOOP = f"{WL}:356-385"
BGEN_HEXBINS = f"{BGEN}:150-175"
CGEN_FIND = f"{CGEN}:36-45"
CGEN_FILTER = f"{CGEN}:46-50"
CGEN_PLOTS = f"{CGEN}:51-100"
DA2_DUP = f"{DA2}:140-155"
DA2_TOTAL = f"{DA2}:215-220"
DA2_DIAG = f"{DA2}:450-558"
DA3_MONTH = f"{DA3}:105-223"
DA3_YEAR = f"{DA3}:224-289"
DA3B_LOAD = f"{DA3B}:27-37"
DA3B_GROUPS = f"{DA3B}:71-128"
CMB_CENTER = f"{CMB}:411-428"
HB2_ANOMALY = f"{HB2}:100-121"
A0_DIST = f"{A0}:72-90"
A0_FRAC = f"{A0}:91-94"
A0_HEXBIN = f"{A0}:95-162"
A0_LOAD = f"{A0}:163-168"
A0_YEARLY = f"{A0}:173-193"
A0_MONTHLY = f"{A0}:194-212"
A2_MERGE = f"{A2}:83-100"
BGENV_MASK = f"{BGENV}:37-41"
BGENV_FILTER = f"{BGENV}:42-55"
BGENV_HIST = f"{BGENV}:133-147"
BGENV_ALL = f"{BGENV}:148-230"
DCMP_LOAD = f"{DCMP}:53-88"
DCMP_CI = f"{DCMP}:397-404"
DCMP_HIST = f"{DCMP}:405-449"

# Supporting ranges of other rows that a lift of a fitness row needs.
UTILS_REGRID = f"{UTILS}:105-134"
UTILS_CLIP = f"{UTILS}:94-104"
UTILS_ST4 = f"{UTILS}:78-93"
UTILS_ZARR = f"{UTILS}:70-77"
DA2_ESTIMATE = f"{DA2}:221-265"
DA3_RESUME_MONTH = f"{DA3}:82-90"
DA3_RESUME_DAY = f"{DA3}:91-99"
DA3B_WRITE = f"{DA3B}:38-70"

REJECT_BGEN_DIST = f"{BGEN}:27-46"
REJECT_BGEN_FRAC = f"{BGEN}:47-50"
REJECT_BGEN_HEXBIN = f"{BGEN}:51-117"
REJECT_DA3_DUP = f"{DA3}:65-81"
REJECT_I_EXTRACT_DUP = f"{LEGACY}/hpc/_i_extract_mrms_at_gages.py:53-68"
REJECT_DCMP_MASK = f"{DCMP}:89-94"


def _evidence(
    path: str,
    first: int,
    last: int,
    capability: str,
    operation_class: str = "elementwise",
    rejected: tuple[str, ...] = (),
) -> Evidence:
    return Evidence(
        path=path,
        start_line=first,
        end_line=last,
        segment_digest=label(RULE, cut_range(ROOT, path, first, last)),
        extraction_method="lifted",
        operation_class=operation_class,
        rejected_arms=RejectedArms(capability, rejected),
        reference_value=None,
        known_limits=(),
    )


def _fixed_picks():
    """A fixed table of bootstrap picks, computed without any random generator."""
    return np.array([((index * 2654435761) >> 13) % 8 for index in range(64 * 8)], dtype=np.int64).reshape(64, 8)


def _ci_dif():
    return np.array([0.1, -0.2, 0.0, 0.3, 0.1, 0.2, -0.1, 0.4], dtype="float64")


# ---- F1: file paths and the January 2015 bad-data omission dates ----


def _utils_paths_values():
    return {}


def _utils_paths_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    return {}


@lift(UTILS_PATHS, cases={"default": Case(values=_utils_paths_values, build=_utils_paths_build)})
def _prepare_utils_paths(loaded):
    return {"pd": pd}, {}


def _pick_utils_paths(namespace):
    dates = namespace["dates_to_omit_for_rainyday"]
    return {
        "dates": np.array([str(pd.Timestamp(value).date()) for value in dates], dtype=str),
    }


test_utils_paths = equivalence(
    _evidence(UTILS, 6, 18, "paths and bad-data omission dates"),
    declaration=_prepare_utils_paths,
    new=red.new_side(UTILS_PATHS),
    licences={"dates": Exact()},
)(_pick_utils_paths)


# ---- F2: one statistical test's p-value decides reject or fail_to_reject ----


def _wl_test_values():
    return {"reject_p": 0.01, "fail_p": 0.2, "alpha": 0.05}


def _wl_test_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    import types

    def make(pvalue):
        def test(x, y):
            return types.SimpleNamespace(pvalue=pvalue)

        return test

    return {
        "reject_test": make(values["reject_p"]),
        "fail_test": make(values["fail_p"]),
        "alpha": values["alpha"],
    }


@lift(WL_TEST, cases={"default": Case(values=_wl_test_values, build=_wl_test_build)})
def _prepare_wl_test(loaded):
    return {}, {"builtins._hydro_fetch_case": loaded}


def _pick_wl_test(namespace):
    import builtins

    loaded = vars(builtins)["_hydro_fetch_case"]
    function = namespace["perform_statistical_test"]
    reject_p, reject_result = function(loaded["reject_test"], None, None, loaded["alpha"])
    fail_p, fail_result = function(loaded["fail_test"], None, None, loaded["alpha"])
    return {
        "reject_pvalue": np.float64(reject_p),
        "reject_result": np.str_(reject_result),
        "fail_pvalue": np.float64(fail_p),
        "fail_result": np.str_(fail_result),
    }


test_perform_statistical_test = equivalence(
    _evidence(WL, 308, 317, "reject a statistical null hypothesis at a threshold", "elementwise"),
    declaration=_prepare_wl_test,
    new=red.new_side(WL_TEST),
    licences={name: Exact() for name in ("reject_pvalue", "reject_result", "fail_pvalue", "fail_result")},
)(_pick_wl_test)


# ---- F3: compare two samples with Cramer-von Mises and rank sums ----


def _wl_compare_values():
    return {
        "same": np.array([1.0, 2.0, 3.0, 4.0, 5.0, 6.0], dtype="float64"),
        "shifted": np.array([6.0, 7.0, 8.0, 9.0, 10.0, 11.0], dtype="float64"),
    }


def _wl_compare_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    return {"same": values["same"], "shifted": values["shifted"]}


@lift(
    WL_COMPARE,
    supporting=(WL_TEST,),
    cases={"default": Case(values=_wl_compare_values, build=_wl_compare_build)},
)
def _prepare_wl_compare(loaded):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import scipy.stats

    return {"stats": scipy.stats, "pd": pd, "np": np, "plt": plt}, {"builtins._hydro_fetch_case": loaded}


def _pick_wl_compare(namespace):
    import builtins
    import re

    import matplotlib.pyplot as plt

    def caption_text():
        lines = []
        for number in sorted(plt.get_fignums()):
            figure = plt.figure(number)
            lines.extend(text.get_text() for text in figure.texts)
            lines.extend(text.get_text() for axis in figure.axes for text in axis.texts)
        return "\n".join(lines)

    def summary(caption):
        found = {}
        for kind in ("mean", "median"):
            match = re.search(
                r"(\w+) " + kind + r", (\w+) " + kind + r" = (-?[0-9.]+), (-?[0-9.]+) \(perc dif = (-?[0-9.]+)%\)",
                caption,
            )
            if match is None:
                raise ValueError(f"no {kind} summary in caption: {caption!r}")
            first_name, second_name, first_value, second_value, percent = match.groups()
            found[kind] = {
                first_name: float(first_value),
                second_name: float(second_value),
                "percent": float(percent),
            }
        return found

    loaded = vars(builtins)["_hydro_fetch_case"]
    function = namespace["compare_stats"]
    s1 = pd.Series(loaded["same"], name="six_minute")
    s2 = pd.Series(loaded["same"], name="hourly")
    cvm_same, rank_same = function(s1, s2, "same", plot=True)
    same = summary(caption_text())
    plt.close("all")
    s3 = pd.Series(loaded["shifted"], name="hourly")
    cvm_diff, rank_diff = function(s1, s3, "different", plot=True)
    different = summary(caption_text())
    plt.close("all")
    return {
        "cvm_same": np.str_(cvm_same),
        "ranksum_same": np.str_(rank_same),
        "cvm_diff": np.str_(cvm_diff),
        "ranksum_diff": np.str_(rank_diff),
        "same_mean_six_minute": np.float64(same["mean"]["six_minute"]),
        "same_mean_hourly": np.float64(same["mean"]["hourly"]),
        "same_mean_percent_difference": np.float64(same["mean"]["percent"]),
        "same_median_six_minute": np.float64(same["median"]["six_minute"]),
        "same_median_hourly": np.float64(same["median"]["hourly"]),
        "same_median_percent_difference": np.float64(same["median"]["percent"]),
        "different_mean_six_minute": np.float64(different["mean"]["six_minute"]),
        "different_mean_hourly": np.float64(different["mean"]["hourly"]),
        "different_mean_percent_difference": np.float64(different["mean"]["percent"]),
        "different_median_six_minute": np.float64(different["median"]["six_minute"]),
        "different_median_hourly": np.float64(different["median"]["hourly"]),
        "different_median_percent_difference": np.float64(different["median"]["percent"]),
    }


def _wl_compare_hand_worked(outputs):
    return (
        np.isclose(outputs["same_mean_six_minute"], 3.5)
        and np.isclose(outputs["same_mean_hourly"], 3.5)
        and np.isclose(outputs["same_mean_percent_difference"], 0.0)
        and np.isclose(outputs["same_median_six_minute"], 3.5)
        and np.isclose(outputs["same_median_hourly"], 3.5)
        and np.isclose(outputs["same_median_percent_difference"], 0.0)
        and np.isclose(outputs["different_mean_six_minute"], 3.5)
        and np.isclose(outputs["different_mean_hourly"], 8.5)
        and np.isclose(outputs["different_mean_percent_difference"], 143.0)
        and np.isclose(outputs["different_median_six_minute"], 3.5)
        and np.isclose(outputs["different_median_hourly"], 8.5)
        and np.isclose(outputs["different_median_percent_difference"], 143.0)
    )


test_compare_stats = equivalence(
    _evidence(WL, 318, 346, "two-sample distribution comparison", "reduction"),
    declaration=_prepare_wl_compare,
    new=red.new_side(WL_COMPARE),
    licences={
        name: Exact()
        for name in (
            "cvm_same",
            "ranksum_same",
            "cvm_diff",
            "ranksum_diff",
            "same_mean_six_minute",
            "same_mean_hourly",
            "same_mean_percent_difference",
            "same_median_six_minute",
            "same_median_hourly",
            "same_median_percent_difference",
            "different_mean_six_minute",
            "different_mean_hourly",
            "different_mean_percent_difference",
            "different_median_six_minute",
            "different_median_hourly",
            "different_median_percent_difference",
        )
    },
    hand_worked=_wl_compare_hand_worked,
)(_pick_wl_compare)


# ---- F4: a reject result means the distributions differ ----


def _wl_succeeded_values():
    return {}


def _wl_succeeded_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    return {}


@lift(WL_SUCCEEDED, cases={"default": Case(values=_wl_succeeded_values, build=_wl_succeeded_build)})
def _prepare_wl_succeeded(loaded):
    return {}, {}


def _pick_wl_succeeded(namespace):
    function = namespace["succeeded_stat_test"]
    return {
        "reject_succeeded": np.bool_(function("reject")),
        "fail_succeeded": np.bool_(function("fail_to_reject")),
    }


test_succeeded_stat_test = equivalence(
    _evidence(WL, 347, 355, "turn a statistical test result into a success flag", "elementwise"),
    declaration=_prepare_wl_succeeded,
    new=red.new_side(WL_SUCCEEDED),
    licences={"reject_succeeded": Exact(), "fail_succeeded": Exact()},
)(_pick_wl_succeeded)


# ---- F5: walk forward year by year until the hourly data matches the 6-minute data ----


def _wl_loop_values():
    return {
        "hourly_times": [
            "2014-12-31T00:00:00",
            "2015-01-01T00:00:00",
            "2015-01-01T12:00:00",
            "2015-01-02T00:00:00",
            "2015-01-02T12:00:00",
        ],
        "hourly_values": np.array([0.5, 1.0, 1.5, 2.0, 2.5], dtype="float64"),
        "six_min_times": [
            "2014-12-31T00:00:00",
            "2015-01-01T00:00:00",
            "2015-01-01T06:00:00",
            "2015-01-01T18:00:00",
            "2015-01-02T00:00:00",
        ],
        "six_min_values": np.array([0.5, 1.0, 1.5, 2.0, 2.0], dtype="float64"),
    }


def _wl_loop_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    hourly = pd.DataFrame(
        {"surge_ft_hrly": values["hourly_values"]},
        index=pd.to_datetime(values["hourly_times"], format="%Y-%m-%dT%H:%M:%S"),
    )
    six_min = pd.DataFrame(
        {"surge_ft": values["six_min_values"]},
        index=pd.to_datetime(values["six_min_times"], format="%Y-%m-%dT%H:%M:%S"),
    )
    return {"df_comb_hrly": hourly, "df_comb": six_min}


@lift(
    WL_LOOP,
    supporting=(WL_TEST, WL_COMPARE, WL_SUCCEEDED),
    cases={"default": Case(values=_wl_loop_values, build=_wl_loop_build)},
)
def _prepare_wl_loop(loaded):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import scipy.stats
    from tqdm import tqdm

    return {
        "pd": pd,
        "np": np,
        "plt": plt,
        "stats": scipy.stats,
        "tqdm": tqdm,
        "df_comb_hrly": loaded["df_comb_hrly"],
        "df_comb": loaded["df_comb"],
    }, {}


def _pick_wl_loop(namespace):
    import matplotlib.pyplot as plt

    plt.close("all")
    return {
        "start_date": np.str_(str(namespace["start_date"])),
        "cmv_all": np.str_(namespace["cmv_result_all"]),
        "ranksum_all": np.str_(namespace["ranksum_result_all"]),
        "cmv_daily_max": np.str_(namespace["cmv_result_daily_max"]),
        "ranksum_daily_max": np.str_(namespace["ranksum_result_daily_max"]),
        "subset_rows": np.int64(len(namespace["df_comb_hrly_subset"])),
    }


test_hourly_matches_daily_max = equivalence(
    _evidence(WL, 356, 385, "walk forward year by year until hourly matches 6-minute data", "reduction"),
    declaration=_prepare_wl_loop,
    new=red.new_side(WL_LOOP),
    licences={
        name: Exact()
        for name in ("start_date", "cmv_all", "ranksum_all", "cmv_daily_max", "ranksum_daily_max", "subset_rows")
    },
)(_pick_wl_loop)


# ---- F6: hexbin plots of the daily totals, overall and by year ----


def _bgen_hexbins_values():
    dates = []
    for year in (2014, 2015):
        for day in range(1, 25):
            dates.append(f"{year}-01-{day:02d}T00:00:00")
    period = 24
    reference = np.resize(np.array([10.0, 20.0, 30.0, 40.0], dtype="float64"), period)
    first_bias = np.resize(np.array([10.0, 20.0, 30.0, 5.0], dtype="float64"), period)
    second_bias = np.resize(np.array([10.0, 20.0, 5.0, 5.0], dtype="float64"), period)
    first_nonbias = np.resize(np.array([10.0, 20.0, 5.0, 5.0], dtype="float64"), period)
    second_nonbias = np.resize(np.array([10.0, 5.0, 5.0, 5.0], dtype="float64"), period)
    return {
        "dates": dates,
        "biascorrected": np.concatenate((first_bias, second_bias)),
        "nonbiascorrected": np.concatenate((first_nonbias, second_nonbias)),
        "reference": np.concatenate((reference, reference)),
    }


def _bgen_hexbins_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    dataset = xr.Dataset(
        {
            "mrms_biascorrected_daily_totals_mm": (("date",), values["biascorrected"]),
            "mrms_nonbiascorrected_daily_totals_mm": (("date",), values["nonbiascorrected"]),
            "ref_daily_totals_mm": (("date",), values["reference"]),
        },
        coords={"date": pd.to_datetime(values["dates"], format="%Y-%m-%dT%H:%M:%S").astype("datetime64[ns]")},
    )
    return {"ds_qaqc": dataset, "fld_out_b": str(folder) + "/"}


@lift(
    BGEN_HEXBINS,
    supporting=(A0_DIST, A0_FRAC, A0_HEXBIN),
    cases={"default": Case(values=_bgen_hexbins_values, build=_bgen_hexbins_build)},
)
def _prepare_bgen_hexbins(loaded):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    records: list[dict[str, Any]] = []
    loaded["records"] = records

    class _Plot:
        def __getattr__(self, item):
            return getattr(plt, item)

        def savefig(self, *args, **kwargs):
            figure = plt.gcf()
            records.append(
                {
                    "titles": [axis.get_title() for axis in figure.axes],
                    "xlabels": [axis.get_xlabel() for axis in figure.axes],
                    "ylabels": [axis.get_ylabel() for axis in figure.axes],
                    "suptitle": (
                        figure.get_suptitle()
                        if hasattr(figure, "get_suptitle")
                        else (figure._suptitle.get_text() if figure._suptitle is not None else "")
                    ),
                    "texts": [text.get_text() for text in figure.texts]
                    + [text.get_text() for axis in figure.axes for text in axis.texts],
                }
            )
            plt.savefig(*args, **kwargs)
            plt.close(figure)

        def close(self, *args, **kwargs):
            plt.close(*args, **kwargs)

    return {
        "pd": pd,
        "np": np,
        "Path": Path,
        "plt": _Plot(),
        "ds_qaqc": loaded["ds_qaqc"],
        "fld_out_b": loaded["fld_out_b"],
    }, {"builtins._hydro_fetch_case": loaded}


def _pick_bgen_hexbins(namespace):
    import builtins
    import re

    records = vars(builtins)["_hydro_fetch_case"]["records"]
    titles = [title for record in records for title in record["titles"]]
    percentages = [float(match.group(1)) for title in titles if (match := re.search(r"line: ([0-9.]+)%", title))]
    daily = namespace["df_qaqc_daily"]
    return {
        "agreement_percentages": np.array(percentages, dtype="float64"),
        "biascorrected_values": np.asarray(daily["mrms_biascorrected_daily_totals_mm"].to_numpy(), dtype="float64"),
        "nonbiascorrected_values": np.asarray(
            daily["mrms_nonbiascorrected_daily_totals_mm"].to_numpy(), dtype="float64"
        ),
        "reference_values": np.asarray(daily["ref_daily_totals_mm"].to_numpy(), dtype="float64"),
        "dates": np.array([str(pd.Timestamp(value).date()) for value in daily.index], dtype=str),
        "years": np.asarray(namespace["years"], dtype="int64"),
    }


def _bgen_hexbins_hand_worked(outputs):
    years = outputs["years"].tolist()
    bias = outputs["biascorrected_values"]
    nonbias = outputs["nonbiascorrected_values"]
    return (
        years == [2014, 2015]
        and np.allclose(outputs["agreement_percentages"], [62.5, 37.5, 75.0, 50.0, 50.0, 25.0])
        and np.isclose(bias[:24].sum(), 390.0)
        and np.isclose(bias[24:].sum(), 240.0)
        and np.isclose(nonbias[:24].sum(), 240.0)
        and np.isclose(nonbias[24:].sum(), 150.0)
        and np.isclose(outputs["reference_values"].sum(), 1200.0)
    )


test_daily_hexbins = equivalence(
    _evidence(BGEN, 150, 175, "hexbin plots of daily totals", "elementwise"),
    declaration=_prepare_bgen_hexbins,
    new=red.new_side(BGEN_HEXBINS),
    licences={
        name: Exact()
        for name in (
            "agreement_percentages",
            "biascorrected_values",
            "nonbiascorrected_values",
            "reference_values",
            "dates",
            "years",
        )
    },
    hand_worked=_bgen_hexbins_hand_worked,
)(_pick_bgen_hexbins)


# ---- F7: stations whose record spans enough years ----


def _cgen_find_values():
    return {
        "stations": ["A", "A", "B", "C", "C"],
        "dates": [
            "2010-01-01T00:00:00",
            "2015-01-01T00:00:00",
            "2012-01-01T00:00:00",
            "2011-01-01T00:00:00",
            "2018-01-01T00:00:00",
        ],
        "min_record_length": 3,
        "cutoff": 2,
    }


def _cgen_find_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    frame = pd.DataFrame(
        {
            "STATION": values["stations"],
            "DATE": pd.to_datetime(values["dates"], format="%Y-%m-%dT%H:%M:%S"),
        }
    )
    return {
        "df": frame,
        "min_record_length": values["min_record_length"],
        "cutoff": values["cutoff"],
    }


@lift(CGEN_FIND, cases={"default": Case(values=_cgen_find_values, build=_cgen_find_build)})
def _prepare_cgen_find(loaded):
    return {"min_record_length": loaded["min_record_length"]}, {"builtins._hydro_fetch_case": loaded}


def _pick_cgen_find(namespace):
    import builtins

    loaded = vars(builtins)["_hydro_fetch_case"]
    found = namespace["find_stations_with_min_record_length"](loaded["df"], "STATION", "DATE", loaded["cutoff"])
    return {"stations": np.array([str(value) for value in found], dtype=str)}


test_find_stations_min_record = equivalence(
    _evidence(CGEN, 36, 45, "find stations with a minimum record length", "reduction"),
    declaration=_prepare_cgen_find,
    new=red.new_side(CGEN_FIND),
    licences={"stations": Exact()},
)(_pick_cgen_find)


# ---- F8: filter stations by the minimum record length ----


def _cgen_filter_values():
    return {
        "stations": ["A", "A", "B", "B"],
        "dates": [
            "2010-01-01T00:00:00",
            "2015-01-01T00:00:00",
            "2012-01-01T00:00:00",
            "2013-01-01T00:00:00",
        ],
        "prcp": np.array([1.0, 2.0, 3.0, 4.0], dtype="float64"),
        "min_record_length": 3,
    }


def _cgen_filter_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    frame = pd.DataFrame(
        {
            "STATION": values["stations"],
            "DATE": pd.to_datetime(values["dates"], format="%Y-%m-%dT%H:%M:%S"),
            "PRCP": values["prcp"],
        }
    )
    return {"df": frame, "min_record_length": values["min_record_length"]}


@lift(
    CGEN_FILTER,
    supporting=(CGEN_FIND,),
    cases={"default": Case(values=_cgen_filter_values, build=_cgen_filter_build)},
)
def _prepare_cgen_filter(loaded):
    return {"min_record_length": loaded["min_record_length"]}, {"builtins._hydro_fetch_case": loaded}


def _pick_cgen_filter(namespace):
    import builtins

    loaded = vars(builtins)["_hydro_fetch_case"]
    result = namespace["filter_stations_with_min_record"](loaded["df"])
    return {
        "stations": np.array([str(value) for value in result["STATION"].tolist()], dtype=str),
        "dates": np.array([str(pd.Timestamp(value).date()) for value in result["DATE"].tolist()], dtype=str),
        "prcp": np.asarray(result["PRCP"].to_numpy(), dtype="float64"),
    }


test_filter_stations_min_record = equivalence(
    _evidence(CGEN, 46, 50, "keep only stations with a minimum record length", "reduction"),
    declaration=_prepare_cgen_filter,
    new=red.new_side(CGEN_FILTER),
    licences={name: Exact() for name in ("stations", "dates", "prcp")},
)(_pick_cgen_filter)


# ---- F9: quality-control plots of NCEI precipitation records ----


def _cgen_plots_values():
    return {
        "stations": ["A", "A", "A", "A", "A", "B", "B", "B", "B"],
        "dates": [
            "2015-01-01T00:00:00",
            "2015-01-01T01:30:00",
            "2015-01-01T03:00:00",
            "2015-01-02T00:00:00",
            "2015-01-03T00:00:00",
            "2015-01-01T00:00:00",
            "2015-01-01T02:00:00",
            "2015-01-02T00:00:00",
            "2015-01-03T00:00:00",
        ],
        "prcp": np.array([1.0, 0.0, 2.0, 0.5, 1.5, 999.99, 3.0, 2.0, 4.0], dtype="float64"),
        "resolution": "1h",
        "bad_resolution": "2h",
    }


def _cgen_plots_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    frame = pd.DataFrame(
        {
            "STATION": values["stations"],
            "DATE": pd.to_datetime(values["dates"], format="%Y-%m-%dT%H:%M:%S"),
            "PRCP": values["prcp"],
        }
    )
    return {"df": frame, "resolution": values["resolution"], "bad_resolution": values["bad_resolution"]}


@lift(
    CGEN_PLOTS,
    adapted=True,
    cases={"default": Case(values=_cgen_plots_values, build=_cgen_plots_build)},
)
def _prepare_cgen_plots(loaded):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    return {"plt": plt}, {"builtins._hydro_fetch_case": loaded}


def _cgen_plots_hand_worked(outputs):
    return np.allclose(outputs["line_y"], [11.0, 5.0, 21.0, 9.0])


def _pick_cgen_plots(namespace):
    import builtins

    import matplotlib.pyplot as plt

    loaded = vars(builtins)["_hydro_fetch_case"]
    function = namespace["gen_qaqc_plots"]
    function(loaded["df"], loaded["bad_resolution"])
    function(loaded["df"], loaded["resolution"])
    line_y = []
    for number in sorted(plt.get_fignums()):
        figure = plt.figure(number)
        for axis in figure.axes:
            for line in axis.lines:
                line_y.extend(float(value) for value in np.asarray(line.get_ydata(), dtype="float64").reshape(-1))
    plt.close("all")
    return {
        "line_y": np.array(line_y, dtype="float64"),
    }


test_gen_qaqc_plots = equivalence(
    _evidence(CGEN, 51, 100, "quality-control plots of station precipitation records", "elementwise"),
    declaration=_prepare_cgen_plots,
    new=red.new_side(CGEN_PLOTS),
    licences={"line_y": Exact()},
    hand_worked=_cgen_plots_hand_worked,
)(_pick_cgen_plots)


# ---- F10: duplicate values along a dimension ----


def _da2_dup_values():
    return {
        "clean_lat": np.array([30.0, 31.0], dtype="float64"),
        "dup_lat": np.array([30.0, 30.0], dtype="float64"),
        "lon": np.array([260.0, 261.0], dtype="float64"),
    }


def _da2_dup_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    class _Bad:
        def __getitem__(self, dim):
            raise ValueError("broken dimension")

        def close(self):
            return None

    clean = xr.Dataset(
        {"v": (("latitude", "longitude"), np.zeros((2, 2), dtype="float64"))},
        coords={"latitude": values["clean_lat"], "longitude": values["lon"]},
    )
    duplicate = xr.Dataset(
        {"v": (("latitude", "longitude"), np.zeros((2, 2), dtype="float64"))},
        coords={"latitude": values["dup_lat"], "longitude": values["lon"]},
    )
    return {"clean": clean, "duplicate": duplicate, "bad": _Bad()}


@lift(DA2_DUP, cases={"default": Case(values=_da2_dup_values, build=_da2_dup_build)})
def _prepare_da2_dup(loaded):
    return {}, {"builtins._hydro_fetch_case": loaded}


def _pick_da2_dup(namespace):
    import builtins

    loaded = vars(builtins)["_hydro_fetch_case"]
    function = namespace["check_duplicates"]
    return {
        "clean": np.str_(function(loaded["clean"])),
        "duplicate": np.str_(function(loaded["duplicate"])),
        "failed": np.str_(function(loaded["bad"])),
    }


test_check_duplicates = equivalence(
    _evidence(
        DA2,
        140,
        155,
        "duplicate latitude or longitude check",
        "elementwise",
        rejected=(REJECT_DA3_DUP, REJECT_I_EXTRACT_DUP),
    ),
    declaration=_prepare_da2_dup,
    new=red.new_side(DA2_DUP),
    licences={"clean": Exact(), "duplicate": Exact(), "failed": Exact()},
    verdicts={REJECT_DA3_DUP: "discard", REJECT_I_EXTRACT_DUP: "discard"},
)(_pick_da2_dup)


# ---- F11: domain-mean daily rainfall total ----


def _da2_total_values():
    return {
        "times": ["2015-01-01T00:00:00", "2015-01-01T01:00:00"],
        "lat": np.array([30.0, 31.0], dtype="float64"),
        "lon": np.array([260.0, 261.0], dtype="float64"),
        "rates": np.array(
            [[[1.0, 2.0], [3.0, 4.0]], [[5.0, 6.0], [7.0, 8.0]]],
            dtype="float64",
        ),
    }


def _da2_total_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    dataset = xr.Dataset(
        {"rainrate": (("time", "latitude", "longitude"), values["rates"])},
        coords={
            "time": pd.to_datetime(values["times"], format="%Y-%m-%dT%H:%M:%S"),
            "latitude": values["lat"],
            "longitude": values["lon"],
        },
    )
    return {"ds": dataset}


@lift(DA2_TOTAL, cases={"default": Case(values=_da2_total_values, build=_da2_total_build)})
def _prepare_da2_total(loaded):
    return {}, {"builtins._hydro_fetch_case": loaded}


def _pick_da2_total(namespace):
    import builtins

    loaded = vars(builtins)["_hydro_fetch_case"]
    result = namespace["compute_total_rainfall_over_domain"](loaded["ds"])
    return {"total_rainfall": np.asarray(result, dtype="float64")}


test_compute_total_rainfall = equivalence(
    _evidence(DA2, 215, 220, "domain-mean daily rainfall total", "reduction"),
    declaration=_prepare_da2_total,
    new=red.new_side(DA2_TOTAL),
    licences={"total_rainfall": Exact()},
)(_pick_da2_total)


# ---- F12: daily correction diagnostics ----


def _da2_diag_values():
    return {
        "times": ["2015-01-01T00:00:00", "2015-01-01T01:00:00"],
        "lat": np.array([30.25, 30.75], dtype="float64"),
        "lon": np.array([260.25, 260.75], dtype="float64"),
        "mrms": np.array([[[0.0, 2.0], [4.0, 6.0]], [[1.0, 3.0], [5.0, 7.0]]], dtype="float64"),
        "filled": np.array([[[1.0, 2.0], [4.0, 6.0]], [[2.0, 3.0], [5.0, 7.0]]], dtype="float64"),
        "correction": np.array([[[np.nan, 1.0], [1.5, 2.0]], [[np.nan, 3.0], [2.5, 4.0]]], dtype="float64"),
        "ref_fill": np.array([[[1.0, 0.0], [0.0, 0.0]], [[2.0, 0.0], [0.0, 0.0]]], dtype="float64"),
        "reference": np.array([[[1.0, 2.0], [4.0, 6.0]], [[3.0, 3.0], [5.0, 7.0]]], dtype="float64"),
    }


def _da2_diag_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    coords = {
        "time": pd.to_datetime(values["times"], format="%Y-%m-%dT%H:%M:%S"),
        "latitude": values["lat"],
        "longitude": values["lon"],
    }
    return {
        "filled": xr.Dataset({"rainrate": (("time", "latitude", "longitude"), values["filled"])}, coords=coords),
        "mrms": xr.Dataset({"rainrate": (("time", "latitude", "longitude"), values["mrms"])}, coords=coords),
        "reference": xr.Dataset({"rainrate": (("time", "latitude", "longitude"), values["reference"])}, coords=coords),
        "correction": xr.Dataset(
            {"rainrate": (("time", "latitude", "longitude"), values["correction"])}, coords=coords
        ),
        "ref_fill": xr.Dataset({"rainrate": (("time", "latitude", "longitude"), values["ref_fill"])}, coords=coords),
    }


@lift(
    DA2_DIAG,
    supporting=(DA2_ESTIMATE, UTILS_REGRID),
    adapted=True,
    cases={"default": Case(values=_da2_diag_values, build=_da2_diag_build)},
)
def _prepare_da2_diag(loaded):
    import dask
    import rioxarray  # noqa: F401

    dask.config.set(scheduler="synchronous")
    return {"xr": xr, "np": np, "pd": pd}, {"builtins._hydro_fetch_case": loaded}


def _da2_diag_hand_worked(outputs):
    expected = {
        "mrms_nonbiascorrected_daily_totals_mm": np.array([[12.0, 60.0], [108.0, 156.0]]),
        "mrms_biascorrected_daily_totals_mm": np.array([[36.0, 60.0], [108.0, 156.0]]),
        "total_ref_fillvalues_mm": np.array([[36.0, 0.0], [0.0, 0.0]]),
        "frac_of_tot_biascrctd_rain_from_ref_fill": np.array([[1.0, 0.0], [0.0, 0.0]]),
        "hours_of_ref_fillvalues": np.array([[2.0, 0.0], [0.0, 0.0]]),
        "mean_daily_correction_factor": np.array([[np.nan, 2.0], [2.0, 3.0]]),
        "min_daily_correction_factor": np.array([[np.nan, 1.0], [1.5, 2.0]]),
        "max_daily_correction_factor": np.array([[np.nan, 3.0], [2.5, 4.0]]),
    }
    for name, want in expected.items():
        got = np.asarray(outputs[name].values, dtype="float64")
        if got.shape != want.shape or not np.allclose(got, want, equal_nan=True):
            return False
    return True


def _pick_da2_diag(namespace):
    import builtins

    loaded = vars(builtins)["_hydro_fetch_case"]
    dataset, _, _ = namespace["process_bias_corrected_dataset"](
        loaded["filled"],
        loaded["mrms"],
        loaded["reference"],
        loaded["correction"],
        loaded["ref_fill"],
        [],
    )
    outputs: dict[str, Any] = {}
    for name in (
        "mean_daily_correction_factor",
        "min_daily_correction_factor",
        "max_daily_correction_factor",
        "correction_factor_quantile",
        "mrms_nonbiascorrected_daily_totals_mm",
        "mrms_biascorrected_daily_totals_mm",
        "total_ref_fillvalues_mm",
        "frac_of_tot_biascrctd_rain_from_ref_fill",
        "hours_of_ref_fillvalues",
        "ref_daily_totals_mm",
        "mrms_biascorrected_minus_ref_mm",
        "mrms_nonbiascorrected_minus_ref_mm",
    ):
        value = dataset[name]
        coords = {dim: np.asarray(value[dim].values, dtype="float64") for dim in value.dims if dim in value.coords}
        outputs[name] = xr.DataArray(
            np.asarray(value.values, dtype="float64"), dims=tuple(value.dims), coords=coords, name=name
        )
    return outputs


test_process_bias_corrected_dataset = equivalence(
    _evidence(DA2, 450, 558, "daily correction diagnostics", "reduction"),
    declaration=_prepare_da2_diag,
    new=red.new_side(DA2_DIAG),
    licences={
        name: Exact()
        for name in (
            "mean_daily_correction_factor",
            "min_daily_correction_factor",
            "max_daily_correction_factor",
            "correction_factor_quantile",
            "mrms_nonbiascorrected_daily_totals_mm",
            "mrms_biascorrected_daily_totals_mm",
            "total_ref_fillvalues_mm",
            "frac_of_tot_biascrctd_rain_from_ref_fill",
            "hours_of_ref_fillvalues",
            "ref_daily_totals_mm",
            "mrms_biascorrected_minus_ref_mm",
            "mrms_nonbiascorrected_minus_ref_mm",
        )
    },
    hand_worked=_da2_diag_hand_worked,
)(_pick_da2_diag)


# ---- F13: distance to the 1:1 line ----


def _a0_dist_values():
    return {
        "x": np.array([1.0, 2.0, 0.5, 4.0], dtype="float64"),
        "y": np.array([1.0, 3.0, 1.5, 4.0], dtype="float64"),
    }


def _a0_dist_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    frame = pd.DataFrame({"xvar": values["x"], "yvar": values["y"]})
    return {"df": frame}


@lift(A0_DIST, cases={"default": Case(values=_a0_dist_values, build=_a0_dist_build)})
def _prepare_a0_dist(loaded):
    return {"np": np}, {"builtins._hydro_fetch_case": loaded}


def _pick_a0_dist(namespace):
    import builtins

    loaded = vars(builtins)["_hydro_fetch_case"]
    dist, nearest_x, nearest_y = namespace["comp_dist_to_1to1_line"](loaded["df"], "xvar", "yvar")
    return {
        "dist": np.asarray(dist.to_numpy(), dtype="float64"),
        "nearest_x": np.asarray(nearest_x.to_numpy(), dtype="float64"),
        "nearest_y": np.asarray(nearest_y.to_numpy(), dtype="float64"),
    }


test_distance_to_1to1_line = equivalence(
    _evidence(
        A0,
        72,
        90,
        "distance to the 1:1 line",
        "elementwise",
        rejected=(REJECT_BGEN_DIST,),
    ),
    declaration=_prepare_a0_dist,
    new=red.new_side(A0_DIST),
    licences={name: Exact() for name in ("dist", "nearest_x", "nearest_y")},
    verdicts={REJECT_BGEN_DIST: "discard"},
)(_pick_a0_dist)


# ---- F14: fraction of points within a tolerance of the 1:1 line ----


def _a0_frac_values():
    return {
        "dist": np.array([0.1, 0.2, 0.05, 0.4], dtype="float64"),
        "nearest_x": np.array([1.0, 1.0, 1.0, 1.0], dtype="float64"),
        "frac_tol": 0.1,
    }


def _a0_frac_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    return values


@lift(A0_FRAC, cases={"default": Case(values=_a0_frac_values, build=_a0_frac_build)})
def _prepare_a0_frac(loaded):
    return {}, {"builtins._hydro_fetch_case": loaded}


def _pick_a0_frac(namespace):
    import builtins

    loaded = vars(builtins)["_hydro_fetch_case"]
    result = namespace["compute_frac_within_tolerance_of_1to1_line"](
        loaded["dist"], loaded["nearest_x"], loaded["frac_tol"]
    )
    return {"fraction": np.float64(result)}


test_fraction_within_tolerance = equivalence(
    _evidence(
        A0,
        91,
        94,
        "fraction within a tolerance of the 1:1 line",
        "reduction",
        rejected=(REJECT_BGEN_FRAC,),
    ),
    declaration=_prepare_a0_frac,
    new=red.new_side(A0_FRAC),
    licences={"fraction": Exact()},
    verdicts={REJECT_BGEN_FRAC: "discard"},
)(_pick_a0_frac)


# ---- F15: hexbin plot of agreement fractions ----


def _a0_hexbin_values():
    rows = 40
    return {
        "col1": np.resize(np.array([10.0, 20.0, 30.0, 50.0], dtype="float64"), rows),
        "col2": np.resize(np.array([10.0, 20.0, 60.0, 5.0], dtype="float64"), rows),
        "ref": np.resize(np.array([10.0, 20.0, 30.0, 40.0], dtype="float64"), rows),
    }


def _a0_hexbin_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    frame = pd.DataFrame(
        {
            "mrms_biascorrected_daily_totals_mm": values["col1"],
            "mrms_nonbiascorrected_daily_totals_mm": values["col2"],
            "ref_daily_totals_mm": values["ref"],
        }
    )
    return {"df": frame, "fig_fpath": str(folder / "hex.png")}


@lift(
    A0_HEXBIN,
    supporting=(A0_DIST, A0_FRAC),
    cases={"default": Case(values=_a0_hexbin_values, build=_a0_hexbin_build)},
)
def _prepare_a0_hexbin(loaded):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    records: list[dict[str, Any]] = []
    loaded["records"] = records

    class _Plot:
        def __getattr__(self, item):
            return getattr(plt, item)

        def savefig(self, *args, **kwargs):
            figure = plt.gcf()
            records.append(
                {
                    "titles": [axis.get_title() for axis in figure.axes],
                    "xlabels": [axis.get_xlabel() for axis in figure.axes],
                    "ylabels": [axis.get_ylabel() for axis in figure.axes],
                    "suptitle": (
                        figure.get_suptitle()
                        if hasattr(figure, "get_suptitle")
                        else (figure._suptitle.get_text() if figure._suptitle is not None else "")
                    ),
                    "texts": [text.get_text() for text in figure.texts]
                    + [text.get_text() for axis in figure.axes for text in axis.texts],
                }
            )
            plt.savefig(*args, **kwargs)
            plt.close(figure)

        def close(self, *args, **kwargs):
            plt.close(*args, **kwargs)

    return {
        "np": np,
        "Path": Path,
        "plt": _Plot(),
    }, {"builtins._hydro_fetch_case": loaded}


def _pick_a0_hexbin(namespace):
    import builtins
    import re

    import matplotlib.pyplot as plt

    loaded = vars(builtins)["_hydro_fetch_case"]
    namespace["plt_hexbin"](loaded["df"], fig_fpath=loaded["fig_fpath"], fig_title="comparison")
    plt.close("all")
    records = loaded["records"]
    titles = [title for record in records for title in record["titles"]]
    percentages = [float(match.group(1)) for title in titles if (match := re.search(r"line: ([0-9.]+)%", title))]
    frame = loaded["df"]
    return {
        "agreement_percentages": np.array(percentages, dtype="float64"),
        "biascorrected_values": np.asarray(frame["mrms_biascorrected_daily_totals_mm"].to_numpy(), dtype="float64"),
        "nonbiascorrected_values": np.asarray(
            frame["mrms_nonbiascorrected_daily_totals_mm"].to_numpy(), dtype="float64"
        ),
        "reference_values": np.asarray(frame["ref_daily_totals_mm"].to_numpy(), dtype="float64"),
    }


def _a0_hexbin_hand_worked(outputs):
    return (
        np.allclose(outputs["agreement_percentages"], [75.0, 50.0])
        and np.isclose(outputs["biascorrected_values"].sum(), 1100.0)
        and np.isclose(outputs["nonbiascorrected_values"].sum(), 950.0)
        and np.isclose(outputs["reference_values"].sum(), 1000.0)
    )


test_hexbin_agreement_fractions = equivalence(
    _evidence(
        A0,
        95,
        162,
        "agreement fractions in the hexbin plot function",
        "elementwise",
        rejected=(REJECT_BGEN_HEXBIN,),
    ),
    declaration=_prepare_a0_hexbin,
    new=red.new_side(A0_HEXBIN),
    licences={
        name: Exact()
        for name in (
            "agreement_percentages",
            "biascorrected_values",
            "nonbiascorrected_values",
            "reference_values",
        )
    },
    verdicts={REJECT_BGEN_HEXBIN: "discard"},
    hand_worked=_a0_hexbin_hand_worked,
)(_pick_a0_hexbin)


# ---- F16: load the qaqc daily stores and add year coordinates ----


def _a0_load_values():
    return {
        "dates_a": ["2014-12-31T00:00:00", "2015-01-01T00:00:00"],
        "dates_b": ["2015-01-02T00:00:00", "2016-01-01T00:00:00"],
        "lat": np.array([30.0, 31.0], dtype="float64"),
        "lon": np.array([260.0, 261.0], dtype="float64"),
        "a": np.arange(8.0, dtype="float64").reshape(2, 2, 2),
        "b": np.arange(8.0, dtype="float64").reshape(2, 2, 2) + 10.0,
    }


def _a0_load_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    paths = []
    for index, (dates, data) in enumerate(((values["dates_a"], values["a"]), (values["dates_b"], values["b"]))):
        dataset = xr.Dataset(
            {
                "mrms_biascorrected_daily_totals_mm": (("date", "latitude", "longitude"), data),
                "mrms_nonbiascorrected_daily_totals_mm": (("date", "latitude", "longitude"), data + 1.0),
                "ref_daily_totals_mm": (("date", "latitude", "longitude"), data + 2.0),
            },
            coords={
                "date": pd.to_datetime(dates, format="%Y-%m-%dT%H:%M:%S"),
                "latitude": values["lat"],
                "longitude": values["lon"],
            },
        )
        path = str(folder / f"qaqc_{index}.zarr")
        dataset.to_zarr(path, mode="w")
        paths.append(path)
    return {"lst_fs_qaqc": paths}


@lift(A0_LOAD, cases={"default": Case(values=_a0_load_values, build=_a0_load_build)})
def _prepare_a0_load(loaded):
    return {"xr": xr, "lst_fs_qaqc": loaded["lst_fs_qaqc"]}, {}


def _pick_a0_load(namespace):
    dataset = namespace["ds_subset"]
    return {
        "dates": np.array([pd.Timestamp(value).strftime("%Y-%m-%d") for value in dataset["date"].values], dtype=str),
        "year": np.array([str(value) for value in dataset["year"].values], dtype=str),
        "year_month": np.array([str(value) for value in dataset["year_month"].values], dtype=str),
        "mrms_biascorrected_daily_totals_mm": np.asarray(
            dataset["mrms_biascorrected_daily_totals_mm"].values, dtype="float64"
        ),
        "mrms_nonbiascorrected_daily_totals_mm": np.asarray(
            dataset["mrms_nonbiascorrected_daily_totals_mm"].values, dtype="float64"
        ),
        "ref_daily_totals_mm": np.asarray(dataset["ref_daily_totals_mm"].values, dtype="float64"),
    }


test_qaqc_store_load = equivalence(
    _evidence(A0, 163, 168, "load qaqc daily stores and add year coordinates", "elementwise"),
    declaration=_prepare_a0_load,
    new=red.new_side(A0_LOAD),
    licences={
        name: Exact()
        for name in (
            "dates",
            "year",
            "year_month",
            "mrms_biascorrected_daily_totals_mm",
            "mrms_nonbiascorrected_daily_totals_mm",
            "ref_daily_totals_mm",
        )
    },
)(_pick_a0_load)


# ---- F17: yearly totals and plots ----


def _a0_yearly_values():
    dates = [
        "2015-01-01T00:00:00",
        "2015-01-02T00:00:00",
        "2016-01-01T00:00:00",
        "2016-01-02T00:00:00",
    ]
    cells = np.arange(24, dtype=np.int64)
    reference = np.resize(np.array([10.0, 20.0, 30.0, 40.0], dtype="float64"), len(cells))
    first_bias = np.resize(np.array([10.0, 20.0, 30.0, 5.0], dtype="float64"), len(cells))
    second_bias = np.resize(np.array([10.0, 20.0, 5.0, 5.0], dtype="float64"), len(cells))
    first_nonbias = np.resize(np.array([10.0, 20.0, 5.0, 5.0], dtype="float64"), len(cells))
    second_nonbias = np.resize(np.array([10.0, 5.0, 5.0, 5.0], dtype="float64"), len(cells))
    return {
        "dates": dates,
        "cells": cells,
        "biascorrected": np.stack((first_bias, first_bias, second_bias, second_bias)),
        "nonbiascorrected": np.stack((first_nonbias, first_nonbias, second_nonbias, second_nonbias)),
        "reference": np.stack((reference, reference, reference, reference)),
        "years": np.array([2015, 2016], dtype="int64"),
    }


def _a0_yearly_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    dates = pd.to_datetime(values["dates"], format="%Y-%m-%dT%H:%M:%S")
    dataset = xr.Dataset(
        {
            "mrms_biascorrected_daily_totals_mm": (("date", "cell"), values["biascorrected"]),
            "mrms_nonbiascorrected_daily_totals_mm": (("date", "cell"), values["nonbiascorrected"]),
            "ref_daily_totals_mm": (("date", "cell"), values["reference"]),
        },
        coords={"date": dates, "cell": values["cells"]},
    )
    dataset.coords["year"] = dataset["date"].dt.strftime("%Y")
    dataset.coords["year_month"] = dataset["date"].dt.strftime("%Y-%m")
    return {
        "ds_subset": dataset,
        "f_plot_ptrn": str(folder) + "/",
        "years": values["years"],
    }


@lift(
    A0_YEARLY,
    supporting=(A0_DIST, A0_FRAC, A0_HEXBIN),
    cases={"default": Case(values=_a0_yearly_values, build=_a0_yearly_build)},
)
def _prepare_a0_yearly(loaded):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    records: list[dict[str, Any]] = []
    loaded["records"] = records

    class _Plot:
        def __getattr__(self, item):
            return getattr(plt, item)

        def savefig(self, *args, **kwargs):
            figure = plt.gcf()
            records.append(
                {
                    "titles": [axis.get_title() for axis in figure.axes],
                    "xlabels": [axis.get_xlabel() for axis in figure.axes],
                    "ylabels": [axis.get_ylabel() for axis in figure.axes],
                    "suptitle": (
                        figure.get_suptitle()
                        if hasattr(figure, "get_suptitle")
                        else (figure._suptitle.get_text() if figure._suptitle is not None else "")
                    ),
                    "texts": [text.get_text() for text in figure.texts]
                    + [text.get_text() for axis in figure.axes for text in axis.texts],
                }
            )
            plt.savefig(*args, **kwargs)
            plt.close(figure)

        def close(self, *args, **kwargs):
            plt.close(*args, **kwargs)

    return {
        "np": np,
        "Path": Path,
        "plt": _Plot(),
        "ds_subset": loaded["ds_subset"],
        "years": loaded["years"],
        "f_plot_ptrn": loaded["f_plot_ptrn"],
    }, {"builtins._hydro_fetch_case": loaded}


def _pick_a0_yearly(namespace):
    import builtins
    import re

    import matplotlib.pyplot as plt

    plt.close("all")
    records = vars(builtins)["_hydro_fetch_case"]["records"]
    titles = [title for record in records for title in record["titles"]]
    percentages = [float(match.group(1)) for title in titles if (match := re.search(r"line: ([0-9.]+)%", title))]
    totals = namespace["ds_subset_yearly_totals"]

    def array_for(name):
        value = totals[name]
        if "year" in value.dims and "cell" in value.dims:
            value = value.transpose("year", "cell")
        return np.asarray(value.values, dtype="float64")

    return {
        "agreement_percentages": np.array(percentages, dtype="float64"),
        "yearly_years": np.array([str(value) for value in totals["year"].values], dtype=str),
        "yearly_cells": np.asarray(totals["cell"].values, dtype="int64"),
        "yearly_biascorrected": array_for("mrms_biascorrected_daily_totals_mm"),
        "yearly_nonbiascorrected": array_for("mrms_nonbiascorrected_daily_totals_mm"),
        "yearly_reference": array_for("ref_daily_totals_mm"),
    }


def _a0_yearly_hand_worked(outputs):
    expected_reference = 2.0 * np.resize(np.array([10.0, 20.0, 30.0, 40.0]), 24)
    first_bias = 2.0 * np.resize(np.array([10.0, 20.0, 30.0, 5.0]), 24)
    second_bias = 2.0 * np.resize(np.array([10.0, 20.0, 5.0, 5.0]), 24)
    first_nonbias = 2.0 * np.resize(np.array([10.0, 20.0, 5.0, 5.0]), 24)
    second_nonbias = 2.0 * np.resize(np.array([10.0, 5.0, 5.0, 5.0]), 24)
    return (
        np.allclose(outputs["agreement_percentages"], [62.5, 37.5, 75.0, 50.0, 50.0, 25.0])
        and outputs["yearly_years"].tolist() == ["2015", "2016"]
        and np.allclose(outputs["yearly_reference"][0], expected_reference)
        and np.allclose(outputs["yearly_reference"][1], expected_reference)
        and np.allclose(outputs["yearly_biascorrected"][0], first_bias)
        and np.allclose(outputs["yearly_biascorrected"][1], second_bias)
        and np.allclose(outputs["yearly_nonbiascorrected"][0], first_nonbias)
        and np.allclose(outputs["yearly_nonbiascorrected"][1], second_nonbias)
    )


test_yearly_hexbins = equivalence(
    _evidence(A0, 173, 193, "yearly totals and hexbin plots", "reduction"),
    declaration=_prepare_a0_yearly,
    new=red.new_side(A0_YEARLY),
    licences={
        name: Exact()
        for name in (
            "agreement_percentages",
            "yearly_years",
            "yearly_cells",
            "yearly_biascorrected",
            "yearly_nonbiascorrected",
            "yearly_reference",
        )
    },
    hand_worked=_a0_yearly_hand_worked,
)(_pick_a0_yearly)


# ---- F18: year-month totals and plots ----


def _a0_monthly_values():
    dates = [
        "2015-01-01T00:00:00",
        "2015-01-02T00:00:00",
        "2015-02-01T00:00:00",
        "2015-02-02T00:00:00",
    ]
    cells = np.arange(24, dtype=np.int64)
    reference = np.resize(np.array([10.0, 20.0, 30.0, 40.0], dtype="float64"), len(cells))
    first_bias = np.resize(np.array([10.0, 20.0, 30.0, 5.0], dtype="float64"), len(cells))
    second_bias = np.resize(np.array([10.0, 20.0, 5.0, 5.0], dtype="float64"), len(cells))
    first_nonbias = np.resize(np.array([10.0, 20.0, 5.0, 5.0], dtype="float64"), len(cells))
    second_nonbias = np.resize(np.array([10.0, 5.0, 5.0, 5.0], dtype="float64"), len(cells))
    return {
        "dates": dates,
        "cells": cells,
        "biascorrected": np.stack((first_bias, first_bias, second_bias, second_bias)),
        "nonbiascorrected": np.stack((first_nonbias, first_nonbias, second_nonbias, second_nonbias)),
        "reference": np.stack((reference, reference, reference, reference)),
    }


def _a0_monthly_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    dates = pd.to_datetime(values["dates"], format="%Y-%m-%dT%H:%M:%S")
    dataset = xr.Dataset(
        {
            "mrms_biascorrected_daily_totals_mm": (("date", "cell"), values["biascorrected"]),
            "mrms_nonbiascorrected_daily_totals_mm": (("date", "cell"), values["nonbiascorrected"]),
            "ref_daily_totals_mm": (("date", "cell"), values["reference"]),
        },
        coords={"date": dates, "cell": values["cells"]},
    )
    dataset.coords["year"] = dataset["date"].dt.strftime("%Y")
    dataset.coords["year_month"] = dataset["date"].dt.strftime("%Y-%m")
    return {"ds_subset": dataset, "f_plot_ptrn": str(folder) + "/"}


@lift(
    A0_MONTHLY,
    supporting=(A0_DIST, A0_FRAC, A0_HEXBIN),
    cases={"default": Case(values=_a0_monthly_values, build=_a0_monthly_build)},
)
def _prepare_a0_monthly(loaded):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    records: list[dict[str, Any]] = []
    loaded["records"] = records

    class _Plot:
        def __getattr__(self, item):
            return getattr(plt, item)

        def savefig(self, *args, **kwargs):
            figure = plt.gcf()
            records.append(
                {
                    "titles": [axis.get_title() for axis in figure.axes],
                    "xlabels": [axis.get_xlabel() for axis in figure.axes],
                    "ylabels": [axis.get_ylabel() for axis in figure.axes],
                    "suptitle": (
                        figure.get_suptitle()
                        if hasattr(figure, "get_suptitle")
                        else (figure._suptitle.get_text() if figure._suptitle is not None else "")
                    ),
                    "texts": [text.get_text() for text in figure.texts]
                    + [text.get_text() for axis in figure.axes for text in axis.texts],
                }
            )
            plt.savefig(*args, **kwargs)
            plt.close(figure)

        def close(self, *args, **kwargs):
            plt.close(*args, **kwargs)

    return {
        "np": np,
        "Path": Path,
        "plt": _Plot(),
        "ds_subset": loaded["ds_subset"],
        "f_plot_ptrn": loaded["f_plot_ptrn"],
    }, {"builtins._hydro_fetch_case": loaded}


def _pick_a0_monthly(namespace):
    import builtins
    import re

    import matplotlib.pyplot as plt

    plt.close("all")
    records = vars(builtins)["_hydro_fetch_case"]["records"]
    titles = [title for record in records for title in record["titles"]]
    percentages = [float(match.group(1)) for title in titles if (match := re.search(r"line: ([0-9.]+)%", title))]
    totals = namespace["ds_subset_yearmonthly_totals"]

    def array_for(name):
        value = totals[name]
        if "year_month" in value.dims and "cell" in value.dims:
            value = value.transpose("year_month", "cell")
        return np.asarray(value.values, dtype="float64")

    return {
        "agreement_percentages": np.array(percentages, dtype="float64"),
        "monthly_months": np.array([str(value) for value in totals["year_month"].values], dtype=str),
        "monthly_cells": np.asarray(totals["cell"].values, dtype="int64"),
        "monthly_biascorrected": array_for("mrms_biascorrected_daily_totals_mm"),
        "monthly_nonbiascorrected": array_for("mrms_nonbiascorrected_daily_totals_mm"),
        "monthly_reference": array_for("ref_daily_totals_mm"),
    }


def _a0_monthly_hand_worked(outputs):
    expected_reference = 2.0 * np.resize(np.array([10.0, 20.0, 30.0, 40.0]), 24)
    first_bias = 2.0 * np.resize(np.array([10.0, 20.0, 30.0, 5.0]), 24)
    second_bias = 2.0 * np.resize(np.array([10.0, 20.0, 5.0, 5.0]), 24)
    first_nonbias = 2.0 * np.resize(np.array([10.0, 20.0, 5.0, 5.0]), 24)
    second_nonbias = 2.0 * np.resize(np.array([10.0, 5.0, 5.0, 5.0]), 24)
    return (
        np.allclose(outputs["agreement_percentages"], [75.0, 50.0, 50.0, 25.0])
        and outputs["monthly_months"].tolist() == ["2015-01", "2015-02"]
        and np.allclose(outputs["monthly_reference"][0], expected_reference)
        and np.allclose(outputs["monthly_reference"][1], expected_reference)
        and np.allclose(outputs["monthly_biascorrected"][0], first_bias)
        and np.allclose(outputs["monthly_biascorrected"][1], second_bias)
        and np.allclose(outputs["monthly_nonbiascorrected"][0], first_nonbias)
        and np.allclose(outputs["monthly_nonbiascorrected"][1], second_nonbias)
    )


test_yearmonth_hexbins = equivalence(
    _evidence(A0, 194, 212, "year-month totals and hexbin plots", "reduction"),
    declaration=_prepare_a0_monthly,
    new=red.new_side(A0_MONTHLY),
    licences={
        name: Exact()
        for name in (
            "agreement_percentages",
            "monthly_months",
            "monthly_cells",
            "monthly_biascorrected",
            "monthly_nonbiascorrected",
            "monthly_reference",
        )
    },
    hand_worked=_a0_monthly_hand_worked,
)(_pick_a0_monthly)


# ---- F19: merge the 15-minute series with gage events ----


def _a2_merge_values():
    return {
        "times": ["2015-01-01T00:00:00", "2015-01-01T01:00:00"],
        "gage_ids": ["A", "A"],
        "precip": np.array([0.5, 0.7], dtype="float64"),
        "event_times": ["2015-01-01T00:00:00", "2015-01-01T02:00:00"],
        "event_gages": ["A", "A"],
        "event_ids": np.array([1, 2], dtype=np.int64),
        "gage_rainfall": np.array([0.4, 0.9], dtype="float64"),
    }


def _a2_merge_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    frame = pd.DataFrame(
        {
            "time": pd.to_datetime(values["times"], format="%Y-%m-%dT%H:%M:%S"),
            "overlapping_gage_id": values["gage_ids"],
            "precip_in": values["precip"],
        }
    )
    events = pd.DataFrame(
        {
            "Time": pd.to_datetime(values["event_times"], format="%Y-%m-%dT%H:%M:%S"),
            "gage_id": values["event_gages"],
            "event_id": values["event_ids"],
            "gage_rainfall": values["gage_rainfall"],
        }
    )
    return {"df_15min": frame, "df_events_long": events}


@lift(A2_MERGE, cases={"default": Case(values=_a2_merge_values, build=_a2_merge_build)})
def _prepare_a2_merge(loaded):
    return {"pd": pd, "df_events_long": loaded["df_events_long"]}, {"builtins._hydro_fetch_case": loaded}


def _pick_a2_merge(namespace):
    import builtins

    loaded = vars(builtins)["_hydro_fetch_case"]
    merged = namespace["merge_df"](loaded["df_15min"])
    return {
        "time_left": np.array([str(pd.Timestamp(value)) for value in merged.iloc[:, 0].tolist()], dtype=str),
        "time_right": np.array([str(pd.Timestamp(value)) for value in merged.iloc[:, 1].tolist()], dtype=str),
        "gage_id": np.array([str(value) for value in merged.iloc[:, 2].tolist()], dtype=str),
        "event_id": np.asarray(merged.iloc[:, 3].to_numpy(), dtype="int64"),
        "precip_in": np.asarray(merged.iloc[:, 4].to_numpy(), dtype="float64"),
        "gage_precip_in": np.asarray(merged.iloc[:, 5].to_numpy(), dtype="float64"),
    }


test_merge_df = equivalence(
    _evidence(A2, 83, 100, "merge 15-minute series with gage events", "elementwise"),
    declaration=_prepare_a2_merge,
    new=red.new_side(A2_MERGE),
    licences={
        name: Exact()
        for name in (
            "time_left",
            "time_right",
            "gage_id",
            "event_id",
            "precip_in",
            "gage_precip_in",
        )
    },
)(_pick_a2_merge)


# ---- F20: mask that drops 2012 to 2014 ----


def _bgenv_mask_values():
    return {
        "times": [
            "2011-01-01T00:00:00",
            "2012-01-01T00:00:00",
            "2013-06-01T00:00:00",
            "2014-01-01T00:00:00",
            "2015-01-01T00:00:00",
        ]
    }


def _bgenv_mask_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    return {"tseries": list(values["times"])}


@lift(BGENV_MASK, cases={"default": Case(values=_bgenv_mask_values, build=_bgenv_mask_build)})
def _prepare_bgenv_mask(loaded):
    return {"pd": pd}, {"builtins._hydro_fetch_case": loaded}


def _pick_bgenv_mask(namespace):
    import builtins

    loaded = vars(builtins)["_hydro_fetch_case"]
    mask = namespace["create_time_mask_to_exclude_target_years"](loaded["tseries"])
    return {"mask": np.asarray(mask, dtype=bool)}


test_time_mask = equivalence(
    _evidence(
        BGENV,
        37,
        41,
        "mask that drops 2012 to 2014",
        "elementwise",
        rejected=(REJECT_DCMP_MASK,),
    ),
    declaration=_prepare_bgenv_mask,
    new=red.new_side(BGENV_MASK),
    licences={"mask": Exact()},
    verdicts={REJECT_DCMP_MASK: "discard"},
)(_pick_bgenv_mask)


# ---- F21: apply the exclusion mask to gage and radar series ----


def _bgenv_filter_values():
    return {
        "times": [
            "2011-12-31T00:00:00",
            "2012-01-01T00:00:00",
            "2013-06-01T00:00:00",
            "2014-01-01T00:00:00",
            "2015-01-01T00:00:00",
        ],
        "values": np.array([1.0, 2.0, 3.0, 4.0, 5.0], dtype="float64"),
        "flag": True,
    }


def _bgenv_filter_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    times = pd.to_datetime(values["times"], format="%Y-%m-%dT%H:%M:%S")
    frame = pd.DataFrame({"time": times, "value": values["values"]})
    dataset = xr.Dataset({"rain": (("time",), values["values"])}, coords={"time": times})
    return {
        "df_gage_and_mrms": frame,
        "mrms_1d": dataset["rain"].copy(),
        "mrms": dataset["rain"].copy(),
        "flag": values["flag"],
    }


@lift(
    BGENV_FILTER,
    supporting=(BGENV_MASK,),
    cases={"default": Case(values=_bgenv_filter_values, build=_bgenv_filter_build)},
)
def _prepare_bgenv_filter(loaded):
    return {
        "pd": pd,
        "np": np,
        "df_gage_and_mrms": loaded["df_gage_and_mrms"],
        "mrms_1d": loaded["mrms_1d"],
        "mrms": loaded["mrms"],
        "exclude_2012_2013_and_2014": loaded["flag"],
    }, {}


def _pick_bgenv_filter(namespace):
    def stamps(values):
        return np.array([str(pd.Timestamp(value)) for value in values], dtype=str)

    return {
        "df_times": stamps(namespace["df_gage_and_mrms"]["time"].tolist()),
        "mrms_1d_times": stamps(namespace["mrms_1d"]["time"].values),
        "mrms_times": stamps(namespace["mrms"]["time"].values),
    }


test_exclude_target_years = equivalence(
    _evidence(BGENV, 42, 55, "apply the 2012-2014 exclusion mask", "elementwise"),
    declaration=_prepare_bgenv_filter,
    new=red.new_side(BGENV_FILTER),
    licences={name: Exact() for name in ("df_times", "mrms_1d_times", "mrms_times")},
)(_pick_bgenv_filter)


# ---- F22: histogram of MRMS minus gage depth ----


def _bgenv_hist_values():
    return {
        "mrms": np.array([1.0, 2.0, 3.0, 4.0, 2.5, 3.5], dtype="float64"),
        "gage": np.array([0.5, 1.5, 2.0, 3.0, 2.0, 3.0], dtype="float64"),
        "title": "MRMS minus Gage",
        "fname": "hist.png",
        "bins": 4,
    }


def _bgenv_hist_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    frame = pd.DataFrame({"mrms_precip_in": values["mrms"], "gage_precip_in": values["gage"]})
    plots = folder / "plots"
    plots.mkdir()
    return {
        "df": frame,
        "title": values["title"],
        "fname": values["fname"],
        "bins": values["bins"],
        "fldr_out_plots": str(plots) + "/",
    }


@lift(BGENV_HIST, cases={"default": Case(values=_bgenv_hist_values, build=_bgenv_hist_build)})
def _prepare_bgenv_hist(loaded):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import scipy.stats

    records: list[dict[str, Any]] = []
    loaded["records"] = records

    class _Plot:
        def __getattr__(self, item):
            return getattr(plt, item)

        def savefig(self, *args, **kwargs):
            figure = plt.gcf()
            axis = figure.axes[0]
            containers = [[float(patch.get_height()) for patch in container.patches] for container in axis.containers]
            edges = []
            if axis.containers:
                patches = axis.containers[0].patches
                edges = [float(patch.get_x()) for patch in patches]
                edges.append(float(patches[-1].get_x() + patches[-1].get_width()))
            records.append(
                {
                    "titles": [item.get_title() for item in figure.axes],
                    "xlabels": [item.get_xlabel() for item in figure.axes],
                    "ylabels": [item.get_ylabel() for item in figure.axes],
                    "suptitle": (
                        figure.get_suptitle()
                        if hasattr(figure, "get_suptitle")
                        else (figure._suptitle.get_text() if figure._suptitle is not None else "")
                    ),
                    "texts": [text.get_text() for text in figure.texts]
                    + [text.get_text() for item in figure.axes for text in item.texts],
                    "counts": containers[0] if containers else [],
                    "bin_edges": edges,
                }
            )
            plt.savefig(*args, **kwargs)
            plt.close(figure)

        def close(self, *args, **kwargs):
            plt.close(*args, **kwargs)

    return {
        "np": np,
        "st": scipy.stats,
        "plt": _Plot(),
        "fldr_out_plots": loaded["fldr_out_plots"],
    }, {"builtins._hydro_fetch_case": loaded}


def _bgenv_hist_pick(namespace):
    import builtins
    import re

    import matplotlib.pyplot as plt

    loaded = vars(builtins)["_hydro_fetch_case"]
    namespace["plot_histogram_of_mrms_vs_gage_data"](
        loaded["df"], loaded["title"], loaded["fname"], bins=loaded["bins"]
    )
    plt.close("all")
    record = loaded["records"][0]
    frame = loaded["df"]
    differences = np.asarray((frame["mrms_precip_in"] - frame["gage_precip_in"]).to_numpy(), dtype="float64")
    caption = " ".join(str(text) for text in record["texts"])
    match = re.search(r"\\mu=(-?[0-9.]+)\\pm (-?[0-9.]+)", caption)
    if match is None:
        raise ValueError(f"no mean and interval in caption: {caption!r}")
    return {
        "differences": differences,
        "mean_difference": np.float64(match.group(1)),
        "interval_half_width": np.float64(match.group(2)),
    }


def _bgenv_hist_hand_worked(outputs):
    return (
        np.allclose(outputs["differences"], [0.5, 0.5, 1.0, 1.0, 0.5, 0.5])
        and np.isclose(outputs["mean_difference"], 0.66667)
        and np.isclose(outputs["interval_half_width"], 0.2066)
    )


test_mrms_vs_gage_histogram = equivalence(
    _evidence(BGENV, 133, 147, "histogram of MRMS minus gage depth", "elementwise"),
    declaration=_prepare_bgenv_hist,
    new=red.new_side(BGENV_HIST),
    licences={name: Exact() for name in ("differences", "mean_difference", "interval_half_width")},
    hand_worked=_bgenv_hist_hand_worked,
)(_bgenv_hist_pick)


# ---- F23: event timeseries histograms and per-event plots ----


def _bgenv_all_values():
    rows = []
    times = [f"2015-01-01T0{hour}:00:00" for hour in range(6)]
    later = [f"2015-01-02T0{hour}:00:00" for hour in range(6)]
    mrms = {
        (1, "A"): [1.0, 2.0, 3.0, 4.0, 11.0, 0.0],
        (1, "B"): [0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        (2, "A"): [2.0, 3.0, 4.0, 5.0, 1.0, 1.0],
        (2, "B"): [0.5, 1.0, 1.5, 2.0, 2.5, 11.0],
    }
    gage = {
        (1, "A"): [0.5, 1.5, 2.5, 3.5, 1.0, 2.0],
        (1, "B"): [0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        (2, "A"): [1.0, 2.0, 3.0, 4.0, 0.5, 0.5],
        (2, "B"): [0.0, 0.0, 1.0, 1.0, 1.0, 0.0],
    }
    for (event, gage_id), event_times in (((1, "A"), times), ((1, "B"), times), ((2, "A"), later), ((2, "B"), later)):
        for index, stamp in enumerate(event_times):
            rows.append((event, gage_id, stamp, mrms[(event, gage_id)][index], gage[(event, gage_id)][index]))
    return {
        "events": [row[0] for row in rows],
        "gages": [row[1] for row in rows],
        "times": [row[2] for row in rows],
        "mrms": np.array([row[3] for row in rows], dtype="float64"),
        "gage": np.array([row[4] for row in rows], dtype="float64"),
    }


def _bgenv_all_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    frame = pd.DataFrame(
        {
            "event_id": values["events"],
            "gage_id": values["gages"],
            "time": pd.to_datetime(values["times"], format="%Y-%m-%dT%H:%M:%S"),
            "mrms_precip_in": values["mrms"],
            "gage_precip_in": values["gage"],
        }
    )
    plots = folder / "plots"
    plots.mkdir()
    return {"df_gage_and_mrms": frame, "fldr_out_plots": str(plots) + "/"}


@lift(
    BGENV_ALL,
    supporting=(BGENV_HIST,),
    adapted=True,
    cases={"default": Case(values=_bgenv_all_values, build=_bgenv_all_build)},
)
def _prepare_bgenv_all(loaded):
    import itertools
    import os
    import shutil

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import scipy.stats

    records: list[dict[str, Any]] = []
    loaded["records"] = records

    class _Plot:
        def __getattr__(self, item):
            return getattr(plt, item)

        def savefig(self, *args, **kwargs):
            figure = plt.gcf()
            records.append(
                {
                    "titles": [axis.get_title() for axis in figure.axes],
                    "xlabels": [axis.get_xlabel() for axis in figure.axes],
                    "ylabels": [axis.get_ylabel() for axis in figure.axes],
                    "suptitle": (
                        figure.get_suptitle()
                        if hasattr(figure, "get_suptitle")
                        else (figure._suptitle.get_text() if figure._suptitle is not None else "")
                    ),
                    "texts": [text.get_text() for text in figure.texts]
                    + [text.get_text() for axis in figure.axes for text in axis.texts],
                }
            )
            plt.savefig(*args, **kwargs)
            plt.close(figure)

        def close(self, *args, **kwargs):
            plt.close(*args, **kwargs)

    return {
        "np": np,
        "st": scipy.stats,
        "plt": _Plot(),
        "fldr_out_plots": loaded["fldr_out_plots"],
        "df_gage_and_mrms": loaded["df_gage_and_mrms"],
        "itertools": itertools,
        "os": os,
        "shutil": shutil,
    }, {"builtins._hydro_fetch_case": loaded}


def _bgenv_all_hand_worked(outputs):
    return (
        outputs["event_ids"].tolist() == [2, 1]
        and outputs["gage_ids"].tolist() == ["A", "B"]
        and np.isclose(outputs["all_timestep_mean_difference"], 0.43182)
        and np.isclose(outputs["all_timestep_interval_half_width"], 0.29048)
        and np.isclose(outputs["nonzero_timestep_mean_difference"], 0.59375)
        and np.isclose(outputs["nonzero_timestep_interval_half_width"], 0.37122)
        and np.isclose(outputs["event_total_mean_difference"], 2.125)
        and np.isclose(outputs["event_total_interval_half_width"], 3.0039)
    )


def _pick_bgenv_all(namespace):
    import builtins
    import re

    import matplotlib.pyplot as plt

    plt.close("all")
    loaded = vars(builtins)["_hydro_fetch_case"]
    records = loaded["records"]
    texts = [text for record in records for text in record["texts"]]
    pairs = []
    for text in texts:
        match = re.search(r"\\mu=(-?[0-9.]+)\\pm (-?[0-9.]+)", str(text))
        if match is not None:
            pairs.append((float(match.group(1)), float(match.group(2))))
    if len(pairs) != 3:
        raise ValueError(f"expected three subset captions, found {len(pairs)}: {texts!r}")
    totals = namespace["event_totals_no_na"]
    return {
        "event_ids": np.asarray(namespace["event_ids"], dtype="int64"),
        "gage_ids": np.array([str(value) for value in namespace["gage_ids"]], dtype=str),
        "top_mrms": np.asarray(namespace["top_mrms"].to_numpy(), dtype="float64"),
        "event_totals": np.asarray(totals.to_numpy(), dtype="float64").reshape(-1),
        "event_total_keys": np.array([f"{event}|{gage}" for event, gage in totals.index.tolist()], dtype=str),
        "all_timestep_mean_difference": np.float64(pairs[0][0]),
        "all_timestep_interval_half_width": np.float64(pairs[0][1]),
        "nonzero_timestep_mean_difference": np.float64(pairs[1][0]),
        "nonzero_timestep_interval_half_width": np.float64(pairs[1][1]),
        "event_total_mean_difference": np.float64(pairs[2][0]),
        "event_total_interval_half_width": np.float64(pairs[2][1]),
    }


test_event_plots = equivalence(
    _evidence(BGENV, 148, 230, "event timeseries histograms and per-event plots", "elementwise"),
    declaration=_prepare_bgenv_all,
    new=red.new_side(BGENV_ALL),
    licences={
        name: Exact()
        for name in (
            "event_ids",
            "gage_ids",
            "top_mrms",
            "event_totals",
            "event_total_keys",
            "all_timestep_mean_difference",
            "all_timestep_interval_half_width",
            "nonzero_timestep_mean_difference",
            "nonzero_timestep_interval_half_width",
            "event_total_mean_difference",
            "event_total_interval_half_width",
        )
    },
    hand_worked=_bgenv_all_hand_worked,
)(_pick_bgenv_all)


# ---- F24: join the MRMS, Stage IV and gage event tables ----


def _dcmp_load_values():
    events = []
    gages = []
    event_ids = []
    gage_precip = []
    mrms_values = []
    stageiv_values = []
    times = [f"2015-01-01T0{hour}:00:00" for hour in range(5)] + [f"2015-01-02T0{hour}:00:00" for hour in range(5)]
    mrms = {
        (1, "A"): [1.0, 2.0, 3.0, 4.0, 1.0],
        (1, "B"): [2.0, 2.5, 3.0, 3.5, 4.0],
        (2, "A"): [3.0, 3.5, 4.0, 4.5, 5.0],
        (2, "B"): [1.5, 2.0, 2.5, 3.0, 11.0],
    }
    stageiv = {
        (1, "A"): [1.2, 2.2, 3.2, 4.2, 1.2],
        (1, "B"): [2.2, 2.7, 3.2, 3.7, 4.2],
        (2, "A"): [3.2, 3.7, 4.2, 4.7, 5.2],
        (2, "B"): [1.7, 2.2, 2.7, 3.2, 11.5],
    }
    gage = {
        (1, "A"): [0.8, 1.8, 2.8, 3.8, 0.8],
        (1, "B"): [1.8, 2.3, 2.8, 3.3, 3.8],
        (2, "A"): [2.8, 3.3, 3.8, 4.3, 4.8],
        (2, "B"): [1.3, 1.8, 2.3, 2.8, 10.5],
    }
    row_times = []
    for (event, gage_id), stamps in (
        ((1, "A"), times[:5]),
        ((1, "B"), times[:5]),
        ((2, "A"), times[5:]),
        ((2, "B"), times[5:]),
    ):
        for index, stamp in enumerate(stamps):
            events.append(event)
            gages.append(gage_id)
            event_ids.append(event)
            row_times.append(stamp)
            gage_precip.append(gage[(event, gage_id)][index])
            mrms_values.append(mrms[(event, gage_id)][index])
            stageiv_values.append(stageiv[(event, gage_id)][index])
    return {
        "events": events,
        "gages": gages,
        "times": row_times,
        "gage_precip": np.array(gage_precip, dtype="float64"),
        "mrms": np.array(mrms_values, dtype="float64"),
        "stageiv": np.array(stageiv_values, dtype="float64"),
    }


def _dcmp_load_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    stamps = pd.to_datetime(values["times"], format="%Y-%m-%dT%H:%M:%S")
    mrms = pd.DataFrame(
        {
            "time": stamps,
            "gage_id": values["gages"],
            "event_id": values["events"],
            "gage_precip_in": values["gage_precip"],
            "precip_in": values["mrms"],
        }
    )
    stageiv = pd.DataFrame(
        {
            "time": stamps,
            "gage_id": values["gages"],
            "event_id": values["events"],
            "gage_precip_in": values["gage_precip"],
            "precip_in": values["stageiv"],
        }
    )
    mrms_path = str(folder / "mrms.csv")
    stageiv_path = str(folder / "stageiv.csv")
    mrms.to_csv(mrms_path, index=True)
    stageiv.to_csv(stageiv_path, index=True)
    return {
        "f_csv_mrms_and_gage_events": mrms_path,
        "f_csv_stageiv_and_gage_events": stageiv_path,
        "n_largest": 15,
    }


@lift(
    DCMP_LOAD,
    adapted=True,
    cases={"default": Case(values=_dcmp_load_values, build=_dcmp_load_build)},
)
def _prepare_dcmp_load(loaded):
    return {
        "pd": pd,
        "np": np,
        "n_largest": loaded["n_largest"],
        "f_csv_mrms_and_gage_events": loaded["f_csv_mrms_and_gage_events"],
        "f_csv_stageiv_and_gage_events": loaded["f_csv_stageiv_and_gage_events"],
    }, {}


def _dcmp_load_hand_worked(outputs):
    return (
        outputs["event_ids"].tolist() == [2, 1]
        and outputs["gage_ids"].tolist() == ["A", "B"]
        and len(outputs["event_total_keys"]) == 4
        and np.allclose(outputs["mrms_gage_event_totals"], [11.0, 10.0, 15.0, 14.0, 20.0, 19.0, 9.0, 8.2])
    )


def _pick_dcmp_load(namespace):
    totals = namespace["event_totals_no_na"]
    top = namespace["top_mrms"]
    return {
        "event_ids": np.asarray(namespace["event_ids"], dtype="int64"),
        "gage_ids": np.array([str(value) for value in namespace["gage_ids"]], dtype=str),
        "top_mrms": np.asarray(top["mrms_precip_in"].to_numpy(), dtype="float64"),
        "mrms_gage_event_totals": np.asarray(
            totals[["mrms_precip_in", "gage_precip_in"]].to_numpy(), dtype="float64"
        ).reshape(-1),
        "event_total_keys": np.array([f"{event}|{gage}" for event, gage in totals.index.tolist()], dtype=str),
        "merged_rows": np.int64(len(namespace["df_mrms_stageiv_gage"])),
        "no_na_no_zeros_rows": np.int64(len(namespace["event_timeseries_no_na_no_zeros"])),
    }


test_event_table_load = equivalence(
    _evidence(DCMP, 53, 88, "join MRMS, Stage IV and gage event tables", "reduction"),
    declaration=_prepare_dcmp_load,
    new=red.new_side(DCMP_LOAD),
    licences={
        name: Exact()
        for name in (
            "event_ids",
            "gage_ids",
            "top_mrms",
            "mrms_gage_event_totals",
            "event_total_keys",
            "merged_rows",
            "no_na_no_zeros_rows",
        )
    },
    hand_worked=_dcmp_load_hand_worked,
)(_pick_dcmp_load)


# ---- F25: bootstrap confidence interval on a fixed list of picks ----


def _dcmp_ci_values():
    return {"dif": _ci_dif(), "picks": _fixed_picks()}


def _dcmp_ci_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    return {"dif": pd.Series(values["dif"]), "picks": values["picks"]}


@lift(DCMP_CI, cases={"default": Case(values=_dcmp_ci_values, build=_dcmp_ci_build)})
def _prepare_dcmp_ci(loaded):
    import inspect

    import scipy.stats

    real_bootstrap = scipy.stats.bootstrap
    parameters = inspect.signature(real_bootstrap).parameters
    picks = loaded["picks"]

    class _FixedPicks(np.random.Generator):
        def __init__(self, table):
            super().__init__(np.random.PCG64(0))
            self._table = np.asarray(table)

        def integers(self, low, high=None, size=None, dtype="int64", endpoint=False, **kwargs):
            bound = int(high if high is not None else low)
            total = int(np.prod(size)) if size is not None else 1
            flat = self._table.reshape(-1)
            return (np.resize(flat, total) % bound).astype(dtype).reshape(size)

    def _bootstrap(data, statistic, **kwargs):
        generator = _FixedPicks(picks)
        if "rng" in parameters:
            return real_bootstrap(data, statistic, rng=generator, **kwargs)
        return real_bootstrap(data, statistic, random_state=generator, **kwargs)

    return {"np": np}, {"builtins._hydro_fetch_case": loaded, "scipy.stats.bootstrap": _bootstrap}


def _pick_dcmp_ci(namespace):
    import builtins

    loaded = vars(builtins)["_hydro_fetch_case"]
    low, high = namespace["compute_ci_bootstrap"](loaded["dif"], alpha=0.95, round_to=4)
    return {"ci_low": np.float64(low), "ci_high": np.float64(high)}


test_bootstrap_interval = equivalence(
    _evidence(DCMP, 397, 404, "bootstrap confidence interval", "resampling"),
    declaration=_prepare_dcmp_ci,
    new=red.new_side(DCMP_CI),
    licences={"ci_low": Exact(), "ci_high": Exact()},
)(_pick_dcmp_ci)


def _dcmp_ci_seed_values():
    return {"dif": _ci_dif()}


def _dcmp_ci_seed_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    return {"dif": pd.Series(values["dif"])}


def _prepare_dcmp_ci_seed(loaded):
    import inspect

    import scipy.stats

    real_bootstrap = scipy.stats.bootstrap
    parameters = inspect.signature(real_bootstrap).parameters

    def _bootstrap(data, statistic, **kwargs):
        generator = np.random.default_rng(20240601)
        if "rng" in parameters:
            return real_bootstrap(data, statistic, rng=generator, **kwargs)
        return real_bootstrap(data, statistic, random_state=generator, **kwargs)

    return {"np": np}, {"builtins._hydro_fetch_case": loaded, "scipy.stats.bootstrap": _bootstrap}


_decl_dcmp_ci_seed = lift(DCMP_CI, cases={"default": Case(values=_dcmp_ci_seed_values, build=_dcmp_ci_seed_build)})(
    _prepare_dcmp_ci_seed
)


def _pick_dcmp_ci_seed(namespace):
    import builtins

    loaded = vars(builtins)["_hydro_fetch_case"]
    low, high = namespace["compute_ci_bootstrap"](loaded["dif"], alpha=0.95, round_to=4)
    return {"ci_low": np.float64(low), "ci_high": np.float64(high)}


def test_random_interval_is_reproducible_with_one_seed():
    from hydro_fetch.equivalence import lift_runner

    first = lift_runner.run_lift(ROOT, _decl_dcmp_ci_seed, _pick_dcmp_ci_seed, case="default")
    second = lift_runner.run_lift(ROOT, _decl_dcmp_ci_seed, _pick_dcmp_ci_seed, case="default")
    assert first.outputs["ci_low"] == second.outputs["ci_low"]
    assert first.outputs["ci_high"] == second.outputs["ci_high"]


# ---- F26: histogram comparing MRMS and Stage IV differences with gage ----


def _dcmp_hist_values():
    return {
        "mrms": np.array([1.0, 2.0, 3.0, 4.0, 2.5, 3.5, 1.5, 4.5], dtype="float64"),
        "stageiv": np.array([1.2, 2.2, 3.2, 4.2, 2.7, 3.7, 1.7, 4.7], dtype="float64"),
        "gage": np.array([0.5, 1.5, 2.0, 3.0, 2.0, 3.0, 1.0, 4.0], dtype="float64"),
        "picks": _fixed_picks(),
        "title": "MRMS and Stage IV minus Gage",
        "fname": "hist.png",
    }


def _dcmp_hist_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    frame = pd.DataFrame(
        {
            "mrms_precip_in": values["mrms"],
            "stageiv_precip_in": values["stageiv"],
            "gage_precip_in": values["gage"],
        }
    )
    plots = folder / "plots"
    plots.mkdir()
    return {
        "df": frame,
        "title": values["title"],
        "fname": values["fname"],
        "picks": values["picks"],
        "fldr_out_plots": str(plots) + "/",
    }


@lift(
    DCMP_HIST,
    supporting=(DCMP_CI,),
    adapted=True,
    cases={"default": Case(values=_dcmp_hist_values, build=_dcmp_hist_build)},
)
def _prepare_dcmp_hist(loaded):
    import inspect

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import scipy.stats

    real_bootstrap = scipy.stats.bootstrap
    parameters = inspect.signature(real_bootstrap).parameters
    picks = loaded["picks"]
    records: list[dict[str, Any]] = []
    loaded["records"] = records

    class _FixedPicks(np.random.Generator):
        def __init__(self, table):
            super().__init__(np.random.PCG64(0))
            self._table = np.asarray(table)

        def integers(self, low, high=None, size=None, dtype="int64", endpoint=False, **kwargs):
            bound = int(high if high is not None else low)
            total = int(np.prod(size)) if size is not None else 1
            flat = self._table.reshape(-1)
            return (np.resize(flat, total) % bound).astype(dtype).reshape(size)

    def _bootstrap(data, statistic, **kwargs):
        generator = _FixedPicks(picks)
        if "rng" in parameters:
            return real_bootstrap(data, statistic, rng=generator, **kwargs)
        return real_bootstrap(data, statistic, random_state=generator, **kwargs)

    class _Plot:
        def __getattr__(self, item):
            return getattr(plt, item)

        def savefig(self, *args, **kwargs):
            figure = plt.gcf()
            axis = figure.axes[0]
            containers = [[float(patch.get_height()) for patch in container.patches] for container in axis.containers]
            lefts = []
            if axis.containers:
                lefts = [float(patch.get_x()) for patch in axis.containers[0].patches]
                last = axis.containers[0].patches[-1]
                lefts.append(float(last.get_x() + last.get_width()))
            legend = axis.get_legend()
            records.append(
                {
                    "title": axis.get_title(),
                    "xlabel": axis.get_xlabel(),
                    "ylabel": axis.get_ylabel(),
                    "texts": [text.get_text() for text in figure.texts]
                    + [text.get_text() for axis in figure.axes for text in axis.texts],
                    "legend": [text.get_text() for text in legend.get_texts()] if legend is not None else [],
                    "containers": containers,
                    "bin_edges": lefts,
                }
            )
            plt.savefig(*args, **kwargs)
            plt.close(figure)

        def close(self, *args, **kwargs):
            plt.close(*args, **kwargs)

    return {
        "np": np,
        "plt": _Plot(),
        "fldr_out_plots": loaded["fldr_out_plots"],
    }, {"builtins._hydro_fetch_case": loaded, "scipy.stats.bootstrap": _bootstrap}


def _pick_dcmp_hist(namespace):
    import builtins
    import re

    import matplotlib.axes
    import matplotlib.pyplot as plt

    loaded = vars(builtins)["_hydro_fetch_case"]
    captured = []
    original_hist = matplotlib.axes.Axes.hist

    def _hist(self, x=None, *args, **kwargs):
        captured.append(np.asarray(x, dtype="float64"))
        return original_hist(self, x, *args, **kwargs)

    matplotlib.axes.Axes.hist = _hist
    try:
        namespace["plot_histogram_of_mrms_vs_stageiv_vs_gage_data"](loaded["df"], loaded["title"], loaded["fname"])
    finally:
        matplotlib.axes.Axes.hist = original_hist
    plt.close("all")
    record = loaded["records"][0]
    interval = None
    for text in record["texts"]:
        match = re.search(r"\$([-0-9.]+) \\leq \\mu_\{MRMS\} \\leq ([-0-9.]+)", str(text))
        if match is not None:
            interval = (float(match.group(1)), float(match.group(2)))
    if interval is None:
        raise ValueError(f"no MRMS interval in texts: {record['texts']!r}")
    return {
        "differences": captured[0],
        "interval_low": np.float64(interval[0]),
        "interval_high": np.float64(interval[1]),
    }


def _dcmp_hist_hand_worked(outputs):
    return (
        np.allclose(outputs["differences"], [0.5, 0.5, 1.0, 1.0, 0.5, 0.5, 0.5, 0.5])
        and np.isclose(outputs["interval_low"], 0.5)
        and np.isclose(outputs["interval_high"], 0.75)
    )


test_mrms_stageiv_histogram = equivalence(
    _evidence(DCMP, 405, 449, "histogram comparing MRMS and Stage IV with gage", "elementwise"),
    declaration=_prepare_dcmp_hist,
    new=red.new_side(DCMP_HIST),
    hand_worked=_dcmp_hist_hand_worked,
    licences={name: Exact() for name in ("differences", "interval_low", "interval_high")},
)(_pick_dcmp_hist)


# ---- F27: yearly rainfall anomalies relative to the mean ----


def _hb2_values():
    years = [2012, 2013, 2014, 2015, 2016]
    rates = np.arange(len(years) * 4, dtype="float64").reshape(len(years), 2, 2) + 1.0
    return {
        "years": np.array(years, dtype="int64"),
        "rates": rates,
        "exclude": True,
        "ncols": 2,
        "width": 4.0,
        "width_to_height": 2.0,
    }


def _hb2_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    dataset = xr.Dataset(
        {"rainrate": (("time", "latitude", "longitude"), values["rates"])},
        coords={
            "time": values["years"],
            "latitude": np.array([30.0, 31.0], dtype="float64"),
            "longitude": np.array([260.0, 261.0], dtype="float64"),
        },
    )
    plots = folder / "plots"
    plots.mkdir()
    return {
        "ds_yearly": dataset,
        "fldr_plots": str(plots) + "/{}",
        "exclude": values["exclude"],
        "ncols": values["ncols"],
        "width": values["width"],
        "width_to_height": values["width_to_height"],
    }


@lift(HB2_ANOMALY, cases={"default": Case(values=_hb2_values, build=_hb2_build)})
def _prepare_hb2(loaded):
    import time

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    return {
        "ds_yearly": loaded["ds_yearly"],
        "exclude_2013to2014": loaded["exclude"],
        "plt": plt,
        "ncols": loaded["ncols"],
        "width": loaded["width"],
        "width_to_height": loaded["width_to_height"],
        "fldr_plots": loaded["fldr_plots"],
        "time": time,
        "bm_time": 0.0,
    }, {}


def _pick_hb2(namespace):
    import matplotlib.pyplot as plt

    plt.close("all")
    anomalies = namespace["ds_yearly_anomolies"]
    mean = namespace["ds_yearly_rainrate_mean"]
    kept = namespace["ds_yearly_rainrate"]
    return {
        "anomalies": np.asarray(anomalies.values, dtype="float64"),
        "mean": np.asarray(mean.values, dtype="float64"),
        "kept_years": np.asarray(kept.time.values, dtype="int64"),
        "anomaly_years": np.asarray(anomalies.time.values, dtype="int64"),
    }


test_yearly_anomalies = equivalence(
    _evidence(HB2, 100, 121, "yearly rainfall anomalies relative to the mean", "elementwise"),
    declaration=_prepare_hb2,
    new=red.new_side(HB2_ANOMALY),
    licences={name: Exact() for name in ("anomalies", "mean", "kept_years", "anomaly_years")},
)(_pick_hb2)


# ---- F28: grid corner offsets from a center ----


def _cmb_values():
    return {
        "latitudes": np.array([30.1234, 32.5678], dtype="float64"),
        "longitudes": np.array([260.1111, 262.9999], dtype="float64"),
        "nw_lat": 32.5,
        "nw_lon": 260.0,
        "se_lat": 30.0,
        "se_lon": 263.0,
    }


def _cmb_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    dataset = xr.Dataset(
        {"v": (("latitude", "longitude"), np.zeros((2, 2), dtype="float64"))},
        coords={"latitude": values["latitudes"], "longitude": values["longitudes"]},
    )
    return {
        "ds_comb": dataset,
        "nw_lat": values["nw_lat"],
        "nw_lon": values["nw_lon"],
        "se_lat": values["se_lat"],
        "se_lon": values["se_lon"],
    }


@lift(CMB_CENTER, cases={"default": Case(values=_cmb_values, build=_cmb_build)})
def _prepare_cmb(loaded):
    return {"np": np}, {"builtins._hydro_fetch_case": loaded}


def _pick_cmb(namespace):
    import builtins

    loaded = vars(builtins)["_hydro_fetch_case"]
    offsets = namespace["check_for_center"](
        loaded["ds_comb"], loaded["nw_lat"], loaded["nw_lon"], loaded["se_lat"], loaded["se_lon"]
    )
    return {"offsets": np.asarray(offsets, dtype="float64")}


test_check_for_center = equivalence(
    _evidence(CMB, 411, 428, "grid corner offsets from a center", "elementwise"),
    declaration=_prepare_cmb,
    new=red.new_side(CMB_CENTER),
    licences={"offsets": Exact()},
)(_pick_cmb)


# ---- F29: collect bias-corrected qaqc diagnostics into monthly stores ----


def _da3_month_values():
    return {
        "success_dates": ["20150101", "20150201"],
        "daily_times": [
            "2015-01-01T00:00:00",
            "2015-01-02T00:00:00",
            "2015-01-03T00:00:00",
            "2015-01-05T00:00:00",
        ],
        "lat_clean": np.array([30.0, 31.0], dtype="float64"),
        "lat_dup": np.array([30.0, 30.0], dtype="float64"),
        "lon": np.array([260.0, 261.0], dtype="float64"),
        "day_value": 2.0,
        "clean_value": 3.0,
    }


def _da3_month_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    daily = folder / "daily"
    daily.mkdir()
    scratch = folder / "scratch"
    scratch.mkdir()

    def write_daily(name, stamp, bias, lat, value):
        dataset = xr.Dataset(
            {
                "mrms_biascorrected_daily_totals_mm": (
                    ("bias_corrected", "latitude", "longitude"),
                    np.full((1, 2, 2), value, dtype="float64"),
                ),
                "mrms_nonbiascorrected_daily_totals_mm": (
                    ("bias_corrected", "latitude", "longitude"),
                    np.full((1, 2, 2), value, dtype="float64"),
                ),
                "ref_daily_totals_mm": (
                    ("bias_corrected", "latitude", "longitude"),
                    np.full((1, 2, 2), value, dtype="float64"),
                ),
            },
            coords={
                "time": pd.to_datetime([stamp], format="%Y-%m-%dT%H:%M:%S"),
                "bias_corrected": [bias],
                "latitude": lat,
                "longitude": values["lon"],
            },
        )
        dataset.to_zarr(daily / name, mode="w")

    write_daily("20150101.zarr", values["daily_times"][0], False, values["lat_clean"], 1.0)
    write_daily("20150102.zarr", values["daily_times"][1], True, values["lat_dup"], values["day_value"])
    write_daily("20150103.zarr", values["daily_times"][2], True, values["lat_clean"], values["clean_value"])

    placeholder = xr.Dataset(
        {"placeholder": (("date", "latitude", "longitude"), np.zeros((1, 2, 2), dtype="float64"))},
        coords={
            "date": pd.to_datetime(["2015-02-01T00:00:00"], format="%Y-%m-%dT%H:%M:%S"),
            "latitude": values["lat_clean"],
            "longitude": values["lon"],
        },
    )
    placeholder.to_zarr(scratch / "da3_qaqc_201502.zarr", mode="w")
    old_daily = xr.Dataset(
        {
            "mrms_nonbiascorrected_daily_totals_mm": (
                ("bias_corrected", "latitude", "longitude"),
                np.full((1, 2, 2), 4.0, dtype="float64"),
            )
        },
        coords={
            "bias_corrected": [True],
            "latitude": values["lat_clean"],
            "longitude": values["lon"],
            "date": np.datetime64("2015-01-05T00:00:00", "ns"),
        },
    )
    old_daily.to_zarr(scratch / "da3_qaqc_2015-01-05.zarr", mode="w")
    return {
        "df_successes": pd.DataFrame({"date": values["success_dates"]}),
        "fldr_out": str(daily) + "/",
        "fldr_scratch_zarr": str(scratch) + "/",
        "year": 2015,
        "use_previous": True,
        "engine": "zarr",
        "final_output_type": "zarr",
    }


@lift(
    DA3_MONTH,
    supporting=(DA3_RESUME_MONTH, DA3_RESUME_DAY, DA2_DUP, UTILS_ZARR),
    adapted=True,
    cases={"default": Case(values=_da3_month_values, build=_da3_month_build)},
)
def _prepare_da3_month(loaded):
    import shutil
    import sys
    import time
    from glob import glob

    return {
        "df_successes": loaded["df_successes"],
        "fldr_out": loaded["fldr_out"],
        "fldr_scratch_zarr": loaded["fldr_scratch_zarr"],
        "year": loaded["year"],
        "use_previous_scratcj_outputs_if_available": loaded["use_previous"],
        "engine": loaded["engine"],
        "final_output_type": loaded["final_output_type"],
        "start_time": 0.0,
        "pd": pd,
        "xr": xr,
        "time": time,
        "glob": glob,
        "shutil": shutil,
        "sys": sys,
    }, {}


def _da3_month_hand_worked(outputs):
    latitudes = outputs["latitudes"].tolist()
    values = outputs["qaqc_values"]
    return (
        latitudes == [30.0, 31.0]
        and outputs["dates"].tolist() == ["2015-01-03", "2015-01-05", "2015-01-05"]
        and outputs["months"].tolist() == ["2015-01", "2015-02"]
        and outputs["duplicate_days"].tolist() == ["2015-01-02", "2015-01-03", "2015-01-05"]
        and outputs["duplicate_results"].tolist() == ["duplicates", "no_duplicates", "no_duplicates"]
        and np.allclose(values[:, 0, 0, 0], [3.0, 4.0, 2.0])
    )


def _pick_da3_month(namespace):
    import os

    paths = [str(path) for path in namespace["lst_monthly_outputs"]]
    new_path = next(path for path in paths if os.path.basename(path) == "da3_qaqc_201501.zarr")
    dataset = xr.open_dataset(new_path, engine="zarr")
    variable = dataset["mrms_nonbiascorrected_daily_totals_mm"].load()
    variable = variable.transpose("date", "bias_corrected", "latitude", "longitude")
    variable = variable.sortby("date")
    duplicate_series = namespace["s_dup_check_results"]
    pairs = sorted((os.path.basename(str(key)), str(value)) for key, value in duplicate_series.items())

    def month_of(path):
        stem = os.path.basename(path).removeprefix("da3_qaqc_").removesuffix(".zarr")
        return f"{stem[:4]}-{stem[4:6]}"

    def day_of(name):
        return name.removeprefix("da3_qaqc_").removesuffix(".zarr")

    return {
        "months": np.array(sorted(month_of(path) for path in paths), dtype=str),
        "dates": np.array([pd.Timestamp(value).strftime("%Y-%m-%d") for value in variable["date"].values], dtype=str),
        "latitudes": np.asarray(variable["latitude"].values, dtype="float64"),
        "longitudes": np.asarray(variable["longitude"].values, dtype="float64"),
        "qaqc_values": np.asarray(variable.values, dtype="float64"),
        "duplicate_days": np.array([day_of(name) for name, _ in pairs], dtype=str),
        "duplicate_results": np.array([value for _, value in pairs], dtype=str),
    }


test_monthly_qaqc = equivalence(
    _evidence(DA3, 105, 223, "collect qaqc diagnostics into monthly stores", "elementwise"),
    declaration=_prepare_da3_month,
    new=red.new_side(DA3_MONTH),
    licences={
        name: Exact()
        for name in (
            "months",
            "dates",
            "latitudes",
            "longitudes",
            "qaqc_values",
            "duplicate_days",
            "duplicate_results",
        )
    },
    hand_worked=_da3_month_hand_worked,
)(_pick_da3_month)


# ---- F30: write the yearly qaqc store and clean scratch ----


def _da3_year_values():
    return {
        "dates": ["2015-01-01T00:00:00", "2015-02-01T00:00:00"],
        "lat": np.array([30.0, 31.0], dtype="float64"),
        "lon": np.array([260.0, 261.0], dtype="float64"),
        "first": 1.0,
        "second": 2.0,
    }


def _da3_year_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    scratch = folder / "scratch"
    scratch.mkdir()
    out = folder / "out"
    out.mkdir()
    paths = []
    for stamp, value in ((values["dates"][0], values["first"]), (values["dates"][1], values["second"])):
        dataset = xr.Dataset(
            {
                "mrms_biascorrected_daily_totals_mm": (
                    ("date", "latitude", "longitude"),
                    np.full((1, 2, 2), value, dtype="float64"),
                )
            },
            coords={
                "date": pd.to_datetime([stamp], format="%Y-%m-%dT%H:%M:%S"),
                "latitude": values["lat"],
                "longitude": values["lon"],
            },
        )
        path = str(scratch / f"da3_qaqc_{stamp[:7].replace('-', '')}.zarr")
        dataset.to_zarr(path, mode="w")
        paths.append(path)
    return {
        "lst_monthly_outputs": paths,
        "fldr_out": str(out) + "/",
        "year": 2015,
    }


@lift(
    DA3_YEAR,
    supporting=(UTILS_ZARR,),
    adapted=True,
    cases={"default": Case(values=_da3_year_values, build=_da3_year_build)},
)
def _prepare_da3_year(loaded):
    import os
    import shutil
    import time

    return {
        "lst_monthly_outputs": loaded["lst_monthly_outputs"],
        "fldr_out": loaded["fldr_out"],
        "year": loaded["year"],
        "start_time": 0.0,
        "xr": xr,
        "time": time,
        "shutil": shutil,
        "os": os,
    }, {}


def _da3_year_hand_worked(outputs):
    return outputs["yearly_dates"].tolist() == ["2015-01-01", "2015-02-01"] and np.allclose(
        outputs["yearly_values"][:, 0, 0], [1.0, 2.0]
    )


def _pick_da3_year(namespace):
    path = namespace["fl_out_qaqc_out"]
    dataset = xr.open_dataset(path, engine="zarr").load()
    variable = dataset["mrms_biascorrected_daily_totals_mm"].transpose("date", "latitude", "longitude")
    return {
        "yearly_dates": np.array(
            [pd.Timestamp(value).strftime("%Y-%m-%d") for value in variable["date"].values], dtype=str
        ),
        "yearly_latitudes": np.asarray(variable["latitude"].values, dtype="float64"),
        "yearly_longitudes": np.asarray(variable["longitude"].values, dtype="float64"),
        "yearly_values": np.asarray(variable.values, dtype="float64"),
    }


test_yearly_qaqc = equivalence(
    _evidence(DA3, 224, 289, "write yearly qaqc store and clean scratch", "elementwise"),
    declaration=_prepare_da3_year,
    new=red.new_side(DA3_YEAR),
    licences={
        name: Exact()
        for name in (
            "yearly_dates",
            "yearly_latitudes",
            "yearly_longitudes",
            "yearly_values",
        )
    },
    hand_worked=_da3_year_hand_worked,
)(_pick_da3_year)


# ---- F31: open the combined qaqc store and name its grouping variables ----


def _da3b_load_values():
    return {
        "dates": ["2015-01-31T00:00:00", "2015-02-01T00:00:00"],
        "lat": np.array([30.0, 31.0], dtype="float64"),
        "lon": np.array([260.0, 261.0], dtype="float64"),
        "data": np.arange(8.0, dtype="float64").reshape(2, 2, 2) + 1.0,
    }


def _da3b_load_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    dataset = xr.Dataset(
        {"mrms_nonbiascorrected_daily_totals_mm": (("date", "latitude", "longitude"), values["data"])},
        coords={
            "date": pd.to_datetime(values["dates"], format="%Y-%m-%dT%H:%M:%S"),
            "latitude": values["lat"],
            "longitude": values["lon"],
        },
    )
    path = str(folder / "qaqc_all.nc")
    dataset.to_netcdf(path)
    return {"fl_nc_qaqc_out_all": path, "fldr_out": str(folder) + "/"}


@lift(DA3B_LOAD, adapted=True, cases={"default": Case(values=_da3b_load_values, build=_da3b_load_build)})
def _prepare_da3b_load(loaded):
    import time

    return {
        "time": time,
        "xr": xr,
        "fl_nc_qaqc_out_all": loaded["fl_nc_qaqc_out_all"],
        "fldr_out": loaded["fldr_out"],
    }, {}


def _da3b_load_hand_worked(outputs):
    return (
        outputs["year"].tolist() == [2015, 2015]
        and outputs["month"].tolist() == [1, 2]
        and outputs["year_month"].tolist() == ["2015-01", "2015-02"]
        and np.allclose(outputs["values"], (np.arange(8.0).reshape(2, 2, 2) + 1.0))
    )


def _pick_da3b_load(namespace):
    dataset = namespace["ds_qaqc_all"]
    name = next(iter(dataset.data_vars))
    groupings = [str(value) for value in namespace["groupings"]]

    def grouping_values(grouping):
        coordinate, attribute = grouping.split(".", 1)
        return np.asarray(getattr(dataset[coordinate].dt, attribute).values, dtype="int64")

    return {
        "dates": np.array([pd.Timestamp(value).strftime("%Y-%m-%d") for value in dataset["date"].values], dtype=str),
        "year": grouping_values(groupings[0]),
        "month": grouping_values(groupings[1]),
        "year_month": np.array([str(value) for value in dataset["year_month"].values], dtype=str),
        "values": np.asarray(dataset[name].compute().values, dtype="float64"),
    }


test_qaqc_open = equivalence(
    _evidence(DA3B, 27, 37, "open the combined qaqc store and name grouping variables", "elementwise"),
    declaration=_prepare_da3b_load,
    new=red.new_side(DA3B_LOAD),
    licences={name: Exact() for name in ("dates", "year", "month", "year_month", "values")},
    hand_worked=_da3b_load_hand_worked,
)(_pick_da3b_load)


# ---- F32: aggregate the qaqc store by year and coarsen to Stage IV ----


def _da3b_groups_values():
    return {
        "dates": ["2015-01-01T00:00:00", "2015-01-02T00:00:00", "2016-01-01T00:00:00"],
        "lat": np.array([30.0, 31.0], dtype="float64"),
        "lon": np.array([260.0, 261.0, 262.0], dtype="float64"),
        "stageiv_times": ["2015-01-01T00:00:00"],
        "stageiv_lat": np.array([29.0, 30.0, 31.0, 32.0], dtype="float64"),
        "stageiv_lon": np.array([-101.0, -100.0, -99.0], dtype="float64"),
        "stageiv": np.full((1, 4, 3), 5.0, dtype="float64"),
    }


def _da3b_groups_build(values: dict[str, Any], folder: Path) -> dict[str, Any]:
    data = np.zeros((3, 2, 3), dtype="float64")
    for index, value in enumerate((1.0, 2.0, 3.0)):
        data[index, :, :] = value
    qaqc = xr.Dataset(
        {"v": (("date", "latitude", "longitude"), data)},
        coords={
            "date": pd.to_datetime(values["dates"], format="%Y-%m-%dT%H:%M:%S"),
            "latitude": values["lat"],
            "longitude": values["lon"],
        },
    )
    qaqc_path = str(folder / "qaqc_all.nc")
    qaqc.to_netcdf(qaqc_path)
    stageiv_root = folder / "stageiv_root"
    subfolder = stageiv_root / "2001"
    subfolder.mkdir(parents=True)
    stageiv = xr.Dataset(
        {"stageiv_rain": (("time", "latitude", "longitude"), values["stageiv"])},
        coords={
            "time": pd.to_datetime(values["stageiv_times"], format="%Y-%m-%dT%H:%M:%S"),
            "latitude": values["stageiv_lat"],
            "longitude": values["stageiv_lon"],
        },
    )
    stageiv["infilled"] = 0.0
    stageiv.to_netcdf(subfolder / "latest.nc")
    out = folder / "out"
    out.mkdir()
    return {
        "fl_nc_qaqc_out_all": qaqc_path,
        "fldr_out": str(out) + "/",
        "fldr_nc_stageiv": str(stageiv_root) + "/",
    }


@lift(
    DA3B_GROUPS,
    supporting=(DA3B_LOAD, UTILS_ST4, UTILS_CLIP, UTILS_REGRID, DA3B_WRITE),
    adapted=True,
    cases={"default": Case(values=_da3b_groups_values, build=_da3b_groups_build)},
)
def _prepare_da3b_groups(loaded):
    import shutil
    import time
    from glob import glob

    import flox
    import flox.xarray

    return {
        "time": time,
        "xr": xr,
        "np": np,
        "glob": glob,
        "shutil": shutil,
        "flox": flox,
        "grouping_index": 0,
        "fl_nc_qaqc_out_all": loaded["fl_nc_qaqc_out_all"],
        "fldr_out": loaded["fldr_out"],
        "fldr_nc_stageiv": loaded["fldr_nc_stageiv"],
    }, {}


def _da3b_groups_hand_worked(outputs):
    min_expected = np.stack([np.ones((2, 3)), np.full((2, 3), 3.0)])
    max_expected = np.stack([np.full((2, 3), 2.0), np.full((2, 3), 3.0)])
    mean_expected = np.stack([np.full((2, 3), 1.5), np.full((2, 3), 3.0)])
    return (
        outputs["sum_years"].tolist() == [2015, 2016]
        and np.allclose(outputs["sum_values"], np.full((2, 2, 3), 3.0))
        and outputs["min_years"].tolist() == [2015, 2016]
        and np.allclose(outputs["min_values"], min_expected)
        and outputs["max_years"].tolist() == [2015, 2016]
        and np.allclose(outputs["max_values"], max_expected)
        and outputs["mean_years"].tolist() == [2015, 2016]
        and np.allclose(outputs["mean_values"], mean_expected)
        and len(outputs["quantile_levels"]) == 3
    )


def _pick_da3b_groups(namespace):
    import os

    outdir = namespace["fldr_out"]
    prefix = "_qaqc_of_resampled_data_date.year_"
    sum_ds = xr.open_dataset(os.path.join(outdir, prefix + "sum.nc"))
    min_ds = xr.open_dataset(os.path.join(outdir, prefix + "min.nc"))
    max_ds = xr.open_dataset(os.path.join(outdir, prefix + "max.nc"))
    mean_ds = xr.open_dataset(os.path.join(outdir, prefix + "mean.nc"))
    quants_ds = xr.open_dataset(os.path.join(outdir, prefix + "quants.nc"))
    return {
        "sum_years": np.asarray(sum_ds["year"].values, dtype="int64"),
        "sum_values": np.asarray(sum_ds["v"].values, dtype="float64"),
        "min_years": np.asarray(min_ds["year"].values, dtype="int64"),
        "min_values": np.asarray(min_ds["v"].values, dtype="float64"),
        "max_years": np.asarray(max_ds["year"].values, dtype="int64"),
        "max_values": np.asarray(max_ds["v"].values, dtype="float64"),
        "mean_years": np.asarray(mean_ds["year"].values, dtype="int64"),
        "mean_values": np.asarray(mean_ds["v"].values, dtype="float64"),
        "quantile_levels": np.asarray(quants_ds["quantile"].values, dtype="float64"),
        "quantile_values": np.asarray(quants_ds["v"].values, dtype="float64"),
        "quantile_years": np.asarray(quants_ds["year"].values, dtype="int64"),
    }


test_qaqc_groupby = equivalence(
    _evidence(DA3B, 71, 128, "aggregate qaqc by year and coarsen to Stage IV", "reduction"),
    declaration=_prepare_da3b_groups,
    new=red.new_side(DA3B_GROUPS),
    licences={
        name: Exact()
        for name in (
            "sum_years",
            "sum_values",
            "min_years",
            "min_values",
            "max_years",
            "max_values",
            "mean_years",
            "mean_values",
            "quantile_levels",
            "quantile_values",
            "quantile_years",
        )
    },
    hand_worked=_da3b_groups_hand_worked,
)(_pick_da3b_groups)


EXPECTED: list[Expected] = [
    Expected(declaration, picker, "default", side)
    for declaration, picker in (
        (_prepare_utils_paths, _pick_utils_paths),
        (_prepare_wl_test, _pick_wl_test),
        (_prepare_wl_compare, _pick_wl_compare),
        (_prepare_wl_succeeded, _pick_wl_succeeded),
        (_prepare_wl_loop, _pick_wl_loop),
        (_prepare_bgen_hexbins, _pick_bgen_hexbins),
        (_prepare_cgen_find, _pick_cgen_find),
        (_prepare_cgen_filter, _pick_cgen_filter),
        (_prepare_cgen_plots, _pick_cgen_plots),
        (_prepare_da2_dup, _pick_da2_dup),
        (_prepare_da2_total, _pick_da2_total),
        (_prepare_da2_diag, _pick_da2_diag),
        (_prepare_a0_dist, _pick_a0_dist),
        (_prepare_a0_frac, _pick_a0_frac),
        (_prepare_a0_hexbin, _pick_a0_hexbin),
        (_prepare_a0_load, _pick_a0_load),
        (_prepare_a0_yearly, _pick_a0_yearly),
        (_prepare_a0_monthly, _pick_a0_monthly),
        (_prepare_a2_merge, _pick_a2_merge),
        (_prepare_bgenv_mask, _pick_bgenv_mask),
        (_prepare_bgenv_filter, _pick_bgenv_filter),
        (_prepare_bgenv_hist, _bgenv_hist_pick),
        (_prepare_bgenv_all, _pick_bgenv_all),
        (_prepare_dcmp_load, _pick_dcmp_load),
        (_prepare_dcmp_ci, _pick_dcmp_ci),
        (_prepare_dcmp_hist, _pick_dcmp_hist),
        (_prepare_hb2, _pick_hb2),
        (_prepare_cmb, _pick_cmb),
        (_prepare_da3_month, _pick_da3_month),
        (_prepare_da3_year, _pick_da3_year),
        (_prepare_da3b_load, _pick_da3b_load),
        (_prepare_da3b_groups, _pick_da3b_groups),
    )
    for side in ("old", "today")
]


def test_stored_records_are_valid():
    """DR-4: the stored values check is its own test and fails a corpus run when a record is bad."""
    result = reference_values.check(ROOT, EXPECTED)
    assert isinstance(result, corpus_record.Clean), result
