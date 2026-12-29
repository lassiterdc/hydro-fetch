"""Equivalence tests of the ten reduction rows (chunk C4).

Each test declares its legacy item, its preparation, its named cases and its picker. The old text
runs on a fresh build of the case; the picker returns the named outputs in the common form. The
stored values and their check live beside these declarations.
"""

from __future__ import annotations

import time
import types
from pathlib import Path
from typing import Any

import geopandas as gpd
import matplotlib.pyplot as plt  # noqa: F401  (the supported legacy import block; importing before reach traces it keeps fc-list out of the trace)
import numpy as np
import pandas as pd
import rioxarray  # noqa: F401  (registers the .rio accessor used by the lifted text)
import xarray as xr

from hydro_fetch.equivalence import red_on_arrival as red
from hydro_fetch.equivalence import reference_values as rv
from hydro_fetch.equivalence.capability_census import RejectedArms
from hydro_fetch.equivalence.corpus_record import Clean
from hydro_fetch.equivalence.decorator import Evidence, equivalence
from hydro_fetch.equivalence.lift_runner import Case, lift
from hydro_fetch.equivalence.range_cutter import RULE, cut_range, label

ROOT = Path(__file__).resolve().parents[3]

B = "_old_code_to_refactor/from_multidriver_swg/_b_gen_wshed-precip-tseries-from-mrms.py"
UTILS = "_old_code_to_refactor/hpc/__utils.py"
IEXT = "_old_code_to_refactor/hpc/_i_extract_mrms_at_gages.py"
DCOMP = "_old_code_to_refactor/local/d_compare_gaga_vs_mrms_events_vs_stageIV.py"

IEXT_IMPORTS = f"{IEXT}:1-23"

NEAREST_CELLS = f"{B}:182-207"
NEAREST_AORC = f"{B}:208-245"
SUBS_TABLE = f"{B}:252-258"
SERIES = f"{B}:261-294"
AORC_CSV = f"{B}:295-299"
MRMS_CSV = f"{B}:300-307"
OPTIONS = f"{UTILS}:19-34"
ZARR_ENCODING = f"{UTILS}:70-77"
MRMS_LISTING = f"{IEXT}:39-52"
CHECK_DUPLICATES = f"{IEXT}:53-68"
AT_GAGES = f"{IEXT}:69-145"
EVENT_DEPTH = f"{DCOMP}:151-168"


def _evidence(path: str, first: int, last: int, capability: str, operation_class: str = "reduction") -> Evidence:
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


# ---- R1: nearest grid cell to each subcatchment centroid ----


def _r1_values_two():
    return {
        "latitude": np.array([30.0, 31.0], dtype="float64"),
        "longitude": np.array([260.0, 261.0], dtype="float64"),
        "sub_bounds": np.array(
            [[259.9, 29.9, 260.1, 30.1], [260.9, 30.9, 261.1, 31.1]],
            dtype="float64",
        ),
        "sub_names": ["A", "B"],
    }


def _r1_values_shared():
    return {
        "latitude": np.array([30.0, 31.0], dtype="float64"),
        "longitude": np.array([260.0, 261.0], dtype="float64"),
        "sub_bounds": np.array(
            [[259.9, 29.9, 260.1, 30.1], [259.6, 29.6, 259.8, 29.8]],
            dtype="float64",
        ),
        "sub_names": ["A", "B"],
    }


def _r1_build(values, folder):
    import geopandas as gpd
    import numpy as np
    import shapely.geometry
    import xarray as xr

    latitude = np.asarray(values["latitude"], dtype="float64")
    longitude = np.asarray(values["longitude"], dtype="float64")
    ds_rain = xr.Dataset(
        {"rainrate": (("latitude", "longitude"), np.zeros((len(latitude), len(longitude)), dtype="float64"))},
        coords={"latitude": latitude, "longitude": longitude},
    )
    bounds = np.asarray(values["sub_bounds"], dtype="float64")
    geoms = [shapely.geometry.box(float(b[0]), float(b[1]), float(b[2]), float(b[3])) for b in bounds]
    gdf_subs = gpd.GeoDataFrame({"NAME": list(values["sub_names"])}, geometry=geoms, crs="EPSG:4326")
    gdf_subs = gdf_subs.to_crs("EPSG:2284")
    return {"ds_rain": ds_rain, "gdf_subs": gdf_subs}


@lift(
    NEAREST_CELLS,
    cases={
        "two_subs": Case(values=_r1_values_two, build=_r1_build),
        "shared_cell": Case(values=_r1_values_shared, build=_r1_build),
    },
)
def _prepare_nearest_cells(loaded):
    return {"gpd": gpd, "np": np, "pd": pd}, {"builtins._hydro_fetch_case": loaded}


def _pick_nearest_cells(namespace):
    import builtins

    import numpy as np

    loaded = vars(builtins)["_hydro_fetch_case"]
    unique, per_sub = namespace["return_gridcells_nearest_subcatchments"](loaded["ds_rain"], loaded["gdf_subs"])
    return {
        "unique_ids": np.asarray(unique.index.to_numpy()),
        "unique_cells": np.asarray(unique[["x_lon", "y_lat"]].to_numpy(), dtype="float64"),
        "sub_ids": np.asarray(per_sub.index.to_numpy()),
        "cells_per_sub": np.asarray(per_sub[["x_lon", "y_lat"]].to_numpy(), dtype="float64"),
    }


def _pick_nearest_cells_shared(namespace):
    import builtins

    import numpy as np

    loaded = vars(builtins)["_hydro_fetch_case"]
    unique, per_sub = namespace["return_gridcells_nearest_subcatchments"](loaded["ds_rain"], loaded["gdf_subs"])
    return {
        "unique_ids": np.asarray(unique.index.to_numpy()),
        "unique_cells": np.asarray(unique[["x_lon", "y_lat"]].to_numpy(), dtype="float64"),
        "sub_ids": np.asarray(per_sub.index.to_numpy()),
        "cells_per_sub": np.asarray(per_sub[["x_lon", "y_lat"]].to_numpy(), dtype="float64"),
    }


def _hand_nearest_two(outputs):
    import numpy as np

    unique = np.asarray(outputs["unique_cells"], dtype="float64")
    per_sub = np.asarray(outputs["cells_per_sub"], dtype="float64")
    expected = np.array([[260.0, 30.0], [261.0, 31.0]], dtype="float64")
    unique_sorted = unique[np.lexsort((unique[:, 1], unique[:, 0]))] if len(unique) else unique
    per_sub_sorted = per_sub[np.lexsort((per_sub[:, 1], per_sub[:, 0]))] if len(per_sub) else per_sub
    return bool(np.array_equal(unique_sorted, expected) and np.array_equal(per_sub_sorted, expected))


