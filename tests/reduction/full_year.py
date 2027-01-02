"""Measure reducing a run of days of two-minute data to 869 areas and to one watershed.

Not a test: `python tests/reduction/full_year.py --days 365`. It makes one product of made-up rain
rates for each day, reduces them twice and prints for each the time, the peak of memory of the
process so far and the sizes of the values and of the record. The peak includes making the parents.
"""

from __future__ import annotations

import argparse
import resource
import sys
import tempfile
import time
from datetime import timedelta
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parents[2]))

from hydro_fetch.product.grid import Grid  # noqa: E402
from hydro_fetch.reduction.reduce import reduce  # noqa: E402
from tests.reduction.products import (  # noqa: E402
    RATE,
    RUN,
    cell_box,
    day,
    features,
    gridded,
    hours,
    load,
    requested,
    way,
)

# Forty by forty cells of a hundredth of a degree.
PATCH = Grid("EPSG:4326", (-76.5, -76.1), (36.7, 37.1), 40, 40)


def _areas():
    rng = np.random.default_rng(0)
    corners = rng.uniform(1.0, 5.0, (869, 2))
    return features(
        {f"s{n}": cell_box(west, south, 0.2, 0.2, PATCH) for n, (west, south) in enumerate(corners)},
    )


def _size(path: Path) -> int:
    return sum(item.stat().st_size for item in path.rglob("*")) if path.is_dir() else path.stat().st_size


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=int, default=365)
    parser.add_argument("--memory", type=int, default=8000, help="megabytes")
    options = parser.parse_args()
    days = (day(1), day(1) + timedelta(days=options.days - 1))
    rng = np.random.default_rng(1)
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        parents = []
        for number in range(options.days):
            first = day(1) + timedelta(days=number)
            rain = rng.gamma(0.2, 5.0, (720, PATCH.ny, PATCH.nx)).astype("float32")
            times = hours(first, 1, 720) - np.timedelta64(2, "m")
            parents.append(
                gridded(
                    work / f"{first}.nc",
                    times,
                    {"rain": (rain, "rate", "mm/h")},
                    grid=PATCH,
                    dataset=RATE,
                    timestep="PT2M",
                    position="instantaneous",
                    # A day of two-minute radar comes as 720 source files, which the record names.
                    files=[(f"{first}_{n:03d}.grib2", first, "the whole domain", "v1") for n in range(720)],
                )
            )
        watershed = features({"watershed": cell_box(3.5, 3.5, 30, 30, PATCH)})
        for label, given in (("869 areas", _areas()), ("one watershed", watershed)):
            started = time.perf_counter()
            out = reduce(
                parents,
                way("area_mean", given, 0.9),
                given,
                PATCH,
                work / f"{label.replace(' ', '_')}.nc",
                format="netcdf",
                days=days,
                requested_extent=requested(days),
                lost_days={},
                run_context=RUN,
                memory=options.memory,
            )
            spent = time.perf_counter() - started
            data = load(out)
            values = sum(data[name].nbytes for name in data.data_vars if not str(name).startswith("hf_"))
            record = len(data["hf_record"].values.item())
            sidecar = out.with_name(out.name + ".provenance.json")
            print(
                f"{label}: {options.days} days, {spent:.1f} s, peak memory "
                f"{resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024:.0f} MB, values {values / 1e6:.2f} MB, "
                f"file {_size(out) / 1e6:.1f} MB, record {record / 1e6:.2f} MB in the file and "
                f"{_size(sidecar) / 1e6:.2f} MB beside it"
            )


if __name__ == "__main__":
    main()
