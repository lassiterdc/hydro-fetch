"""Put slices of the full MRMS grid onto the AORC grid and measure the time and the memory.

The rain is made up. Run it from the repository as
`python tests/resampling/full_day.py --slices 12 --threads 4 --most-gb 4`. It prints the time of
each slice and the peak memory of the process, and ends with status 1 above the limit.
"""

from __future__ import annotations

import argparse
import os
import resource
import sys
import time

# One thread for each worker: the workers are the threads that are counted.
os.environ["OPENBLAS_NUM_THREADS"] = os.environ["OMP_NUM_THREADS"] = "1"

import dask  # noqa: E402
import dask.array as da  # noqa: E402
import numpy as np  # noqa: E402
import xarray as xr  # noqa: E402

from hydro_fetch.product.grid import Grid  # noqa: E402
from hydro_fetch.product.options import resolve  # noqa: E402
from hydro_fetch.resampling.align import Axis, align  # noqa: E402
from hydro_fetch.resampling.share import Sampled  # noqa: E402

# The CONUS grid of MRMS, and the AORC cells of 1/120 degree over the same ground.
MRMS = Grid("EPSG:4326", (-130.0, -60.0), (20.0, 55.0), 7000, 3500)
AORC = Grid("EPSG:4326", (-130 - 1 / 240, -60 + 1 / 240), (20 - 1 / 240, 55 + 1 / 240), 8401, 4201)


def _slice(number: int) -> np.ndarray:
    random = np.random.default_rng(number)
    values = random.gamma(0.5, 6.0, (MRMS.ny, MRMS.nx)).astype("float32")
    values[random.random(values.shape) < 0.02] = np.nan
    return values


def _given(slices: int) -> Sampled:
    values = da.stack(
        [da.from_delayed(dask.delayed(_slice)(n), (MRMS.ny, MRMS.nx), dtype="float32") for n in range(slices)]
    )
    times = np.datetime64("2026-01-01T00:00", "ns") + np.arange(slices) * np.timedelta64(2, "m")
    coords = {
        "time": times,
        "y": MRMS.y[1] - (np.arange(MRMS.ny) + 0.5) * 0.01,
        "x": MRMS.x[0] + (np.arange(MRMS.nx) + 0.5) * 0.01,
    }
    array = xr.DataArray(values, coords=coords, dims=("time", "y", "x"))
    return Sampled(array, None, None, "rate", "mm/h", "PT2M", "interval_start", grid=MRMS)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--slices", type=int, default=12)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--most-gb", type=float, default=4.0)
    asked = parser.parse_args()

    given = _given(asked.slices)
    onto = Axis(AORC, given.values["time"].values, "PT2M", "interval_start")
    method = resolve("spatial_method", "average", {"smallest_share": 0.9})
    out = align(given, onto, method=method, smallest_share=0.9)
    for number in range(asked.slices):
        begun = time.perf_counter()
        dask.compute(
            out.values[number].data, out.area_share[number].data, scheduler="threads", num_workers=asked.threads
        )
        print(f"slice {number}: {time.perf_counter() - begun:.2f} s", flush=True)
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024 / 1e9
    print(f"peak memory {peak:.2f} GB, limit {asked.most_gb} GB")
    return 0 if peak <= asked.most_gb else 1


if __name__ == "__main__":
    sys.exit(main())