def _hand_nearest_shared(outputs):
    import numpy as np

    unique = np.asarray(outputs["unique_cells"], dtype="float64")
    per_sub = np.asarray(outputs["cells_per_sub"], dtype="float64")
    expected_unique = np.array([[260.0, 30.0]], dtype="float64")
    expected_all = np.array([[260.0, 30.0], [260.0, 30.0]], dtype="float64")
    return bool(np.array_equal(unique, expected_unique) and np.array_equal(per_sub, expected_all))


test_nearest_cells_two_subs = equivalence(
    _evidence(B, 182, 207, "nearest grid cell to subcatchment centroids", "reduction"),
    declaration=_prepare_nearest_cells,
    new=red.new_side(NEAREST_CELLS),
    case="two_subs",
    licences={},
    hand_worked=_hand_nearest_two,
)(_pick_nearest_cells)

test_nearest_cells_shared_cell = equivalence(
    _evidence(B, 182, 207, "nearest grid cell to subcatchment centroids", "reduction"),
    declaration=_prepare_nearest_cells,
    new=red.new_side(NEAREST_CELLS),
    case="shared_cell",
    licences={},
    hand_worked=_hand_nearest_shared,
)(_pick_nearest_cells_shared)


# ---- R2: nearest AORC cell to each MRMS cell ----


def _r2_values_distinct():
    return {
        "mrms_latitude": np.array([30.0, 31.0], dtype="float64"),
        "mrms_longitude": np.array([260.0, 261.0], dtype="float64"),
        "sub_bounds": np.array(
            [[259.9, 29.9, 260.1, 30.1], [260.9, 30.9, 261.1, 31.1]],
            dtype="float64",
        ),
        "aorc_latitude": np.array([30.0, 31.0], dtype="float64"),
        "aorc_longitude": np.array([260.0, 261.0], dtype="float64"),
    }


def _r2_values_shared():
    return {
        "mrms_latitude": np.array([30.0, 31.0], dtype="float64"),
        "mrms_longitude": np.array([260.0, 261.0], dtype="float64"),
        "sub_bounds": np.array(
            [[259.9, 29.9, 260.1, 30.1], [260.9, 30.9, 261.1, 31.1]],
            dtype="float64",
        ),
        "aorc_latitude": np.array([30.0], dtype="float64"),
        "aorc_longitude": np.array([260.0], dtype="float64"),
    }


def _r2_build(values, folder):
    import geopandas as gpd
    import numpy as np
    import pandas as pd
    import shapely.geometry
    import xarray as xr

    mrms_lat = np.asarray(values["mrms_latitude"], dtype="float64")
    mrms_lon = np.asarray(values["mrms_longitude"], dtype="float64")
    ds_mrms = xr.Dataset(
        {"rainrate": (("latitude", "longitude"), np.zeros((len(mrms_lat), len(mrms_lon)), dtype="float64"))},
        coords={"latitude": mrms_lat, "longitude": mrms_lon},
    )
    bounds = np.asarray(values["sub_bounds"], dtype="float64")
    geoms = [shapely.geometry.box(float(b[0]), float(b[1]), float(b[2]), float(b[3])) for b in bounds]
    gdf_subs = gpd.GeoDataFrame({"NAME": ["A", "B"]}, geometry=geoms, crs="EPSG:4326").to_crs("EPSG:2284")
    aorc_lat = np.asarray(values["aorc_latitude"], dtype="float64")
    aorc_lon = np.asarray(values["aorc_longitude"], dtype="float64")
    times = pd.to_datetime(["2015-01-01T00:00:00"])
    ds_aorc = xr.Dataset(
        {
            "rainrate": (
                ("time", "latitude", "longitude"),
                np.zeros((1, len(aorc_lat), len(aorc_lon)), dtype="float64"),
            )
        },
        coords={"time": times, "latitude": aorc_lat, "longitude": aorc_lon},
    )
    return {"ds_mrms": ds_mrms, "gdf_subs": gdf_subs, "ds_aorc": ds_aorc}


@lift(
    NEAREST_AORC,
    supporting=(NEAREST_CELLS,),
    cases={
        "distinct": Case(values=_r2_values_distinct, build=_r2_build),
        "shared_cell": Case(values=_r2_values_shared, build=_r2_build),
    },
)
def _prepare_nearest_aorc(loaded):
    calls: list[Any] = []

    def exit_call(code=None):
        calls.append(code)

    stand_in = types.SimpleNamespace(exit=exit_call, calls=calls)
    return (
        {
            "gpd": gpd,
            "np": np,
            "pd": pd,
            "sys": stand_in,
            "ds_mrms": loaded["ds_mrms"],
            "gdf_subs": loaded["gdf_subs"],
            "ds_aorc": loaded["ds_aorc"],
        },
        {"builtins._hydro_fetch_case": loaded},
    )


def _pick_nearest_aorc(namespace):
    import numpy as np

    frame = namespace["df_aorc_at_subs_unique"]
    calls = namespace["sys"].calls
    return {
        "aorc_ids": np.asarray(frame.index.to_numpy()),
        "aorc_cells": np.asarray(frame[["x_lon", "y_lat"]].to_numpy(), dtype="float64"),
        "exit_calls": np.str_("|".join(str(code) for code in calls)),
    }


def _pick_nearest_aorc_shared(namespace):
    import numpy as np

    frame = namespace["df_aorc_at_subs_unique"]
    calls = namespace["sys"].calls
    return {
        "aorc_ids": np.asarray(frame.index.to_numpy()),
        "aorc_cells": np.asarray(frame[["x_lon", "y_lat"]].to_numpy(), dtype="float64"),
        "exit_calls": np.str_("|".join(str(code) for code in calls)),
    }


def _hand_aorc_distinct(outputs):
    import numpy as np

    cells = np.asarray(outputs["aorc_cells"], dtype="float64")
    expected = np.array([[260.0, 30.0], [261.0, 31.0]], dtype="float64")
    sorted_cells = cells[np.lexsort((cells[:, 1], cells[:, 0]))] if len(cells) else cells
    return bool(np.array_equal(sorted_cells, expected) and str(outputs["exit_calls"]) == "")


