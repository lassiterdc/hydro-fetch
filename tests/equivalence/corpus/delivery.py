"""Equivalence tests of the delivery rows of the watershed rainfall script (chunk C4).

Two scope-in rows remain in the delivery system after the register correction that gave the two
product writers to the product system. The SWMM long-format table and the per-series ``.dat``
files are declared here, with the DQ-1 (c) answer on the file-set case.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from hydro_fetch.equivalence import red_on_arrival as red
from hydro_fetch.equivalence import reference_values as rv
from hydro_fetch.equivalence.capability_census import RejectedArms
from hydro_fetch.equivalence.corpus_record import Clean
from hydro_fetch.equivalence.decorator import Evidence, equivalence
from hydro_fetch.equivalence.lift_runner import Case, lift
from hydro_fetch.equivalence.range_cutter import RULE, cut_range, label

ROOT = Path(__file__).resolve().parents[3]

B = "_old_code_to_refactor/from_multidriver_swg/_b_gen_wshed-precip-tseries-from-mrms.py"

SWMM_LONG = f"{B}:308-335"
SWMM_FILES = f"{B}:336-346"


def _evidence(path: str, first: int, last: int, capability: str, operation_class: str = "elementwise") -> Evidence:
    return Evidence(
        path=path,
        start_line=first,
        end_line=last,
        segment_digest=label(RULE, cut_range(ROOT, path, first, last)),
        extraction_method="lifted",
        operation_class=operation_class,
        rejected_arms=RejectedArms(capability),
        reference_value=None,
        known_limits=(),
    )


# ---- D1: SWMM long-format rainfall table ----


def _long_values():
    return {
        "times": ["2015-01-01T00:00:00", "2015-01-01T00:05:00", "2015-01-01T00:10:00"],
        "gage_ids": ["101", "102"],
        "rainrate": np.array([[1.0, 0.0], [25.4, -1.0], [np.nan, 2.0]], dtype="float64"),
        "mm_per_inch": 25.4,
    }


def _long_build(values, folder):
    import numpy as np
    import pandas as pd

    frame = pd.DataFrame(
        np.asarray(values["rainrate"], dtype="float64"),
        index=pd.to_datetime(list(values["times"])),
        columns=list(values["gage_ids"]),
    )
    frame.index.name = "time"
    return {"df_mrms_tseries": frame, "mm_per_inch": float(values["mm_per_inch"])}


@lift(SWMM_LONG, cases={"default": Case(values=_long_values, build=_long_build)})
def _prepare_long(loaded):
    return (
        {
            "pd": pd,
            "df_mrms_tseries": loaded["df_mrms_tseries"],
            "mm_per_inch": loaded["mm_per_inch"],
        },
        {"builtins._hydro_fetch_case": loaded},
    )


def _pick_long(namespace):
    import numpy as np

    frame = namespace["df_long"]
    return {
        "station_id": np.asarray([str(item) for item in frame["station_id"]], dtype=str),
        "date": np.asarray([str(item) for item in frame["date"]], dtype=str),
        "time": np.asarray([str(item) for item in frame["time"]], dtype=str),
        "precip_in": np.asarray(frame["precip_in"].to_numpy(), dtype="float64"),
    }


def _hand_long(outputs):
    import numpy as np

    rows = sorted(
        zip(
            [str(item) for item in np.asarray(outputs["station_id"])],
            [str(item) for item in np.asarray(outputs["date"])],
            [str(item) for item in np.asarray(outputs["time"])],
            [float(item) for item in np.asarray(outputs["precip_in"])],
            strict=True,
        )
    )
    expected = sorted(
        [
            ("101", "01/01/2015", "00:00:00", 1.0 / 25.4),
            ("101", "01/01/2015", "00:05:00", 25.4 / 25.4),
            ("102", "01/01/2015", "00:10:00", 2.0 / 25.4),
        ]
    )
    if len(rows) != len(expected):
        return False
    return all(
        got[0] == want[0] and got[1] == want[1] and got[2] == want[2] and np.isclose(got[3], want[3])
        for got, want in zip(rows, expected, strict=True)
    )


test_swmm_long = equivalence(
    _evidence(B, 308, 335, "SWMM long-format rainfall table", "elementwise"),
    declaration=_prepare_long,
    new=red.new_side(SWMM_LONG),
    licences={},
    hand_worked=_hand_long,
)(_pick_long)


# ---- D2: one SWMM .dat file per gage series, with the mean and flag columns excluded ----


def _files_values(extra_columns):
    def values():
        station_ids = ["101", "102", "103"]
        dates = ["01/01/2015", "01/01/2015"]
        times = ["00:00:00", "00:05:00"]
        rows = [
            ("101", "01/01/2015", "00:00:00", 0.1),
            ("101", "01/01/2015", "00:05:00", 0.3),
            ("102", "01/01/2015", "00:00:00", 0.2),
        ]
        if extra_columns:
            station_ids = station_ids + ["rain_mean", "bias_corrected"]
            rows.append(("rain_mean", "01/01/2015", "00:00:00", 0.15))
            rows.append(("rain_mean", "01/01/2015", "00:05:00", 0.3))
            rows.append(("bias_corrected", "01/01/2015", "00:00:00", 0.0))
            rows.append(("bias_corrected", "01/01/2015", "00:05:00", 0.4))
        return {
            "gage_ids": station_ids,
            "times": times,
            "dates": dates,
            "station_id": [row[0] for row in rows],
            "row_date": [row[1] for row in rows],
            "row_time": [row[2] for row in rows],
            "precip_in": np.array([row[3] for row in rows], dtype="float64"),
        }

    return values


def _files_build(values, folder):
    import pandas as pd

    frame = pd.DataFrame(
        {
            "station_id": list(values["station_id"]),
            "date": list(values["row_date"]),
            "time": list(values["row_time"]),
            "precip_in": list(values["precip_in"]),
        }
    )
    out = folder / "swmm"
    out.mkdir()
    template = str(out / "rain_{}.dat")
    return {
        "gage_ids": list(values["gage_ids"]),
        "df_long": frame,
        "f_out_swmm_rainfall": template,
        "folder": str(out),
    }


@lift(
    SWMM_FILES,
    cases={
        "plain": Case(values=_files_values(False), build=_files_build),
        "with_mean_and_flag": Case(values=_files_values(True), build=_files_build),
    },
)
def _prepare_files(loaded):
    return (
        {
            "gage_ids": loaded["gage_ids"],
            "df_long": loaded["df_long"],
            "f_out_swmm_rainfall": loaded["f_out_swmm_rainfall"],
        },
        {"builtins._hydro_fetch_case": loaded},
    )


def _pick_files_plain(namespace):
    import builtins
    from pathlib import Path

    import numpy as np

    loaded = vars(builtins)["_hydro_fetch_case"]
    folder = Path(loaded["folder"])
    names = sorted(path.name for path in folder.glob("*.dat"))
    outputs = {"written_rainfall_files": np.asarray(names, dtype=str)}
    for gage in loaded["gage_ids"]:
        name = str(gage)
        if name in ("rain_mean", "bias_corrected"):
            continue
        path = folder / f"rain_{name}.dat"
        outputs[f"content_{name}"] = np.str_(path.read_text() if path.is_file() else "")
    return outputs


def _pick_files_with_mean(namespace):
    import builtins
    from pathlib import Path

    import numpy as np

    loaded = vars(builtins)["_hydro_fetch_case"]
    folder = Path(loaded["folder"])
    names = sorted(path.name for path in folder.glob("*.dat"))
    outputs = {"written_rainfall_files": np.asarray(names, dtype=str)}
    for gage in loaded["gage_ids"]:
        name = str(gage)
        if name in ("rain_mean", "bias_corrected"):
            continue
        path = folder / f"rain_{name}.dat"
        outputs[f"content_{name}"] = np.str_(path.read_text() if path.is_file() else "")
    return outputs


def _hand_files_plain(outputs):
    header = [";;MRMS Precipitation Data", ";;Rainfall (in/hr)"]
    names = sorted(str(item) for item in np.asarray(outputs["written_rainfall_files"]))
    contents = {key: str(value) for key, value in outputs.items() if key.startswith("content_")}
    return bool(
        names == ["rain_101.dat", "rain_102.dat", "rain_103.dat"]
        and contents
        == {
            "content_101": "\n".join([*header, "01/01/2015\t00:00:00\t0.1", "01/01/2015\t00:05:00\t0.3", ""]),
            "content_102": "\n".join([*header, "01/01/2015\t00:00:00\t0.2", ""]),
            "content_103": "\n".join([*header, ""]),
        }
    )


def _hand_files_with_mean_and_flag(outputs):
    header = [";;MRMS Precipitation Data", ";;Rainfall (in/hr)"]
    names = sorted(str(item) for item in np.asarray(outputs["written_rainfall_files"]))
    contents = {key: str(value) for key, value in outputs.items() if key.startswith("content_")}
    expected_contents = {
        "content_101": "\n".join([*header, "01/01/2015\t00:00:00\t0.1", "01/01/2015\t00:05:00\t0.3", ""]),
        "content_102": "\n".join([*header, "01/01/2015\t00:00:00\t0.2", ""]),
        "content_103": "\n".join([*header, ""]),
    }
    return bool(
        names
        == [
            "rain_101.dat",
            "rain_102.dat",
            "rain_103.dat",
            "rain_bias_corrected.dat",
            "rain_rain_mean.dat",
        ]
        and contents == expected_contents
    )


def _right_files_with_mean_and_flag(value):
    names = sorted(str(item) for item in np.asarray(value))
    return names == ["rain_101.dat", "rain_102.dat", "rain_103.dat"]


test_swmm_files_plain = equivalence(
    _evidence(B, 336, 346, "SWMM dat file per series", "elementwise"),
    declaration=_prepare_files,
    new=red.new_side(SWMM_FILES),
    case="plain",
    licences={},
    hand_worked=_hand_files_plain,
)(_pick_files_plain)

test_swmm_files_with_mean_and_flag = equivalence(
    _evidence(B, 336, 346, "SWMM dat file per series", "elementwise"),
    declaration=_prepare_files,
    new=red.new_side(SWMM_FILES),
    case="with_mean_and_flag",
    licences={},
    hand_worked=_hand_files_with_mean_and_flag,
    right={"written_rainfall_files": _right_files_with_mean_and_flag},
)(_pick_files_with_mean)


EXPECTED: list[rv.Expected] = [rv.Expected(_prepare_long, _pick_long, "default", side) for side in ("old", "today")]
EXPECTED += [
    rv.Expected(_prepare_files, pick, case, side)
    for case, pick in (("plain", _pick_files_plain), ("with_mean_and_flag", _pick_files_with_mean))
    for side in ("old", "today")
]


def test_stored_values_are_valid():
    result = rv.check(ROOT, EXPECTED)
    assert isinstance(result, Clean), result
