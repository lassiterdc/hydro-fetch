"""Run SWMM 5.2 on a small model whose outfall reads one delivered time series file."""

from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
import tempfile
from pathlib import Path

__all__ = ["run"]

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
    names = [output.get_elem_name(handle, e.ElementType.NODE, index) for index in range(2)]
    node = names.index("O1")
    values = output.get_node_series(handle, node, e.NodeAttribute.HYDRAULIC_HEAD, 0, periods - 1)
    dates = [output.get_date_time(handle, index) for index in range(periods)]
finally:
    output.close(handle)
with open(result, "w", encoding="utf-8") as stream:
    json.dump(
        {"values": [float(value) for value in values], "dates": [float(day) for day in dates]},
        stream,
    )
"""

OLE_EPOCH = dt.datetime(1899, 12, 30)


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
    with tempfile.TemporaryDirectory() as scratch:
        directory = Path(scratch)
        model = directory / "model.inp"
        result = directory / "result.json"
        model.write_text(
            MODEL.format(
                units=units,
                invert=invert,
                report_step=report_step,
                series=Path(series).resolve().as_posix(),
            ),
            encoding="utf-8",
        )
        completed = subprocess.run(
            [sys.executable, "-c", CHILD, str(model), str(result)],
            capture_output=True,
            text=True,
            check=False,
        )
        if completed.returncode != 0 or not result.exists():
            raise RuntimeError(
                f"SWMM did not finish (status {completed.returncode}): "
                f"{completed.stderr.strip() or completed.stdout.strip()}"
            )
        report = json.loads(result.read_text(encoding="utf-8"))
    stamps = [OLE_EPOCH + dt.timedelta(seconds=round(day * 86400)) for day in report["dates"]]
    return list(zip(stamps, report["values"], strict=True))