def _hand_aorc_shared(outputs):
    import numpy as np

    cells = np.asarray(outputs["aorc_cells"], dtype="float64")
    expected = np.array([[260.0, 30.0], [260.0, 30.0]], dtype="float64")
    return bool(np.array_equal(cells, expected) and "duplicate aorc values" in str(outputs["exit_calls"]))


test_nearest_aorc_distinct = equivalence(
    _evidence(B, 208, 245, "nearest AORC cell to each MRMS cell", "reduction"),
    declaration=_prepare_nearest_aorc,
    new=red.new_side(NEAREST_AORC),
    case="distinct",
    licences={},
    hand_worked=_hand_aorc_distinct,
)(_pick_nearest_aorc)

test_nearest_aorc_shared_cell = equivalence(
    _evidence(B, 208, 245, "nearest AORC cell to each MRMS cell", "reduction"),
    declaration=_prepare_nearest_aorc,
    new=red.new_side(NEAREST_AORC),
    case="shared_cell",
    licences={},
    hand_worked=_hand_aorc_shared,
)(_pick_nearest_aorc_shared)


# ---- R3: subcatchment to grid cell table ----


def _r3_values():
    return {
        "names": ["A", "B"],
        "raingage_ids": np.array([10, 3], dtype="int64"),
        "cells": np.array([[260.0, 30.0], [261.0, 31.0]], dtype="float64"),
    }


def _r3_build(values, folder):
    import geopandas as gpd
    import numpy as np
    import pandas as pd

    cells = np.asarray(values["cells"], dtype="float64")
    frame = pd.DataFrame(
        {"x_lon": cells[:, 0], "y_lat": cells[:, 1]},
        index=np.asarray(values["raingage_ids"]),
    )
    gdf_subs = gpd.GeoDataFrame({"NAME": list(values["names"])})
    out = folder / "subs_grid.csv"
    return {
        "df_mrms_at_subs": frame,
        "gdf_subs": gdf_subs,
        "f_out_b_csv_subs_w_mrms_grid": str(out),
    }


@lift(SUBS_TABLE, cases={"default": Case(values=_r3_values, build=_r3_build)})
def _prepare_subs_table(loaded):
    return (
        {
            "pd": pd,
            "df_mrms_at_subs": loaded["df_mrms_at_subs"],
            "gdf_subs": loaded["gdf_subs"],
            "f_out_b_csv_subs_w_mrms_grid": loaded["f_out_b_csv_subs_w_mrms_grid"],
        },
        {"builtins._hydro_fetch_case": loaded},
    )


def _pick_subs_table(namespace):
    import builtins
    import csv
    import io
    from pathlib import Path

    import numpy as np

    loaded = vars(builtins)["_hydro_fetch_case"]
    rows = list(csv.reader(io.StringIO(Path(loaded["f_out_b_csv_subs_w_mrms_grid"]).read_text())))
    return {
        "header": np.asarray(rows[0], dtype=str),
        "subcatchment_ids": np.asarray([row[1] for row in rows[1:]], dtype=str),
        "raingage_ids": np.asarray([row[2] for row in rows[1:]], dtype=str),
    }


def _hand_subs_table(outputs):
    ids = [str(item) for item in np.asarray(outputs["subcatchment_ids"])]
    raingages = [str(item) for item in np.asarray(outputs["raingage_ids"])]
    return bool(ids == ["A", "B"] and raingages == ["10", "3"])


test_subs_table = equivalence(
    _evidence(B, 252, 258, "subcatchment to grid cell table", "elementwise"),
    declaration=_prepare_subs_table,
    new=red.new_side(SUBS_TABLE),
    licences={},
    hand_worked=_hand_subs_table,
)(_pick_subs_table)


# ---- R4: per-cell rainfall time series and mean ----


def _r4_values_plain():
    return {
        "times": ["2015-01-01T00:00:00", "2015-01-01T00:00:00", "2015-01-01T00:05:00"],
        "latitude": np.array([30.0, 31.0], dtype="float64"),
        "longitude": np.array([260.0, 261.0], dtype="float64"),
        "cells": np.array([[260.0, 30.0], [261.0, 31.0]], dtype="float64"),
        "cell_values": np.array([[1.0, 2.0], [1.0, 2.0], [np.nan, 4.0]], dtype="float64"),
        "flag": None,
    }


def _r4_values_flag():
    return {
        "times": ["2015-01-01T00:00:00", "2015-01-01T00:05:00"],
        "latitude": np.array([30.0, 31.0], dtype="float64"),
        "longitude": np.array([260.0, 261.0], dtype="float64"),
        "cells": np.array([[260.0, 30.0], [261.0, 31.0]], dtype="float64"),
        "cell_values": np.array([[1.0, 2.0], [3.0, 4.0]], dtype="float64"),
        "flag": True,
    }


def _r4_values_flag_gap():
    return {
        "times": ["2015-01-01T00:00:00", "2015-01-01T00:05:00"],
        "latitude": np.array([30.0, 31.0], dtype="float64"),
        "longitude": np.array([260.0, 261.0], dtype="float64"),
        "cells": np.array([[260.0, 30.0], [261.0, 31.0]], dtype="float64"),
        "cell_values": np.array([[1.0, 2.0], [np.nan, 4.0]], dtype="float64"),
        "flag": True,
    }


def _r4_build(values, folder):
    import numpy as np
    import pandas as pd
    import xarray as xr

    latitude = np.asarray(values["latitude"], dtype="float64")
    longitude = np.asarray(values["longitude"], dtype="float64")
    cells = np.asarray(values["cells"], dtype="float64")
    cell_values = np.asarray(values["cell_values"], dtype="float64")
    times = pd.to_datetime(list(values["times"]))
    data = np.zeros((len(times), len(latitude), len(longitude)), dtype="float64")
    for index in range(len(cells)):
        i_lat = int(np.where(latitude == cells[index, 1])[0][0])
        i_lon = int(np.where(longitude == cells[index, 0])[0][0])
        data[:, i_lat, i_lon] = cell_values[:, index]
    if values["flag"] is None:
        ds_rain = xr.Dataset(
            {"rainrate": (("time", "latitude", "longitude"), data)},
            coords={"time": times, "latitude": latitude, "longitude": longitude},
        )
    else:
        ds_rain = xr.Dataset(
            {"rainrate": (("bias_corrected", "time", "latitude", "longitude"), data[None, ...])},
            coords={
                "bias_corrected": np.array([bool(values["flag"])], dtype=bool),
                "time": times,
                "latitude": latitude,
                "longitude": longitude,
            },
        )
    frame = pd.DataFrame({"x_lon": cells[:, 0], "y_lat": cells[:, 1]})
    return {"ds_rain": ds_rain, "df_rain_at_subs_unique": frame}


