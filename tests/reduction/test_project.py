"""Through a project file: refusals before retrieval, and a product the store check accepts."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import geopandas
import numpy as np
import pytest
from shapely.geometry import LineString, Polygon, box

from hydro_fetch.failures import ConfigurationError
from hydro_fetch.product.grid import Grid
from hydro_fetch.product.options import load_registry
from hydro_fetch.query.request import Request, read_request, resolve_request
from hydro_fetch.query.span import CoverageFile
from hydro_fetch.query.verdict import judge
from hydro_fetch.reduction.apply import ReductionError
from hydro_fetch.reduction.reduce import reduce
from tests.query.test_request import entry, fetch, listing, project
from tests.reduction.products import RUN, cell_box, gridded, hours, load

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")

AORC = load_registry().datasets["aorc"].grid
# The cell of the AORC grid that holds 76.3 degrees west and 36.85 degrees north.
COLUMN = int((-76.3 - AORC.x[0]) / (AORC.x[1] - AORC.x[0]) * AORC.nx)
ROW = int((36.85 - AORC.y[0]) / (AORC.y[1] - AORC.y[0]) * AORC.ny)
DAYS = (date(2024, 6, 10), date(2024, 6, 11))
AREA = "POLYGON ((-78 35, -75 35, -75 38, -78 38, -78 35))"
# Twenty by twenty cells of the AORC grid around that cell, which is their eleventh column and row.
DX, DY = (AORC.x[1] - AORC.x[0]) / AORC.nx, (AORC.y[1] - AORC.y[0]) / AORC.ny
WEST, SOUTH = AORC.x[0] + (COLUMN - 10) * DX, AORC.y[0] + (ROW - 10) * DY
PATCH = Grid(AORC.crs, (WEST, WEST + 20 * DX), (SOUTH, SOUTH + 20 * DY), 20, 20)


def cells(column: float, row: float, across: float = 1.0, up: float = 1.0):
    return cell_box(COLUMN + column, ROW + row, across, up, AORC)


def frame(shapes: Sequence[Any], names: Sequence[str]) -> geopandas.GeoDataFrame:
    return geopandas.GeoDataFrame({"name": list(names)}, geometry=list(shapes), crs="EPSG:4326")


def day_files() -> list[CoverageFile]:
    start = date(2024, 6, 1)
    return [
        CoverageFile(name=f"{day}.nc", days=[day], area=AREA, mark="v1")
        for day in (start + timedelta(days=n) for n in range(30))
    ]


def resolve(
    folder: Path,
    shapes: geopandas.GeoDataFrame,
    *,
    option: str = "area_mean",
    class_: str = "area_series",
    location: Any = None,
) -> Request:
    reduced = entry(
        quantity="rainfall",
        input="rain",
        **{"class": class_},
        steps=[{"decision": "cell_to_feature", "option": option, "settings": {"smallest_share": 0.5}}],
        features={"file": "basins.geojson", "name_column": "name", "named_by": "the model"},
    )
    del reduced["datasets"]
    grid = entry(quantity="rainfall", datasets=["aorc"], **{"class": "grid"})
    middle = cells(0, 0).centroid
    changes: dict[str, Any] = {
        "products": {"rain": grid, "areas": reduced},
        "time": {"first": str(DAYS[0]), "last": str(DAYS[1])},
    }
    files = {"basins.geojson": shapes}
    if location is not None:
        changes["location"] = {"polygon": "region.geojson"}
        changes["extent"] = "shape"
        files["region.geojson"] = geopandas.GeoDataFrame(geometry=[location], crs="EPSG:4326")
    registry = load_registry()
    loaded = project(folder, fetch(**changes), registry, points=((middle.x, middle.y),), files=files)
    found = listing("aorc", first=date(2024, 6, 1), last=date(2024, 6, 30), published_to=date(2024, 6, 30))
    return resolve_request(loaded, [found.model_copy(update={"files": day_files()})], registry=registry)


def parents(folder: Path, columns: slice | None = None) -> list[Path]:
    """One hourly product for each day on the patch, each from its own file and the next one."""
    return [
        gridded(
            folder / f"{day}.nc",
            hours(day, 1),
            {"rainfall": (np.random.default_rng(number).random((24, 20, 20)).astype("float32"), "amount", "mm")},
            grid=PATCH,
            files=[(f"{on}.nc", on, AREA, "v1") for on in (day, day + timedelta(days=1))],
            columns=columns,
        )
        for number, day in enumerate(DAYS)
    ]


def make(request: Request, given: Sequence[Path], target: Path) -> Path:
    return reduce(
        given,
        request.steps("areas")[0],
        request.features("areas"),
        AORC,
        target,
        format="netcdf",
        days=DAYS,
        requested_extent=request.requested_extent("areas", "interval_end"),
        lost_days=request.lost_days("areas"),
        run_context=RUN,
        memory=8000,
    )


def test_a_product_of_a_saved_request_is_held_until_a_shape_changes(tmp_path: Path):
    basin = frame([cells(0, 0, 2.5, 1.5)], ["basin"])
    resolve(tmp_path / "one", basin).save(tmp_path / "request.json")
    request = read_request(tmp_path / "request.json")
    store = tmp_path / "store"
    store.mkdir()

    out = make(request, parents(tmp_path), store / "areas.nc")

    assert load(out)["feature"].values.tolist() == ["basin"]
    held = judge(request, "areas", store)
    assert (held.missing, list(held.held)) == ((), [str(day) for day in DAYS])
    changed = resolve(tmp_path / "two", frame([cells(0, 0, 2.5, 1.4)], ["basin"]))
    refused = judge(changed, "areas", store)
    assert not refused.held
    assert "step_list" in set(refused.reasons.values()).pop()


def test_four_faults_give_one_message_before_retrieval(tmp_path: Path):
    crossed = Polygon([(-76.31, 36.84), (-76.29, 36.86), (-76.29, 36.84), (-76.31, 36.86)])
    good = cells(0, 0)
    shapes = frame(
        [good, crossed, LineString([(-76.3, 36.85), (-76.29, 36.85)]), box(0, 0, 1, 1), good],
        ["twice", "crossed", "line", "far", "twice"],
    )
    with pytest.raises(ConfigurationError) as caught:
        resolve(tmp_path, shapes)
    found = {problem.where.removeprefix("products.areas: ") for problem in caught.value.problems}
    assert found == {"features.name", *(f"features.feature[{name}]" for name in ("crossed", "line", "far"))}


@pytest.mark.parametrize(("class_", "message"), [("time_series", "need the class area_series")])
def test_a_wrong_class_is_refused_before_retrieval(tmp_path: Path, class_: str, message: str):
    with pytest.raises(ConfigurationError, match=message):
        resolve(tmp_path, frame([cells(0, 0)], ["basin"]), class_=class_)


def test_cells_a_and_b_with_a_region_of_a(tmp_path: Path):
    over = frame([cells(0.2, 0.2, 1.2, 0.5)], ["f"])
    only_a = cells(0.05, 0.05, 0.9, 0.9)
    both = cells(0.05, 0.05, 1.9, 0.9)

    one = resolve(tmp_path / "one", over, option="one_cell", location=only_a)
    with pytest.raises(ConfigurationError, match="the region does not hold"):
        resolve(tmp_path / "mean", over, location=only_a)
    for option in ("one_cell", "area_mean"):
        resolve(tmp_path / f"both-{option}", over, option=option, location=both)

    # The step takes the parents that hold A alone, and refuses the mean.
    given = parents(tmp_path, slice(10, 11))
    make(one, given, tmp_path / "one.nc")
    mean = resolve(tmp_path / "again", over, location=both)
    with pytest.raises(ReductionError, match="lacks the cell"):
        make(mean, given, tmp_path / "mean.nc")
