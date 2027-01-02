"""The preserved rules: resolved with `pre_refactor_method=True`, and what they keep of the old script."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from shapely.geometry import box

from hydro_fetch.equivalence import divergence_ledger
from hydro_fetch.failures import ConfigurationError
from hydro_fetch.product.grid import Grid
from hydro_fetch.product.identity import reconstruct_identity
from hydro_fetch.product.options import load_registry, resolve
from hydro_fetch.query.request import resolve_project
from hydro_fetch.reduction.apply import ReductionError
from hydro_fetch.reduction.legacy import cell_mean, nearest, nearest_cell, shares_a_cell
from hydro_fetch.reduction.maps import one_cell
from hydro_fetch.reduction.reduce import reduce
from tests.query.test_request import entry, fetch, listing, project
from tests.reduction.products import GRID, RUN, cell_box, day, features, gridded, hours, load, requested
from tests.reduction.test_project import cells, day_files, frame, make, parents

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")

AREAS = features({"west": cell_box(0.2, 0.2, 0.3, 0.3), "east": cell_box(3.2, 0.2, 0.3, 0.3)})
WAY = {"projection": "EPSG:2284", "through": "none"}
FLAG = {"flag_values": np.array([0, 1], dtype="int8"), "flag_meanings": "no yes"}


def _step(given, through: str = "none"):
    settings = {"through": through, "features_digest": given.digest}
    return resolve("cell_to_feature", "legacy_cell_mean", settings)


def _product(tmp_path: Path, rain: np.ndarray, mark: np.ndarray | None = None) -> Path:
    variables = {"rain": (rain, "amount", "mm")}
    if mark is not None:
        variables["corrected"] = (mark, "none", "1")
    parent = gridded(tmp_path / "parent.nc", hours(day(1), 1), variables, attrs={"corrected": FLAG})
    days = (day(1), day(1))
    return reduce(
        [parent],
        _step(AREAS),
        AREAS,
        GRID,
        tmp_path / "out.nc",
        format="netcdf",
        days=days,
        requested_extent=requested(days),
        lost_days={},
        run_context=RUN,
        memory=8000,
    )


def _rain() -> np.ndarray:
    return np.random.default_rng(3).random((24, GRID.ny, GRID.nx)).astype("float32")


def test_every_feature_gets_the_mean_of_the_cells_of_all_of_them_and_cells_without_value_are_left_out(tmp_path):
    rain = _rain()
    rain[2, 0, 3] = rain[5, 0, 0] = rain[5, 0, 3] = np.nan
    data = load(_product(tmp_path, rain))

    both = rain[:, 0, [0, 3]].astype("float64")
    expected = np.array([np.nanmean(row) if np.isfinite(row).any() else np.nan for row in both])
    for index in range(2):
        np.testing.assert_allclose(data["rain"].values[:, index], expected, rtol=1e-7)
    np.testing.assert_array_equal(data["rain_area_share"].values[[2, 5]], [[0.5, 0.5], [0.0, 0.0]])
    assert data["map_weight"].values.tolist() == [0.5] * 4
    (step,) = reconstruct_identity(tmp_path / "out.nc").steps
    assert (step.option, step.settings["pair_id"]) == ("legacy_cell_mean", "cell-mean")


def test_a_mark_that_the_cells_share_is_carried(tmp_path):
    rain = _rain()
    rain[5, 0, 0] = rain[5, 0, 3] = np.nan
    mark = np.zeros(rain.shape, dtype="int8")
    mark[7:] = 1
    # A cell that no feature takes may differ, and so may a time without any value.
    mark[:, 4, 5] = 1
    mark[5, 0, 3] = 1
    data = load(_product(tmp_path, rain, mark))
    np.testing.assert_array_equal(data["corrected"].values[[0, 7]], [[0, 0], [1, 1]])


@pytest.mark.parametrize("fault", ["mark", "value"])
def test_cells_that_differ_in_a_mark_stop_with_the_old_message(tmp_path, fault):
    rain, mark = _rain(), np.zeros((24, GRID.ny, GRID.nx), dtype="int8")
    if fault == "mark":
        mark[3, 0, 3] = 1
    else:
        rain[3, 0, 3] = np.nan
    with pytest.raises(ReductionError, match="there is a misalignment in bias correction status"):
        _product(tmp_path, rain, mark)


def test_the_way_through_another_grid_can_end_in_another_cell_and_stops_on_a_shared_one():
    # The centre of the feature is just west of a cell of `GRID`; the coarse grid's centre is east of it.
    coarse = Grid("EPSG:4326", (-76.31, -76.25), (36.83, 36.88), 2, 5)
    given = features({"one": box(-76.301, 36.831, -76.3002, 36.839)})
    direct = nearest_cell(given, GRID, **WAY)
    assert direct.column.tolist() == one_cell(given, GRID).column.tolist() == [0]
    through, first = nearest(given.shapes, "EPSG:4326", GRID, projection="EPSG:2284", through=coarse)
    assert first[0].tolist() == [0] and through[0].tolist() == [1]
    assert shares_a_cell(_cells(0, 1), _cells(4, 4))
    assert not shares_a_cell(_cells(0, 0), _cells(4, 4))


def _cells(*columns: int) -> tuple[np.ndarray, np.ndarray]:
    return np.array(columns), np.zeros(len(columns), dtype=int)


def test_the_preserved_mean_needs_areas():
    with pytest.raises(ConfigurationError, match="no area"):
        cell_mean(features({"gage": cell_box(1, 1).centroid}), GRID, **WAY)


def _request(folder: Path, option: str, preserved: Mapping[str, Any] | None) -> Any:
    reduced = entry(
        quantity="rainfall",
        input="rain",
        **{"class": "area_series"},
        steps=[{"decision": "cell_to_feature", "option": option, "settings": {"smallest_share": 0.5}}],
        features={"file": "basins.geojson", "name_column": "name", "named_by": "the model"},
    )
    del reduced["datasets"]
    grid = entry(quantity="rainfall", datasets=["aorc"], **{"class": "grid"})
    data = fetch(
        products={"rain": grid, "areas": reduced},
        time={"first": "2024-06-10", "last": "2024-06-11"},
    )
    middle = cells(0, 0).centroid
    files = {"basins.geojson": frame([cells(0.2, 0.2, 0.3, 0.3), cells(1.2, 0.2, 0.3, 0.3)], ["a", "b"])}
    loaded = project(folder, data, load_registry(), points=((middle.x, middle.y),), files=files)
    # `project` writes the files; the preserved methods are asked for by resolving them again.
    assert loaded.preserved is None
    found = listing(
        "aorc", first=day_files()[0].days[0], last=day_files()[-1].days[0], published_to=day_files()[-1].days[0]
    )
    return resolve_project(
        "demo",
        "demo",
        [found.model_copy(update={"files": day_files()})],
        estate=folder / "estate",
        machine="desk",
        registry=load_registry(),
        pre_refactor_method=preserved is not None,
        preserved_settings=preserved,
    )


@pytest.mark.parametrize(
    ("current", "preserved", "pair"),
    [("one_cell", "legacy_nearest_cell", "nearest-cell"), ("area_mean", "legacy_cell_mean", "cell-mean")],
)
def test_a_project_resolved_with_the_preserved_methods_names_them_in_the_product(tmp_path, current, preserved, pair):
    request = _request(tmp_path, current, {pair: {"through": "none"}})
    (step,) = request.steps("areas")
    assert step.option == preserved and "smallest_share" not in step.settings
    out = make(request, parents(tmp_path), tmp_path / "out.nc")
    (written,) = reconstruct_identity(out).steps
    assert written.option == preserved
    assert written.settings["pair_id"] == pair
    assert written.settings["ledger_version"] == divergence_ledger.load().version