@lift(
    SERIES,
    supporting=(IEXT_IMPORTS,),
    cases={
        "plain": Case(values=_r4_values_plain, build=_r4_build),
        "flagged": Case(values=_r4_values_flag, build=_r4_build),
        "flagged_gap": Case(values=_r4_values_flag_gap, build=_r4_build),
    },
)
def _prepare_series(loaded):
    calls: list[Any] = []

    def exit_call(code=None):
        calls.append(code)

    exit_call.calls = calls
    return (
        {},
        {
            "sys.exit": exit_call,
            "__utils": types.SimpleNamespace(__all__=()),
            "builtins._hydro_fetch_case": loaded,
        },
    )


def _pick_series_plain(namespace):
    import builtins

    import numpy as np
    import pandas as pd

    loaded = vars(builtins)["_hydro_fetch_case"]
    frame = namespace["create_time_series"](loaded["ds_rain"], loaded["df_rain_at_subs_unique"])
    times = [pd.Timestamp(item).strftime("%Y-%m-%dT%H:%M:%S") for item in frame.index]
    cell_cols = [name for name in frame.columns if name not in ("rain_mean", "bias_corrected")]
    calls = getattr(getattr(namespace.get("sys"), "exit", None), "calls", [])
    messages = list(dict.fromkeys(str(code) for code in calls))
    if messages:
        return {"exit_calls": np.str_("|".join(messages))}
    return {
        "times": np.asarray(times, dtype=str),
        "cell_ids": np.asarray([str(name) for name in cell_cols], dtype=str),
        "series": np.asarray(frame[cell_cols].to_numpy(), dtype="float64"),
        "rain_mean": np.asarray(frame["rain_mean"].to_numpy(), dtype="float64"),
        "exit_calls": np.str_(""),
    }


def _pick_series_flagged(namespace):
    import builtins

    import numpy as np
    import pandas as pd

    loaded = vars(builtins)["_hydro_fetch_case"]
    frame = namespace["create_time_series"](loaded["ds_rain"], loaded["df_rain_at_subs_unique"])
    times = [pd.Timestamp(item).strftime("%Y-%m-%dT%H:%M:%S") for item in frame.index]
    cell_cols = [name for name in frame.columns if name not in ("rain_mean", "bias_corrected")]
    calls = getattr(getattr(namespace.get("sys"), "exit", None), "calls", [])
    messages = list(dict.fromkeys(str(code) for code in calls))
    if messages:
        return {"exit_calls": np.str_("|".join(messages))}
    outputs = {
        "times": np.asarray(times, dtype=str),
        "cell_ids": np.asarray([str(name) for name in cell_cols], dtype=str),
        "series": np.asarray(frame[cell_cols].to_numpy(), dtype="float64"),
        "rain_mean": np.asarray(frame["rain_mean"].to_numpy(), dtype="float64"),
        "exit_calls": np.str_(""),
    }
    if "bias_corrected" in frame.columns:
        outputs["bias_corrected"] = np.asarray(frame["bias_corrected"].to_numpy(), dtype=bool)
    return outputs


def _hand_series_plain(outputs):
    import numpy as np

    times = [str(item) for item in np.asarray(outputs["times"])]
    series = np.asarray(outputs["series"], dtype="float64")
    mean = np.asarray(outputs["rain_mean"], dtype="float64")
    expected_series = np.array([[1.0, 2.0], [np.nan, 4.0]], dtype="float64")
    return bool(
        times == ["2015-01-01T00:00:00", "2015-01-01T00:05:00"]
        and series.shape == expected_series.shape
        and np.allclose(series, expected_series, equal_nan=True)
        and np.allclose(mean, np.array([1.5, 4.0], dtype="float64"), equal_nan=True)
    )


def _hand_series_flagged(outputs):
    import numpy as np

    times = [str(item) for item in np.asarray(outputs["times"])]
    series = np.asarray(outputs["series"], dtype="float64")
    mean = np.asarray(outputs["rain_mean"], dtype="float64")
    flags = np.asarray(outputs["bias_corrected"], dtype=bool)
    expected_series = np.array([[1.0, 2.0], [3.0, 4.0]], dtype="float64")
    return bool(
        times == ["2015-01-01T00:00:00", "2015-01-01T00:05:00"]
        and series.shape == expected_series.shape
        and np.allclose(series, expected_series, equal_nan=True)
        and np.allclose(mean, np.array([1.5, 3.5], dtype="float64"), equal_nan=True)
        and flags.shape == (2,)
        and bool(flags.all())
    )


test_series_plain = equivalence(
    _evidence(B, 261, 294, "per-cell rainfall time series and mean", "reduction"),
    declaration=_prepare_series,
    new=red.new_side(SERIES),
    case="plain",
    licences={},
    hand_worked=_hand_series_plain,
)(_pick_series_plain)

test_series_flagged = equivalence(
    _evidence(B, 261, 294, "per-cell rainfall time series and mean", "reduction"),
    declaration=_prepare_series,
    new=red.new_side(SERIES),
    case="flagged",
    licences={},
    hand_worked=_hand_series_flagged,
)(_pick_series_flagged)


def _hand_series_flagged_gap(outputs):
    return bool(
        set(outputs) == {"exit_calls"}
        and str(outputs["exit_calls"]) == "there is a misalignment in bias correction status"
    )


test_series_flagged_gap = equivalence(
    _evidence(B, 261, 294, "per-cell rainfall time series and mean", "reduction"),
    declaration=_prepare_series,
    new=red.new_side(SERIES),
    case="flagged_gap",
    licences={},
    hand_worked=_hand_series_flagged_gap,
)(_pick_series_flagged)


# ---- R5 and R6: cell series written to csv ----


def _series_values(cell_columns):
    def values():
        return {
            "times": ["2015-01-01T00:00:00", "2015-01-01T00:05:00"],
            "latitude": np.array([30.0, 31.0], dtype="float64"),
            "longitude": np.array([260.0, 261.0], dtype="float64"),
            "cells": np.array([[260.0, 30.0], [261.0, 31.0]], dtype="float64"),
            "cell_values": cell_columns,
        }

    return values


