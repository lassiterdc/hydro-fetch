"""Run SWMM 5.2 on small models whose outfall or rain gage reads one delivered time series file."""

from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

__all__ = ["rain", "rain_depth", "run"]

# The report periods land on 00:00, 01:00 and 02:00 of 2024-01-01; SWMM holds the first row
# backwards from its stamp, so all three rows are reported at their own stamps.
MODEL = """[OPTIONS]
FLOW_UNITS {units}
FLOW_ROUTING DYNWAVE
START_DATE 12/31/2023
START_TIME 23:00:00
END_DATE 01/01/2024
END_TIME 02:00:00
REPORT_START_DATE 12/31/2023
REPORT_START_TIME 23:00:00
REPORT_STEP {report_step}
ROUTING_STEP 10
VARIABLE_STEP 0
[JUNCTIONS]
J1 {invert} 40 0 0 0
[OUTFALLS]
O1 {invert} TIMESERIES level NO
[CONDUITS]
C1 J1 O1 100 0.01 0 0 0 0
[XSECTIONS]
C1 CIRCULAR 1 0 0 0 1
[TIMESERIES]
level FILE "{series}"
[REPORT]
NODES ALL
"""

RAIN_MODEL = """[OPTIONS]
FLOW_UNITS {units}
FLOW_ROUTING KINWAVE
START_DATE {start:%m/%d/%Y}
START_TIME {start:%H:%M:%S}
END_DATE {end:%m/%d/%Y}
END_TIME {end:%H:%M:%S}
REPORT_START_DATE {start:%m/%d/%Y}
REPORT_START_TIME {start:%H:%M:%S}
REPORT_STEP {report_step}
WET_STEP {report_step}
DRY_STEP {report_step}
ROUTING_STEP {report_step}
[RAINGAGES]
G1 {rainfall_type} {interval} 1.0 TIMESERIES rain
[SUBCATCHMENTS]
S1 G1 O1 1 100 100 1 0
[SUBAREAS]
S1 0.01 0.1 0 0 0 OUTLET
[INFILTRATION]
S1 3 0.5 4 7 0
[OUTFALLS]
O1 0 FREE NO
[TIMESERIES]
rain FILE "{series}"
[REPORT]
SUBCATCHMENTS ALL
"""

# SWMM can crash the process on a malformed file, so each run is its own process.
CHILD = """
import json
import sys

from swmm.toolkit import output, shared_enum as e, solver

inp, result = sys.argv[1], sys.argv[2]
solver.swmm_run(inp, inp + ".rpt", inp + ".out")
handle = output.init()
output.open(handle, inp + ".out")
try:
    periods = output.get_times(handle, e.Time.NUM_PERIODS)
    if sys.argv[3] == "rain":
        values = output.get_subcatch_series(handle, 0, e.SubcatchAttribute.RAINFALL, 0, periods - 1)
    else:
        names = [output.get_elem_name(handle, e.ElementType.NODE, index) for index in range(2)]
        node = names.index("O1")
        values = output.get_node_series(handle, node, e.NodeAttribute.HYDRAULIC_HEAD, 0, periods - 1)
    dates = [output.get_date_time(handle, index) for index in range(periods)]
finally:
    output.close(handle)
with open(inp + ".rpt", encoding="utf-8") as stream:
    totals = [line.split() for line in stream if line.strip().startswith("Total Precipitation")]
with open(result, "w", encoding="utf-8") as stream:
    json.dump(
        {
            "values": [float(value) for value in values],
            "dates": [float(day) for day in dates],
            "depth": float(totals[0][-1]) if totals else None,
        },
        stream,
    )
"""

OLE_EPOCH = dt.datetime(1899, 12, 30)


def _run(text: str, quantity: str) -> dict[str, Any]:
    """Run the model `text` in its own process and return what CHILD reads of `quantity`."""
    with tempfile.TemporaryDirectory() as scratch:
        directory = Path(scratch)
        model = directory / "model.inp"
        result = directory / "result.json"
        model.write_text(text, encoding="utf-8")
        completed = subprocess.run(
            [sys.executable, "-c", CHILD, str(model), str(result), quantity],
            capture_output=True,
            text=True,
            check=False,
        )
        if completed.returncode != 0 or not result.exists():
            raise RuntimeError(
                f"SWMM did not finish (status {completed.returncode}): "
                f"{completed.stderr.strip() or completed.stdout.strip()}"
            )
        return json.loads(result.read_text(encoding="utf-8"))


def _series(report: dict[str, Any]) -> list[tuple[dt.datetime, float]]:
    """Return the value at each report period."""
    stamps = [OLE_EPOCH + dt.timedelta(seconds=round(day * 86400)) for day in report["dates"]]
    return list(zip(stamps, report["values"], strict=True))


def run(
    series: str | Path,
    *,
    units: str = "CMS",
    invert: float = -10.0,
    report_step: str = "01:00:00",
) -> list[tuple[dt.datetime, float]]:
    """Run SWMM on `series` and return the outfall head at each report period.

    `units` is a SWMM flow unit system: CMS reads the file as metres, CFS as feet. `invert` is
    the outfall invert elevation in that unit. Raise `RuntimeError` when SWMM does not finish.
    """
    text = MODEL.format(
        units=units,
        invert=invert,
        report_step=report_step,
        series=Path(series).resolve().as_posix(),
    )
    return _series(_run(text, "level"))


def _rain_text(
    series: str | Path,
    start: dt.datetime,
    end: dt.datetime,
    *,
    units: str,
    rainfall_type: str,
    interval: str,
    report_step: str = "00:15:00",
) -> str:
    """Return the text of the rain model; its steps are as long as `report_step`."""
    return RAIN_MODEL.format(
        units=units,
        start=start,
        end=end,
        rainfall_type=rainfall_type,
        interval=interval,
        report_step=report_step,
        series=Path(series).resolve().as_posix(),
    )


def rain(*args: Any, **settings: Any) -> list[tuple[dt.datetime, float]]:
    """Run SWMM from `start` to `end` with a rain gage on `series`.

    The arguments are those of `_rain_text`. Return the rate the gage applies at each report period,
    in in/h for US flow units and mm/h for SI. `rainfall_type` and `interval` are the gage settings
    the header of the file states.
    """
    return _series(_run(_rain_text(*args, **settings), "rain"))


def rain_depth(*args: Any, **settings: Any) -> float:
    """Return the depth SWMM applied over the run, in inches or millimetres, for the arguments of `rain`."""
    return _run(_rain_text(*args, **settings), "rain")["depth"]