def _series_build(values, folder):
    import numpy as np
    import pandas as pd
    import xarray as xr

    latitude = np.asarray(values["latitude"], dtype="float64")
    longitude = np.asarray(values["longitude"], dtype="float64")
    cells = np.asarray(values["cells"], dtype="float64")
    cell_values = np.asarray(values["cell_values"], dtype="float64")
    times = pd.to_datetime(list(values["times"]))
    data = np.zeros((len(times), len(latitude), len(longitude)), dtype="float64")
    for index in range(len(cells)):
        i_lat = int(np.where(latitude == cells[index, 1])[0][0])
        i_lon = int(np.where(longitude == cells[index, 0])[0][0])
        data[:, i_lat, i_lon] = cell_values[:, index]
    ds = xr.Dataset(
        {"rainrate": (("time", "latitude", "longitude"), data)},
        coords={"time": times, "latitude": latitude, "longitude": longitude},
    )
    frame = pd.DataFrame({"x_lon": cells[:, 0], "y_lat": cells[:, 1]})
    out = folder / "rainfall.csv"
    return {"ds": ds, "df": frame, "csv": str(out)}


@lift(
    AORC_CSV,
    supporting=(IEXT_IMPORTS, SERIES),
    cases={
        "two_cells": Case(
            values=_series_values(np.array([[1.0, 2.0], [np.nan, 4.0]], dtype="float64")), build=_series_build
        )
    },
)
def _prepare_aorc_csv(loaded):
    return (
        {
            "ds_aorc": loaded["ds"],
            "df_aorc_at_subs_unique": loaded["df"],
            "f_aorc_rainfall": loaded["csv"],
        },
        {"__utils": types.SimpleNamespace(__all__=()), "builtins._hydro_fetch_case": loaded},
    )


@lift(
    MRMS_CSV,
    supporting=(IEXT_IMPORTS, SERIES),
    cases={
        "two_cells": Case(
            values=_series_values(np.array([[5.0, 6.0], [np.nan, 8.0]], dtype="float64")), build=_series_build
        )
    },
)
def _prepare_mrms_csv(loaded):
    return (
        {
            "ds_mrms": loaded["ds"],
            "df_mrms_at_subs_unique": loaded["df"],
            "f_mrms_rainfall": loaded["csv"],
        },
        {"__utils": types.SimpleNamespace(__all__=()), "builtins._hydro_fetch_case": loaded},
    )


def _pick_aorc_csv(namespace):
    import builtins

    import numpy as np
    import pandas as pd

    loaded = vars(builtins)["_hydro_fetch_case"]
    frame = pd.read_csv(loaded["csv"], index_col=0)
    times = [pd.Timestamp(item).strftime("%Y-%m-%dT%H:%M:%S") for item in frame.index]
    cell_cols = [name for name in frame.columns if name != "rain_mean"]
    return {
        "times": np.asarray(times, dtype=str),
        "cell_ids": np.asarray([str(name) for name in cell_cols], dtype=str),
        "series": np.asarray(frame[cell_cols].to_numpy(), dtype="float64"),
        "rain_mean": np.asarray(frame["rain_mean"].to_numpy(), dtype="float64"),
    }


def _pick_mrms_csv(namespace):
    import builtins

    import numpy as np
    import pandas as pd

    loaded = vars(builtins)["_hydro_fetch_case"]
    frame = pd.read_csv(loaded["csv"], index_col=0)
    times = [pd.Timestamp(item).strftime("%Y-%m-%dT%H:%M:%S") for item in frame.index]
    cell_cols = [name for name in frame.columns if name != "rain_mean"]
    return {
        "times": np.asarray(times, dtype=str),
        "cell_ids": np.asarray([str(name) for name in cell_cols], dtype=str),
        "series": np.asarray(frame[cell_cols].to_numpy(), dtype="float64"),
        "rain_mean": np.asarray(frame["rain_mean"].to_numpy(), dtype="float64"),
    }


def _hand_aorc_csv(outputs):
    import numpy as np

    times = [str(item) for item in np.asarray(outputs["times"])]
    series = np.asarray(outputs["series"], dtype="float64")
    mean = np.asarray(outputs["rain_mean"], dtype="float64")
    expected = np.array([[1.0, 2.0], [np.nan, 4.0]], dtype="float64")
    return bool(
        times == ["2015-01-01T00:00:00", "2015-01-01T00:05:00"]
        and series.shape == expected.shape
        and np.allclose(series, expected, equal_nan=True)
        and np.allclose(mean, np.array([1.5, 4.0], dtype="float64"), equal_nan=True)
    )


def _hand_mrms_csv(outputs):
    import numpy as np

    times = [str(item) for item in np.asarray(outputs["times"])]
    series = np.asarray(outputs["series"], dtype="float64")
    mean = np.asarray(outputs["rain_mean"], dtype="float64")
    expected = np.array([[5.0, 6.0], [np.nan, 8.0]], dtype="float64")
    return bool(
        times == ["2015-01-01T00:00:00", "2015-01-01T00:05:00"]
        and series.shape == expected.shape
        and np.allclose(series, expected, equal_nan=True)
        and np.allclose(mean, np.array([5.5, 8.0], dtype="float64"), equal_nan=True)
    )


test_aorc_csv = equivalence(
    _evidence(B, 295, 299, "write AORC cell series csv", "reduction"),
    declaration=_prepare_aorc_csv,
    new=red.new_side(AORC_CSV),
    licences={},
    hand_worked=_hand_aorc_csv,
)(_pick_aorc_csv)

test_mrms_csv = equivalence(
    _evidence(B, 300, 307, "write MRMS cell series csv", "reduction"),
    declaration=_prepare_mrms_csv,
    new=red.new_side(MRMS_CSV),
    licences={},
    hand_worked=_hand_mrms_csv,
)(_pick_mrms_csv)


# ---- R7: reduction project options ----


def _options_values():
    return {}


def _options_build(values, folder):
    return {}


@lift(OPTIONS, cases={"default": Case(values=_options_values, build=_options_build)})
def _prepare_options(loaded):
    return {}


def _pick_options(namespace):
    import numpy as np

    return {
        "use_quantized_data": np.bool_(namespace["use_quantized_data"]),
        "gage_id_attribute_in_shapefile": np.str_(namespace["gage_id_attribute_in_shapefile"]),
        "exclude_recent_from_mean": np.bool_(namespace["exclude_2013to2014_from_mean_for_anamolies_plot"]),
    }


def _hand_options(outputs):
    return (
        not bool(outputs["use_quantized_data"])
        and str(outputs["gage_id_attribute_in_shapefile"]) == "MONITORING"
        and bool(outputs["exclude_recent_from_mean"])
    )


test_options = equivalence(
    _evidence(UTILS, 19, 34, "reduction options from project configuration", "elementwise"),
    declaration=_prepare_options,
    new=red.new_side(OPTIONS),
    licences={},
    hand_worked=_hand_options,
)(_pick_options)


# ---- R8: MRMS file listing and gage neighbourhood bounds ----


def _listing_values(year):
    def values():
        return {
            "year": year,
            "files": ["2015_mrms_a.zarr", "2015_mrms_qaqc.zarr", "2016_mrms_b.zarr"],
            "points": np.array([[260.0, 30.0]], dtype="float64"),
        }

    return values


def _listing_build(values, folder):
    import geopandas as gpd
    import numpy as np
    import shapely.geometry

    mrms = folder / "mrms"
    mrms.mkdir()
    for name in values["files"]:
        (mrms / str(name)).mkdir()
    points = np.asarray(values["points"], dtype="float64")
    gdf = gpd.GeoDataFrame(
        geometry=[shapely.geometry.Point(float(point[0]), float(point[1])) for point in points],
        crs="EPSG:4326",
    )
    gages = folder / "rain_gages.geojson"
    gdf.to_file(gages, driver="GeoJSON")
    return {"fldr_mrms": str(mrms) + "/", "shp_gages": str(gages), "year": str(values["year"])}


@lift(
    MRMS_LISTING,
    supporting=(IEXT_IMPORTS,),
    cases={
        "year": Case(values=_listing_values("2015"), build=_listing_build),
        "all": Case(values=_listing_values("all"), build=_listing_build),
    },
)
def _prepare_listing(loaded):
    return (
        {
            "year": loaded["year"],
            "fldr_mrms": loaded["fldr_mrms"],
            "shp_gages": loaded["shp_gages"],
        },
        {"__utils": types.SimpleNamespace(__all__=()), "builtins._hydro_fetch_case": loaded},
    )


def _pick_listing_year(namespace):
    from pathlib import Path

    import numpy as np

    names = sorted(Path(str(item)).name for item in namespace["lst_f_mrms"])
    bounds = np.array(
        [namespace["minx"], namespace["miny"], namespace["maxx"], namespace["maxy"]],
        dtype="float64",
    )
    return {"files": np.asarray(names, dtype=str), "bounds": bounds}


def _pick_listing_all(namespace):
    from pathlib import Path

    import numpy as np

    names = sorted(Path(str(item)).name for item in namespace["lst_f_mrms"])
    bounds = np.array(
        [namespace["minx"], namespace["miny"], namespace["maxx"], namespace["maxy"]],
        dtype="float64",
    )
    return {"files": np.asarray(names, dtype=str), "bounds": bounds}


def _hand_listing_year(outputs):
    import numpy as np

    files = [str(item) for item in np.asarray(outputs["files"])]
    expected_bounds = np.array([260.0 - 2500.0, 30.0 - 2500.0, 260.0 + 2500.0, 30.0 + 2500.0], dtype="float64")
    return bool(
        files == ["2015_mrms_a.zarr", "2015_mrms_qaqc.zarr"]
        and np.allclose(np.asarray(outputs["bounds"], dtype="float64"), expected_bounds, atol=1e-6)
    )


def _hand_listing_all(outputs):
    import numpy as np

    files = [str(item) for item in np.asarray(outputs["files"])]
    expected_bounds = np.array([260.0 - 2500.0, 30.0 - 2500.0, 260.0 + 2500.0, 30.0 + 2500.0], dtype="float64")
    return bool(
        files == ["2015_mrms_a.zarr", "2016_mrms_b.zarr"]
        and np.allclose(np.asarray(outputs["bounds"], dtype="float64"), expected_bounds, atol=1e-6)
    )


test_listing_year = equivalence(
    _evidence(IEXT, 39, 52, "MRMS file listing and gage neighborhood bounds", "elementwise"),
    declaration=_prepare_listing,
    new=red.new_side(MRMS_LISTING),
    case="year",
    licences={},
    hand_worked=_hand_listing_year,
)(_pick_listing_year)

test_listing_all = equivalence(
    _evidence(IEXT, 39, 52, "MRMS file listing and gage neighborhood bounds", "elementwise"),
    declaration=_prepare_listing,
    new=red.new_side(MRMS_LISTING),
    case="all",
    licences={},
    hand_worked=_hand_listing_all,
)(_pick_listing_all)


# ---- R9: MRMS extraction at gages and compressed Zarr write ----


def _at_gages_values():
    return {
        "times": ["2015-01-01T00:00:00", "2015-01-01T00:05:00"],
        "latitude": np.array([29.9, 30.0, 30.2], dtype="float64"),
        "longitude": np.array([260.0, 261.0], dtype="float64"),
        "a_rain": np.array(
            [[[1.0, 11.0], [2.0, 12.0], [3.0, 13.0]], [[4.0, 14.0], [5.0, 15.0], [6.0, 16.0]]],
            dtype="float64",
        ),
        "a_flag": np.array([[7.0, 17.0], [8.0, 18.0], [9.0, 19.0]], dtype="float64"),
        "b_rain": np.array(
            [[[10.0, 20.0], [11.0, 21.0], [12.0, 22.0]], [[13.0, 23.0], [14.0, 24.0], [15.0, 25.0]]],
            dtype="float64",
        ),
        "c_rain": np.array(
            [[[20.0, 30.0], [21.0, 31.0], [22.0, 32.0]], [[23.0, 33.0], [24.0, 34.0], [25.0, 35.0]]],
            dtype="float64",
        ),
        "c_latitude": np.array([29.9, 29.9, 30.2], dtype="float64"),
        "bounds": np.array([-100.25, 29.0, -98.5, 31.0], dtype="float64"),
        "year": "2015",
    }


def _at_gages_build(values, folder):
    import numpy as np
    import pandas as pd
    import xarray as xr

    times = pd.to_datetime(list(values["times"]))
    latitude = np.asarray(values["latitude"], dtype="float64")
    longitude = np.asarray(values["longitude"], dtype="float64")
    mrms = folder / "mrms"
    mrms.mkdir()
    paths = []
    specs = [
        ("2015_mrms_a.zarr", True, np.asarray(values["a_rain"], dtype="float64"), np.asarray(values["a_flag"])),
        ("2015_mrms_b.zarr", False, np.asarray(values["b_rain"], dtype="float64"), None),
        ("2015_mrms_c.zarr", False, np.asarray(values["c_rain"], dtype="float64"), None),
    ]
    for name, flagged, rain, flag in specs:
        lat = np.asarray(values["c_latitude"], dtype="float64") if name == "2015_mrms_c.zarr" else latitude
        coords: dict[str, Any] = {
            "bias_corrected": np.array([flagged], dtype=bool),
            "time": times,
            "latitude": lat,
            "longitude": longitude,
        }
        data_vars: dict[str, Any] = {
            "rainrate": (("bias_corrected", "time", "latitude", "longitude"), rain[None, ...]),
        }
        if flag is not None:
            data_vars["qaqc_flag"] = (("bias_corrected", "latitude", "longitude"), flag[None, ...])
        dataset = xr.Dataset(data_vars, coords=coords)
        path = mrms / name
        dataset.to_zarr(str(path), mode="w")
        paths.append(str(path))
    out = folder / "out"
    out.mkdir()
    bounds = np.asarray(values["bounds"], dtype="float64")
    return {
        "lst_f_mrms": paths,
        "minx": float(bounds[0]),
        "miny": float(bounds[1]),
        "maxx": float(bounds[2]),
        "maxy": float(bounds[3]),
        "year": str(values["year"]),
        "fldr_out_zarr": str(out) + "/",
    }


@lift(
    AT_GAGES,
    supporting=(ZARR_ENCODING, CHECK_DUPLICATES),
    adapted=True,
    cases={"default": Case(values=_at_gages_values, build=_at_gages_build)},
)
def _prepare_at_gages(loaded):
    import dask

    return (
        {
            "xr": xr,
            "pd": pd,
            "dask": dask,
            "time": time,
            "engine": "zarr",
            "year": loaded["year"],
            "fldr_out_zarr": loaded["fldr_out_zarr"],
            "start_time": 0.0,
            "bm_time0": 0.0,
            "lst_f_mrms": loaded["lst_f_mrms"],
            "minx": loaded["minx"],
            "miny": loaded["miny"],
            "maxx": loaded["maxx"],
            "maxy": loaded["maxy"],
        },
        {"builtins._hydro_fetch_case": loaded},
    )


def _pick_at_gages(namespace):
    import numpy as np
    import xarray as xr

    base = namespace["fldr_out_zarr"]
    year = namespace["year"]
    rain = xr.open_dataset(f"{base}{year}_mrms_at_gages.zarr", engine="zarr", consolidated=True).load()
    qaqc = xr.open_dataset(f"{base}{year}_mrms_at_gages_qaqc.zarr", engine="zarr", consolidated=True).load()

    def stamps(values):
        return np.asarray([np.datetime_as_string(item, unit="s") for item in np.asarray(values)], dtype=str)

    return {
        "rain_times": stamps(rain["time"].values),
        "rain_latitude": np.asarray(rain["latitude"].values, dtype="float64"),
        "rain_longitude": np.asarray(rain["longitude"].values, dtype="float64"),
        "rain_bias_corrected": np.asarray(rain["bias_corrected"].values, dtype=bool),
        "rainrate": np.asarray(rain["rainrate"].values, dtype="float64"),
        "qaqc_dates": stamps(qaqc["date"].values),
        "qaqc_latitude": np.asarray(qaqc["latitude"].values, dtype="float64"),
        "qaqc_longitude": np.asarray(qaqc["longitude"].values, dtype="float64"),
        "qaqc_flag": np.asarray(qaqc["qaqc_flag"].values, dtype="float64"),
    }


def _hand_at_gages(outputs):
    import numpy as np

    rain = np.asarray(outputs["rainrate"], dtype="float64")
    expected_rain = np.full((2, 6, 3, 2), np.nan, dtype="float64")
    expected_rain[0, 2:4] = np.array(
        [[[10.0, 20.0], [11.0, 21.0], [12.0, 22.0]], [[13.0, 23.0], [14.0, 24.0], [15.0, 25.0]]],
        dtype="float64",
    )
    expected_rain[0, 4:6] = np.array(
        [[[20.0, 30.0], [21.0, 31.0], [22.0, 32.0]], [[23.0, 33.0], [24.0, 34.0], [25.0, 35.0]]],
        dtype="float64",
    )
    expected_rain[1, 0:2] = np.array(
        [[[1.0, 11.0], [2.0, 12.0], [3.0, 13.0]], [[4.0, 14.0], [5.0, 15.0], [6.0, 16.0]]],
        dtype="float64",
    )
    flags = np.asarray(outputs["rain_bias_corrected"], dtype=bool)
    qaqc_flag = np.asarray(outputs["qaqc_flag"], dtype="float64")
    expected_flag = np.full((3, 2, 3, 2), np.nan, dtype="float64")
    expected_flag[0, 1] = np.array([[7.0, 17.0], [8.0, 18.0], [9.0, 19.0]], dtype="float64")
    times = [str(item) for item in np.asarray(outputs["rain_times"])]
    expected_times = ["2015-01-01T00:00:00", "2015-01-01T00:05:00"] * 3
    dates = [str(item) for item in np.asarray(outputs["qaqc_dates"])]
    return bool(
        rain.shape == expected_rain.shape
        and np.allclose(rain, expected_rain, equal_nan=True)
        and flags.tolist() == [False, True]
        and times == expected_times
        and qaqc_flag.shape == expected_flag.shape
        and np.allclose(qaqc_flag, expected_flag, equal_nan=True)
        and dates == ["2015-01-01T00:00:00"] * 3
        and np.allclose(np.asarray(outputs["rain_latitude"], dtype="float64"), np.array([29.9, 30.0, 30.2]))
        and np.allclose(np.asarray(outputs["rain_longitude"], dtype="float64"), np.array([260.0, 261.0]))
    )


test_at_gages = equivalence(
    _evidence(IEXT, 69, 145, "MRMS at-gage extraction and compression", "reduction"),
    declaration=_prepare_at_gages,
    new=red.new_side(AT_GAGES),
    licences={},
    hand_worked=_hand_at_gages,
)(_pick_at_gages)


# ---- event depth factor from step count and inferred frequency ----


def _depth_values_hourly():
    return {
        "times": [
            "2015-01-01T00:00:00",
            "2015-01-01T01:00:00",
            "2015-01-01T02:00:00",
            "2015-01-01T03:00:00",
        ],
        "rate": np.array([1.0, 2.0, 3.0, 4.0], dtype="float64"),
    }


def _depth_values_quarter_hourly():
    return {
        "times": [
            "2015-01-01T00:00:00",
            "2015-01-01T00:15:00",
            "2015-01-01T00:30:00",
            "2015-01-01T00:45:00",
        ],
        "rate": np.array([1.0, 2.0, 3.0, 4.0], dtype="float64"),
    }


def _depth_build(values, folder):
    import numpy as np
    import pandas as pd
    import xarray as xr

    times = pd.to_datetime(list(values["times"]))
    rate = np.asarray(values["rate"], dtype="float64")
    data = xr.DataArray(
        rate,
        dims=("time",),
        coords={"time": times},
        name="rainrate",
    )
    return {"da": data}


@lift(
    EVENT_DEPTH,
    adapted=True,
    cases={
        "hourly": Case(values=_depth_values_hourly, build=_depth_build),
        "quarter_hourly": Case(values=_depth_values_quarter_hourly, build=_depth_build),
    },
)
def _prepare_depth(loaded):
    return (
        {"pd": pd, "np": np, "inches_per_mm": 1.0 / 25.4},
        {"builtins._hydro_fetch_case": loaded},
    )


def _pick_depth_hourly(namespace):
    import builtins

    import numpy as np
    import pandas as pd

    loaded = vars(builtins)["_hydro_fetch_case"]
    result = namespace["convert_mm_per_hour_to_in_per_event"](loaded["da"])
    times = [pd.Timestamp(item).strftime("%Y-%m-%dT%H:%M:%S") for item in result["time"].values]
    return {
        "times": np.asarray(times, dtype=str),
        "immediate_rate": np.asarray(result.values, dtype="float64"),
    }


def _pick_depth_quarter_hourly(namespace):
    import builtins

    import numpy as np
    import pandas as pd

    loaded = vars(builtins)["_hydro_fetch_case"]
    result = namespace["convert_mm_per_hour_to_in_per_event"](loaded["da"])
    times = [pd.Timestamp(item).strftime("%Y-%m-%dT%H:%M:%S") for item in result["time"].values]
    return {
        "times": np.asarray(times, dtype=str),
        "immediate_rate": np.asarray(result.values, dtype="float64"),
    }


def _hand_depth_hourly(outputs):
    import numpy as np

    got = np.asarray(outputs["immediate_rate"], dtype="float64")
    times = [str(item) for item in np.asarray(outputs["times"])]
    expected = np.array([1.0, 2.0, 3.0, 4.0], dtype="float64") * 4.0 / 25.4
    return bool(
        got.shape == expected.shape
        and np.allclose(got, expected)
        and times
        == [
            "2015-01-01T00:00:00",
            "2015-01-01T01:00:00",
            "2015-01-01T02:00:00",
            "2015-01-01T03:00:00",
        ]
    )


def _hand_depth_quarter_hourly(outputs):
    import numpy as np

    got = np.asarray(outputs["immediate_rate"], dtype="float64")
    times = [str(item) for item in np.asarray(outputs["times"])]
    expected = np.array([1.0, 2.0, 3.0, 4.0], dtype="float64") * 1.0 / 25.4
    return bool(
        got.shape == expected.shape
        and np.allclose(got, expected)
        and times
        == [
            "2015-01-01T00:00:00",
            "2015-01-01T00:15:00",
            "2015-01-01T00:30:00",
            "2015-01-01T00:45:00",
        ]
    )


test_depth_hourly = equivalence(
    _evidence(DCOMP, 151, 168, "event depth factor", "elementwise"),
    declaration=_prepare_depth,
    new=red.new_side(EVENT_DEPTH),
    case="hourly",
    licences={},
    hand_worked=_hand_depth_hourly,
)(_pick_depth_hourly)

test_depth_quarter_hourly = equivalence(
    _evidence(DCOMP, 151, 168, "event depth factor", "elementwise"),
    declaration=_prepare_depth,
    new=red.new_side(EVENT_DEPTH),
    case="quarter_hourly",
    licences={},
    hand_worked=_hand_depth_quarter_hourly,
)(_pick_depth_quarter_hourly)


EXPECTED: list[rv.Expected] = [
    rv.Expected(_prepare_nearest_cells, pick, case, side)
    for case, pick in (("two_subs", _pick_nearest_cells), ("shared_cell", _pick_nearest_cells_shared))
    for side in ("old", "today")
]
EXPECTED += [
    rv.Expected(_prepare_nearest_aorc, pick, case, side)
    for case, pick in (("distinct", _pick_nearest_aorc), ("shared_cell", _pick_nearest_aorc_shared))
    for side in ("old", "today")
]
EXPECTED += [rv.Expected(_prepare_subs_table, _pick_subs_table, "default", side) for side in ("old", "today")]
EXPECTED += [
    rv.Expected(_prepare_series, pick, case, side)
    for case, pick in (
        ("plain", _pick_series_plain),
        ("flagged", _pick_series_flagged),
        ("flagged_gap", _pick_series_flagged),
    )
    for side in ("old", "today")
]
EXPECTED += [rv.Expected(_prepare_aorc_csv, _pick_aorc_csv, "two_cells", side) for side in ("old", "today")]
EXPECTED += [rv.Expected(_prepare_mrms_csv, _pick_mrms_csv, "two_cells", side) for side in ("old", "today")]
EXPECTED += [rv.Expected(_prepare_options, _pick_options, "default", side) for side in ("old", "today")]
EXPECTED += [
    rv.Expected(_prepare_listing, pick, case, side)
    for case, pick in (("year", _pick_listing_year), ("all", _pick_listing_all))
    for side in ("old", "today")
]
EXPECTED += [rv.Expected(_prepare_at_gages, _pick_at_gages, "default", side) for side in ("old", "today")]
EXPECTED += [
    rv.Expected(_prepare_depth, pick, case, side)
    for case, pick in (("hourly", _pick_depth_hourly), ("quarter_hourly", _pick_depth_quarter_hourly))
    for side in ("old", "today")
]


def test_stored_values_are_valid():
    result = rv.check(ROOT, EXPECTED)
    assert isinstance(result, Clean), result
