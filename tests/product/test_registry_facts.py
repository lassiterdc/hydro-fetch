"""Tests of the registry facts a request reads before any data is retrieved.

A supported dataset states its grid, full domain, first day and version, and the facts of each
quantity. A supported option states its margins, its result grid and the kinds of quantity it
accepts and gives. This file holds small readers that work only from the loaded registry: the grid
an option keeps, the distance and days a margin reads, the days a whole-period margin turns a day
into, and the source files a quantity needs.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Mapping
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from shapely.geometry import box, shape

from hydro_fetch.failures import ConfigurationError
from hydro_fetch.product.grid import Grid
from hydro_fetch.product.options import (
    WHOLE_PERIODS,
    Kind,
    Margin,
    OptionRefused,
    Quantity,
    RegistryError,
    ResultGrid,
    days_read,
    follow_kind,
    load_registry,
    resolve,
)

UNKNOWN = "unknown"
AMBIGUOUS = "ambiguous"

GRID_A = Grid("EPSG:4326", (0, 2), (0, 2), 2, 2)
GRID_B = Grid("EPSG:4326", (0, 4), (0, 4), 2, 2)

# Small readers over the loaded registry.


def _number(value: Any, settings: Mapping[str, Any] | None = None) -> Any:
    return (settings or {}).get(value, value) if isinstance(value, str) else value


def _one_grid(grids: Any) -> Any:
    """Return the one grid of a role, None for an absent one, or the ambiguous marker."""
    values = set(grids)
    if not values:
        return UNKNOWN
    if len(values) > 1:
        return AMBIGUOUS
    return next(iter(values))


def _result_grid(option: Any, inputs: Mapping[str, Any]) -> Any:
    """Return the grid an option's result keeps from the grids of its inputs."""
    chosen = option.result_grid
    if chosen.kind == "none":
        return None
    if chosen.kind == "grid":
        return chosen.grid
    if chosen.kind == "unknown":
        return UNKNOWN
    return _one_grid(inputs.get(chosen.role, ()))


def _margin_window(
    option: Any, role: str, inputs: Mapping[str, Any], settings: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Return the cells distance and the days a margin reads for one input role."""
    margin = option.margins[role]
    cells = _number(margin.cells, settings)
    grid = _one_grid(inputs.get(role, ()))
    if cells > 0:
        if grid in (None, UNKNOWN, AMBIGUOUS):
            raise ValueError(f"{cells} cells need one known grid, got {grid!r}")
        distance: Any = cells * (grid.x[1] - grid.x[0]) / grid.nx
    else:
        distance = None if grid in (UNKNOWN, AMBIGUOUS) else cells * 0.0
    if margin.whole_period is not None:
        period = margin.whole_period
        if period not in WHOLE_PERIODS:
            period = (settings or {})[period]
        return {"distance": distance, "whole_period": period}
    return {
        "distance": distance,
        "days_before": _number(margin.days_before, settings),
        "days_after": _number(margin.days_after, settings),
    }


def _period_days(option: Any, role: str, settings: Mapping[str, Any], day: date) -> tuple[date, date]:
    """Return the first and last day that a whole-period margin reads around `day`."""
    period = _margin_window(option, role, {"input": [GRID_A]}, settings)["whole_period"]
    if period == "P1M":
        first = day.replace(day=1)
        after = date(day.year + (day.month == 12), day.month % 12 + 1, 1)
        return first, after - timedelta(days=1)
    if period == "P1Y":
        return date(day.year, 1, 1), date(day.year, 12, 31)
    return day, day


def _source_files(registry: Any, dataset: str, quantity: str, first: date, last: date) -> list[date]:
    """Return the source files a span of days needs, by the quantity's closing file."""
    closing = registry.datasets[dataset].quantities[quantity].closing_file
    count = (last - first).days + 1
    files = [first + timedelta(days=offset) for offset in range(count)]
    if closing == "next_day":
        files.append(last + timedelta(days=1))
    return files


# Registry builders.


def _option(**changes: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "text": "an entry of a test",
        "state": "supported",
        "gives": "product",
        "value_version": "1",
        "implementation": "json:dumps",
        "window_dependence": {"temporal": "independent", "spatial": "independent"},
        "margins": {"input": {"cells": 0, "days_before": 0, "days_after": 0}},
        "result_grid": {"input": "input"},
        "kinds": [
            {
                "accepts": {"input": {"kind": "amount", "time": "period"}},
                "gives": {"kind": "amount", "time": "period"},
            }
        ],
    }
    entry.update(changes)
    return entry


def _decision(**options: Any) -> dict[str, Any]:
    return {"text": "an entry of a test", "owner": "test", "policy": "selection_required", "options": options}


def _dataset(**changes: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "text": "an entry of a test",
        "state": "supported",
        "quantities": {"rain": {"kind": "amount", "time": "period", "closing_file": "same_day"}},
        "classes": ["grid"],
        "axes": ["valid_time", "horizontal"],
        "arose": "observed",
        "version": "12",
        "first_day": "2024-01-01",
        "grid": {"crs": "EPSG:4326", "x": [-130, -60], "y": [20, 55], "nx": 8401, "ny": 4201},
    }
    entry.update(changes)
    return entry


SHARED = {
    "value_version": "1",
    "libraries": {
        "numpy": ["2.0"],
        "xarray": ["2026.9.0"],
        "zarr": ["3.1.6"],
        "netcdf4": ["1.7.6"],
        "shapely": ["2.2.0"],
        "rioxarray": ["0.19.0"],
        "rasterio": ["0.19.0"],
        "pandas": ["3.1.2"],
        "pint": ["0.25.3"],
        "geopandas": ["1.2.1"],
        "eccodes": ["2.51.0"],
        "eccodeslib": ["2.50.2.38"],
        "pyproj": ["3.8.0"],
    },
}
UNITS = {"rate": "mm/h", "amount": "mm", "level": "m"}


def _write(tmp_path: Path, document: dict[str, Any], name: str = "options") -> Path:
    document = {"shared": SHARED, "units": UNITS, **document}
    handle, filename = tempfile.mkstemp(prefix=f"{name}-", suffix=".yaml", dir=tmp_path)
    path = Path(filename)
    with os.fdopen(handle, "w", encoding="utf-8") as stream:
        stream.write(yaml.safe_dump(document, sort_keys=False))
    return path


def _load(
    tmp_path: Path,
    decisions: dict[str, Any] | None = None,
    datasets: dict[str, Any] | None = None,
) -> Any:
    return load_registry(_write(tmp_path, {"decisions": decisions or {}, "datasets": datasets or {}}))


def _refused(tmp_path: Path, document: dict[str, Any], match: str) -> None:
    path = _write(tmp_path, document)
    with pytest.raises(RegistryError, match=match):
        load_registry(path)


# The grid of a dataset.


def test_a_dataset_gives_back_crs_edges_and_cell_counts(tmp_path):
    registry = _load(tmp_path, datasets={"radar": _dataset()})
    dataset = registry.datasets["radar"]
    assert dataset.grid == Grid("EPSG:4326", (-130.0, -60.0), (20.0, 55.0), 8401, 4201)
    assert dataset.grid.crs == "EPSG:4326"
    assert dataset.grid.x == (-130.0, -60.0)
    assert dataset.grid.y == (20.0, 55.0)
    assert (dataset.grid.nx, dataset.grid.ny) == (8401, 4201)
    assert dataset.version == "12"
    assert dataset.first_day == date(2024, 1, 1)


@pytest.mark.parametrize(
    "bad_grid",
    [
        {"crs": "EPSG:4326", "x": [-60, -130], "y": [20, 55], "nx": 4, "ny": 4},
        {"crs": "EPSG:4326", "x": [0, 1], "y": [55, 20], "nx": 4, "ny": 4},
        {"crs": "EPSG:4326", "x": [0, 1], "y": [0, 1], "nx": 0, "ny": 4},
        {"crs": "EPSG:4326", "x": [0, 1], "y": [0, 1], "nx": 4, "ny": 0},
        {"crs": "", "x": [0, 1], "y": [0, 1], "nx": 4, "ny": 4},
    ],
    ids=["x_out_of_order", "y_out_of_order", "nx_below_one", "ny_below_one", "no_crs"],
)
def test_a_bad_grid_is_refused_at_loading_naming_the_entry(tmp_path, bad_grid):
    document = {"decisions": {}, "datasets": {"radar": _dataset(grid=bad_grid)}}
    _refused(tmp_path, document, r"datasets\.radar\.grid")


@pytest.mark.parametrize(
    ("args", "match"),
    [
        (("EPSG:4326", (2, 0), (0, 1), 2, 2), "out of order"),
        (("EPSG:4326", (0, 1), (1, 1), 2, 2), "out of order"),
        (("EPSG:4326", (0, 1), (0, 1), 0, 2), "one or more"),
        (("EPSG:4326", (0, 1), (0, 1), 2, -1), "one or more"),
        (("", (0, 1), (0, 1), 2, 2), "coordinate system"),
    ],
)
def test_the_grid_itself_refuses_the_three_bad_facts(args, match):
    with pytest.raises(ConfigurationError, match=match):
        Grid(*args)


# The full domain of a dataset.


def test_a_dataset_with_a_grid_gives_the_rectangle_of_its_outer_edges_exactly(tmp_path):
    registry = _load(tmp_path, datasets={"radar": _dataset()})
    domain = registry.datasets["radar"].full_domain
    assert domain["crs"] == "EPSG:4326"
    assert shape(domain["geometry"]).equals(box(-130, 20, -60, 55))
    assert domain == {
        "crs": "EPSG:4326",
        "geometry": {
            "type": "Polygon",
            "coordinates": [[[-130.0, 20.0], [-60.0, 20.0], [-60.0, 55.0], [-130.0, 55.0], [-130.0, 20.0]]],
        },
    }


def test_a_dataset_with_a_grid_must_not_state_a_full_domain(tmp_path):
    area = {
        "crs": "EPSG:4326",
        "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]},
    }
    document = {"decisions": {}, "datasets": {"radar": _dataset(full_domain=area)}}
    _refused(tmp_path, document, r"datasets\.radar")


def test_a_dataset_without_a_grid_states_its_full_domain(tmp_path):
    area = {
        "crs": "EPSG:4326",
        "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]},
    }
    registry = _load(
        tmp_path,
        datasets={
            "gauges": _dataset(
                quantities={"stage": {"kind": "level", "time": "instant"}},
                classes=["time_series"],
                grid="none",
                full_domain=area,
            )
        },
    )
    dataset = registry.datasets["gauges"]
    assert dataset.grid is None
    assert dataset.full_domain == area
    _refused(
        tmp_path,
        {"decisions": {}, "datasets": {"gauges": _dataset(grid="none")}},
        r"datasets\.gauges",
    )


# The first day and version of a dataset.


@pytest.mark.parametrize("first_day", ["2024-01-01", date(2024, 1, 1)])
def test_a_quoted_and_an_unquoted_first_day_give_the_same_day(tmp_path, first_day):
    registry = _load(tmp_path, datasets={"radar": _dataset(first_day=first_day)})
    assert registry.datasets["radar"].first_day == date(2024, 1, 1)


def test_a_first_day_that_is_no_date_is_refused(tmp_path):
    document = {"decisions": {}, "datasets": {"radar": _dataset(first_day="the first day")}}
    _refused(tmp_path, document, r"datasets\.radar")


def test_a_supported_dataset_without_a_version_is_refused(tmp_path):
    entry = _dataset()
    del entry["version"]
    _refused(tmp_path, {"decisions": {}, "datasets": {"radar": entry}}, r"datasets\.radar")


def test_an_unsupported_dataset_loads_without_the_new_facts(tmp_path):
    registry = _load(
        tmp_path,
        datasets={
            "model": {
                "text": "an entry of a test",
                "state": "enabled_future",
                "quantities": ["rain"],
                "classes": ["grid"],
                "axes": ["valid_time"],
                "arose": "forecast",
            }
        },
    )
    dataset = registry.datasets["model"]
    assert dict(dataset.quantities) == {"rain": Quantity()}
    assert dataset.version is None
    assert dataset.first_day is None
    assert dataset.grid is None
    assert dataset.full_domain is None


# The facts of each quantity of a dataset.


def test_each_quantity_of_a_dataset_gives_its_kind_time_and_closing_file(tmp_path):
    quantities = {
        "rain": {"kind": "rate", "time": "period", "closing_file": "next_day"},
        "stage": {"kind": "level", "time": "instant"},
    }
    registry = _load(tmp_path, datasets={"radar": _dataset(quantities=quantities)})
    facts = registry.datasets["radar"].quantities
    assert facts["rain"] == Quantity("rate", "period", "next_day")
    assert facts["stage"] == Quantity("level", "instant")
    assert isinstance(facts["rain"], Quantity)


@pytest.mark.parametrize(
    ("quantity", "entry"),
    [
        ({"kind": "rate", "time": "period"}, "quantities.rain"),
        ({"time": "period", "closing_file": "same_day"}, "quantities.rain"),
        ({"kind": "drizzle", "time": "period", "closing_file": "same_day"}, "quantities.rain"),
        ({"kind": "amount", "time": "instant"}, "quantities.rain"),
        ({"kind": "level", "time": "instant", "closing_file": "same_day"}, "quantities.rain"),
        ({"kind": "amount", "time": "period", "closing_file": "today"}, "quantities.rain"),
    ],
    ids=["no_closing_file", "no_kind", "unknown_kind", "amount_at_instant", "closing_at_instant", "bad_value"],
)
def test_a_bad_quantity_fact_is_refused_naming_the_dataset_and_quantity(tmp_path, quantity, entry):
    document = {"decisions": {}, "datasets": {"radar": _dataset(quantities={"rain": quantity})}}
    _refused(tmp_path, document, r"datasets\.radar\." + entry.replace(".", r"\."))


def test_two_datasets_read_back_their_closing_file_and_give_their_files(tmp_path):
    period = {"kind": "amount", "time": "period"}
    registry = _load(
        tmp_path,
        datasets={
            "same": _dataset(quantities={"rain": {**period, "closing_file": "same_day"}}),
            "next": _dataset(quantities={"rain": {**period, "closing_file": "next_day"}}),
        },
    )
    assert registry.datasets["same"].quantities["rain"].closing_file == "same_day"
    assert registry.datasets["next"].quantities["rain"].closing_file == "next_day"
    first, last = date(2024, 7, 1), date(2024, 7, 31)
    same = _source_files(registry, "same", "rain", first, last)
    assert same[0] == first and same[-1] == last and len(same) == 31
    following = _source_files(registry, "next", "rain", first, last)
    assert following[0] == first and following[-1] == last + timedelta(days=1)
    assert len(following) == 32


# The margins, result grid and kinds of an option.


@pytest.mark.parametrize("key", ["margins", "result_grid", "kinds"])
def test_a_supported_option_without_a_fact_is_refused(tmp_path, key):
    entry = _option()
    del entry[key]
    _refused(
        tmp_path,
        {"decisions": {"sum": _decision(sum=entry)}, "datasets": {}},
        r"decisions\.sum\.options\.sum",
    )


@pytest.mark.parametrize(
    "result_grid",
    [
        {"input": "input"},
        {"input": "source"},
        {"grid": {"crs": "EPSG:4326", "x": [0, 4], "y": [0, 4], "nx": 2, "ny": 2}},
        "none",
        "unknown",
    ],
    ids=["from_input", "from_source_role", "written_out", "none", "unknown"],
)
def test_a_result_grid_reads_back_as_stated(tmp_path, result_grid):
    margins = (
        {"input": {"cells": 0, "days_before": 0, "days_after": 0}}
        if result_grid != {"input": "source"}
        else {"source": {"cells": 0, "days_before": 0, "days_after": 0}}
    )
    option = _option(
        margins=margins,
        result_grid=result_grid,
        kinds=[
            {
                "accepts": {next(iter(margins)): {"kind": "amount", "time": "period"}},
                "gives": {"kind": "amount", "time": "period"},
            }
        ],
    )
    registry = _load(tmp_path, decisions={"sum": _decision(sum=option)})
    loaded = registry.decisions["sum"].options["sum"]
    if result_grid == "none":
        assert loaded.result_grid == ResultGrid("none")
    elif result_grid == "unknown":
        assert loaded.result_grid == ResultGrid("unknown")
    elif "grid" in result_grid:
        assert loaded.result_grid == ResultGrid("grid", grid=GRID_B)
    else:
        assert loaded.result_grid == ResultGrid("input", role=next(iter(result_grid.values())))


def test_a_result_grid_naming_a_role_outside_margins_is_refused(tmp_path):
    option = _option(result_grid={"input": "elsewhere"})
    document = {"decisions": {"sum": _decision(sum=option)}, "datasets": {}}
    _refused(tmp_path, document, r"result_grid")


def test_result_grid_picks_the_named_role_whichever_input_is_listed_first(tmp_path):
    option = _option(
        margins={
            "left": {"cells": 0, "days_before": 0, "days_after": 0},
            "right": {"cells": 0, "days_before": 0, "days_after": 0},
        },
        result_grid={"input": "right"},
        datum_from="right",
        kinds=[
            {
                "accepts": {
                    "left": {"kind": "amount", "time": "period"},
                    "right": {"kind": "level", "time": "instant"},
                },
                "gives": {"kind": "level", "time": "period"},
            }
        ],
    )
    registry = _load(tmp_path, decisions={"combine": _decision(combine=option)})
    loaded = registry.decisions["combine"].options["combine"]
    first = {"left": [GRID_A], "right": [GRID_B]}
    second = {"right": [GRID_B], "left": [GRID_A]}
    assert _result_grid(loaded, first) == GRID_B
    assert _result_grid(loaded, second) == GRID_B
    assert _result_grid(loaded, {"left": [GRID_A], "right": [GRID_A]}) == GRID_A
    assert _result_grid(loaded, {"left": [GRID_A], "right": [GRID_B, GRID_A]}) == AMBIGUOUS


def test_result_grid_tells_a_known_grid_from_an_absent_one_and_an_ambiguous_one(tmp_path):
    option = _option()
    registry = _load(tmp_path, decisions={"sum": _decision(sum=option)})
    loaded = registry.decisions["sum"].options["sum"]
    assert _result_grid(loaded, {"input": [GRID_A]}) == GRID_A
    assert _result_grid(loaded, {"input": [None]}) is None
    assert _result_grid(loaded, {"input": []}) == UNKNOWN
    assert _result_grid(loaded, {"input": [GRID_A, GRID_B]}) == AMBIGUOUS
    assert _result_grid(loaded, {"input": [GRID_B, GRID_A]}) == AMBIGUOUS


def test_a_margin_of_cells_is_a_different_distance_on_two_grids(tmp_path):
    margin = {"input": {"cells": 1, "days_before": 0, "days_after": 0}}
    option = _option(margins=margin)
    registry = _load(tmp_path, decisions={"sum": _decision(sum=option)})
    loaded = registry.decisions["sum"].options["sum"]
    assert loaded.margins["input"] == Margin(cells=1, days_before=0, days_after=0)
    assert _margin_window(loaded, "input", {"input": [GRID_A]})["distance"] == 1.0
    assert _margin_window(loaded, "input", {"input": [GRID_B]})["distance"] == 2.0


def test_a_margin_naming_a_setting_follows_that_setting(tmp_path):
    option = _option(
        margins={"input": {"cells": "pad", "days_before": 0, "days_after": 0}},
        settings={"pad": {"text": "an entry of a test", "type": "int", "default": 2, "ground": "two cells of context"}},
    )
    registry = _load(tmp_path, decisions={"sum": _decision(sum=option)})
    loaded = registry.decisions["sum"].options["sum"]
    assert loaded.margins["input"].cells == "pad"
    default = resolve("sum", "sum", registry=registry)
    assert default.settings["pad"] == 2
    assert _margin_window(loaded, "input", {"input": [GRID_A]}, default.settings)["distance"] == 2.0
    wider = resolve("sum", "sum", {"pad": 3}, registry=registry)
    assert _margin_window(loaded, "input", {"input": [GRID_A]}, wider.settings)["distance"] == 3.0


def test_days_before_and_days_after_are_read_separately_for_each_role(tmp_path):
    margins = {
        "left": {"cells": 0, "days_before": 2, "days_after": 0},
        "right": {"cells": 0, "days_before": 0, "days_after": 3},
    }
    option = _option(
        margins=margins,
        result_grid={"input": "left"},
        datum_from="left",
        kinds=[
            {
                "accepts": {
                    "left": {"kind": "amount", "time": "period"},
                    "right": {"kind": "level", "time": "instant"},
                },
                "gives": {"kind": "level", "time": "period"},
            }
        ],
    )
    registry = _load(tmp_path, decisions={"combine": _decision(combine=option)})
    loaded = registry.decisions["combine"].options["combine"]
    left = _margin_window(loaded, "left", {"left": [GRID_A], "right": [GRID_B]})
    right = _margin_window(loaded, "right", {"left": [GRID_A], "right": [GRID_B]})
    assert (left["days_before"], left["days_after"]) == (2, 0)
    assert (right["days_before"], right["days_after"]) == (0, 3)


def test_an_input_without_a_grid_takes_zero_cells_and_days_and_refuses_cells(tmp_path):
    empty = _option(margins={"input": {"cells": 0, "days_before": 1, "days_after": 0}})
    with_cells = _option(margins={"input": {"cells": 1, "days_before": 1, "days_after": 0}})
    registry = _load(tmp_path, decisions={"sum": _decision(sum=empty), "gridded": _decision(gridded=with_cells)})
    absent = registry.decisions["sum"].options["sum"]
    window = _margin_window(absent, "input", {"input": [None]})
    assert window["distance"] == 0.0
    assert window["days_before"] == 1
    gridded = registry.decisions["gridded"].options["gridded"]
    with pytest.raises(ValueError, match="known grid"):
        _margin_window(gridded, "input", {"input": [None]})
    with pytest.raises(ValueError, match="known grid"):
        _margin_window(gridded, "input", {"input": [GRID_A, GRID_B]})
    with pytest.raises(ValueError, match="known grid"):
        _margin_window(gridded, "input", {"input": []})
    assert _margin_window(gridded, "input", {"input": [GRID_A, GRID_A]})["distance"] == 1.0


@pytest.mark.parametrize(
    ("margins", "entry"),
    [
        ({"input": {"cells": -1, "days_before": 0, "days_after": 0}}, r"margins\.input\.cells"),
        ({"input": {"cells": 0, "days_before": -1, "days_after": 0}}, r"margins\.input\.days_before"),
        ({"input": {"cells": 0, "days_before": 0, "days_after": -2}}, r"margins\.input\.days_after"),
        ({"input": {"cells": 0, "days_before": 0}}, r"margins\.input"),
        ({"input": {"cells": "missing", "days_before": 0, "days_after": 0}}, r"margins\.input\.cells"),
    ],
    ids=["negative_cells", "negative_before", "negative_after", "missing_after", "undeclared_name"],
)
def test_a_bad_margin_is_refused_at_loading(tmp_path, margins, entry):
    option = _option(margins=margins)
    document = {"decisions": {"sum": _decision(sum=option)}, "datasets": {}}
    _refused(tmp_path, document, entry)


def test_a_margin_naming_a_non_integer_setting_is_refused(tmp_path):
    option = _option(
        margins={"input": {"cells": "name", "days_before": 0, "days_after": 0}},
        settings={"name": {"text": "an entry of a test", "type": "str", "default": "x", "ground": "a label"}},
    )
    document = {"decisions": {"sum": _decision(sum=option)}, "datasets": {}}
    _refused(tmp_path, document, r"margins\.input\.cells")


def test_a_margin_naming_a_setting_with_a_negative_default_is_refused(tmp_path):
    option = _option(
        margins={"input": {"cells": "pad", "days_before": 0, "days_after": 0}},
        settings={"pad": {"text": "an entry of a test", "type": "int", "default": -1, "ground": "wrong on purpose"}},
    )
    document = {"decisions": {"sum": _decision(sum=option)}, "datasets": {}}
    _refused(tmp_path, document, r"margins\.input\.cells")


def test_resolve_refuses_a_negative_value_for_a_setting_a_margin_names(tmp_path):
    option = _option(
        margins={"input": {"cells": 0, "days_before": "pad", "days_after": 0}},
        settings={"pad": {"text": "an entry of a test", "type": "int", "default": 1, "ground": "one day of context"}},
        kinds=[
            {
                "accepts": {"input": {"kind": "amount", "time": "period"}},
                "gives": {"kind": "amount", "time": "period"},
            }
        ],
    )
    registry = _load(tmp_path, decisions={"sum": _decision(sum=option)})
    assert resolve("sum", "sum", {"pad": 0}, registry=registry).settings["pad"] == 0
    with pytest.raises(OptionRefused) as refused:
        resolve("sum", "sum", {"pad": -1}, registry=registry)
    assert refused.value.value == -1
    assert refused.value.decision == "sum"


# A whole-period margin.


@pytest.mark.parametrize(
    ("period", "day", "expected"),
    [
        ("P1M", date(2024, 7, 15), (date(2024, 7, 1), date(2024, 7, 31))),
        ("P1Y", date(2024, 7, 15), (date(2024, 1, 1), date(2024, 12, 31))),
        ("P1M", date(2024, 2, 10), (date(2024, 2, 1), date(2024, 2, 29))),
    ],
)
def test_a_whole_period_margin_reads_back_and_widens_a_day(tmp_path, period, day, expected):
    option = _option(
        margins={"input": {"cells": 0, "whole_period": period}},
        kinds=[
            {
                "accepts": {"input": {"kind": "amount", "time": "period"}},
                "gives": {"kind": "amount", "time": "period"},
            }
        ],
    )
    registry = _load(tmp_path, decisions={"sum": _decision(sum=option)})
    loaded = registry.decisions["sum"].options["sum"]
    assert loaded.margins["input"] == Margin(cells=0, whole_period=period)
    assert _period_days(loaded, "input", {}, day) == expected


@pytest.mark.parametrize(
    ("value", "day", "expected"),
    [
        ("P1M", date(2024, 7, 15), (date(2024, 7, 1), date(2024, 7, 31))),
        ("P1Y", date(2024, 7, 15), (date(2024, 1, 1), date(2024, 12, 31))),
        ("PT1H", date(2024, 7, 15), (date(2024, 7, 15), date(2024, 7, 15))),
        ("P1D", date(2024, 7, 15), (date(2024, 7, 15), date(2024, 7, 15))),
    ],
)
def test_a_whole_period_margin_naming_a_time_step_setting_follows_it(tmp_path, value, day, expected):
    option = _option(
        margins={"input": {"cells": 0, "whole_period": "step"}},
        settings={
            "step": {
                "text": "an entry of a test",
                "type": "str",
                "contested": {"values": ["P1M", "P1Y", "PT1H", "P1D"]},
            }
        },
    )
    registry = _load(tmp_path, decisions={"sum": _decision(sum=option)})
    loaded = registry.decisions["sum"].options["sum"]
    step = resolve("sum", "sum", {"step": value}, registry=registry)
    assert _period_days(loaded, "input", step.settings, day) == expected


@pytest.mark.parametrize(
    ("margins", "entry"),
    [
        ({"input": {"cells": 0, "whole_period": "P1M", "days_before": 0, "days_after": 0}}, r"margins\.input"),
        ({"input": {"cells": 0}}, r"margins\.input"),
        ({"input": {"cells": 0, "whole_period": "P3M"}}, r"margins\.input\.whole_period"),
        ({"input": {"cells": 0, "whole_period": "missing"}}, r"margins\.input\.whole_period"),
    ],
    ids=["with_days", "neither", "bad_period", "undeclared_name"],
)
def test_a_bad_whole_period_margin_is_refused_at_loading(tmp_path, margins, entry):
    option = _option(margins=margins)
    document = {"decisions": {"sum": _decision(sum=option)}, "datasets": {}}
    _refused(tmp_path, document, entry)


def test_a_whole_period_margin_naming_a_non_text_setting_is_refused(tmp_path):
    option = _option(
        margins={"input": {"cells": 0, "whole_period": "step"}},
        settings={"step": {"text": "an entry of a test", "type": "int", "default": 1, "ground": "a count"}},
    )
    document = {"decisions": {"sum": _decision(sum=option)}, "datasets": {}}
    _refused(tmp_path, document, r"margins\.input\.whole_period")


def test_two_input_roles_may_have_different_margins(tmp_path):
    margins = {
        "left": {"cells": 0, "whole_period": "P1M"},
        "right": {"cells": 0, "days_before": 1, "days_after": 2},
    }
    option = _option(
        margins=margins,
        result_grid={"input": "left"},
        datum_from="left",
        kinds=[
            {
                "accepts": {
                    "left": {"kind": "amount", "time": "period"},
                    "right": {"kind": "level", "time": "instant"},
                },
                "gives": {"kind": "level", "time": "period"},
            }
        ],
    )
    registry = _load(tmp_path, decisions={"combine": _decision(combine=option)})
    loaded = registry.decisions["combine"].options["combine"]
    assert loaded.margins["left"] == Margin(cells=0, whole_period="P1M")
    assert loaded.margins["right"] == Margin(cells=0, days_before=1, days_after=2)


# The kinds of quantity an option accepts and gives.


def _kinds_document() -> dict[str, Any]:
    period = {"kind": "amount", "time": "period"}
    instant_level = {"kind": "level", "time": "instant"}
    period_level = {"kind": "level", "time": "period"}
    options = {
        "sum": _option(kinds=[{"accepts": {"input": {"kind": "rate", "time": "period"}}, "gives": period}]),
        "mean": _option(
            datum_from="input",
            kinds=[
                {"accepts": {"input": period}, "gives": {"kind": "rate", "time": "period"}},
                {"accepts": {"input": instant_level}, "gives": period_level},
                {"accepts": {"input": period_level}, "gives": period_level},
            ],
        ),
        "subtract": _option(
            margins={
                "left": {"cells": 0, "days_before": 0, "days_after": 0},
                "right": {"cells": 0, "days_before": 0, "days_after": 0},
            },
            result_grid={"input": "left"},
            datum_from="left",
            kinds=[
                {
                    "accepts": {"left": instant_level, "right": instant_level},
                    "gives": period_level,
                },
                {
                    "accepts": {"left": period, "right": period},
                    "gives": period,
                },
            ],
        ),
    }
    return {"decisions": {"reducer": _decision(**options)}, "datasets": {}}


def _kinds_registry(tmp_path: Path) -> Any:
    return load_registry(_write(tmp_path, _kinds_document()))


def test_sum_gives_an_amount_for_a_rate_and_refuses_a_level(tmp_path):
    registry = _kinds_registry(tmp_path)
    assert follow_kind("reducer", "sum", {"input": {"kind": "rate", "time": "period"}}, registry=registry) == Kind(
        "amount", "period"
    )
    with pytest.raises(OptionRefused) as refused:
        follow_kind("reducer", "sum", {"input": {"kind": "level", "time": "instant"}}, registry=registry)
    message = str(refused.value)
    assert "sum" in message and "level" in message and "instant" in message


def test_mean_carries_the_instant_or_period_of_its_result(tmp_path):
    registry = _kinds_registry(tmp_path)
    assert follow_kind("reducer", "mean", {"input": {"kind": "amount", "time": "period"}}, registry=registry) == Kind(
        "rate", "period"
    )
    assert follow_kind("reducer", "mean", {"input": {"kind": "level", "time": "instant"}}, registry=registry) == Kind(
        "level", "period"
    )
    assert follow_kind("reducer", "mean", {"input": Kind("level", "period")}, registry=registry) == Kind(
        "level", "period"
    )
    with pytest.raises(OptionRefused) as refused:
        follow_kind("reducer", "mean", {"input": {"kind": "rate", "time": "instant"}}, registry=registry)
    assert "mean" in str(refused.value) and "rate" in str(refused.value) and "instant" in str(refused.value)


def test_a_two_role_option_accepts_only_the_pairs_its_rows_list(tmp_path):
    registry = _kinds_registry(tmp_path)
    level = {"kind": "level", "time": "instant"}
    amount = {"kind": "amount", "time": "period"}
    assert follow_kind("reducer", "subtract", {"left": level, "right": level}, registry=registry) == Kind(
        "level", "period"
    )
    assert follow_kind("reducer", "subtract", {"left": amount, "right": amount}, registry=registry) == Kind(
        "amount", "period"
    )
    with pytest.raises(OptionRefused) as refused:
        follow_kind("reducer", "subtract", {"left": amount, "right": level}, registry=registry)
    assert "subtract" in str(refused.value) and "amount" in str(refused.value)
    with pytest.raises(OptionRefused):
        follow_kind("reducer", "subtract", {"left": [level, amount], "right": level}, registry=registry)


def test_follow_kind_follows_a_chain_of_three_and_a_new_option(tmp_path):
    registry = _kinds_registry(tmp_path)
    fact = {"input": {"kind": "level", "time": "instant"}}
    first = follow_kind("reducer", "mean", fact, registry=registry)
    second = follow_kind("reducer", "mean", {"input": first}, registry=registry)
    third = follow_kind("reducer", "mean", {"input": second}, registry=registry)
    assert (first, second, third) == (Kind("level", "period"), Kind("level", "period"), Kind("level", "period"))

    document = _kinds_document()
    document["decisions"]["reducer"]["options"]["added"] = _option(
        datum_from="input",
        kinds=[
            {"accepts": {"input": {"kind": "level", "time": "period"}}, "gives": {"kind": "level", "time": "period"}}
        ],
    )
    added = load_registry(_write(tmp_path, document, "added"))
    assert follow_kind("reducer", "added", {"input": third}, registry=added) == Kind("level", "period")


def test_follow_kind_maps_the_source_role_to_the_input_entry(tmp_path):
    option = _option()
    registry = _load(tmp_path, decisions={"sum": _decision(sum=option)})
    expected = Kind("amount", "period")
    assert follow_kind("sum", "sum", {"input": {"kind": "amount", "time": "period"}}, registry=registry) == expected
    assert follow_kind("sum", "sum", {"source": {"kind": "amount", "time": "period"}}, registry=registry) == expected


@pytest.mark.parametrize(
    ("kinds", "match"),
    [
        ("not a list", "kinds"),
        ([], "kinds"),
        (
            [
                {
                    "accepts": {"input": {"kind": "amount", "time": "period"}},
                    "gives": {"kind": "amount", "time": "period"},
                },
                {
                    "accepts": {"input": {"kind": "amount", "time": "period"}},
                    "gives": {"kind": "rate", "time": "period"},
                },
            ],
            "same facts",
        ),
        (
            [
                {
                    "accepts": {"other": {"kind": "amount", "time": "period"}},
                    "gives": {"kind": "amount", "time": "period"},
                }
            ],
            "roles",
        ),
        (
            [
                {
                    "accepts": {
                        "input": {"kind": "amount", "time": "period"},
                        "other": {"kind": "amount", "time": "period"},
                    },
                    "gives": {"kind": "amount", "time": "period"},
                }
            ],
            "roles",
        ),
        (
            [
                {
                    "accepts": {"input": {"kind": "amount", "time": "instant"}},
                    "gives": {"kind": "amount", "time": "period"},
                }
            ],
            "instant",
        ),
    ],
    ids=["not_list", "empty", "duplicate_rows", "row_role_missing", "row_role_extra", "amount_at_instant"],
)
def test_bad_option_kinds_are_refused_at_loading(tmp_path, kinds, match):
    option = _option(kinds=kinds)
    document = {"decisions": {"sum": _decision(sum=option)}, "datasets": {}}
    _refused(tmp_path, document, match)


# Days read, widening from the last step to the first.


def _days_registry(tmp_path: Path) -> Any:
    options = {
        "one_side": _option(
            margins={"input": {"cells": 0, "days_before": 1, "days_after": 2}},
            kinds=[
                {
                    "accepts": {"input": {"kind": "amount", "time": "period"}},
                    "gives": {"kind": "amount", "time": "period"},
                }
            ],
        ),
        "month": _option(
            margins={"input": {"cells": 0, "whole_period": "P1M"}},
            kinds=[
                {
                    "accepts": {"input": {"kind": "amount", "time": "period"}},
                    "gives": {"kind": "amount", "time": "period"},
                }
            ],
        ),
    }
    return load_registry(_write(tmp_path, {"decisions": {"reducer": _decision(**options)}, "datasets": {}}))


def test_days_read_widens_a_span_by_the_margin_of_a_step(tmp_path):
    registry = _days_registry(tmp_path)
    step = resolve("reducer", "one_side", registry=registry)
    first, last = days_read([step], (date(2024, 7, 10), date(2024, 7, 20)), registry=registry)
    assert (first, last) == (date(2024, 7, 9), date(2024, 7, 22))


def test_days_read_widens_from_the_last_step_to_the_first(tmp_path):
    registry = _days_registry(tmp_path)
    first_step = resolve("reducer", "one_side", registry=registry)
    second_step = resolve("reducer", "one_side", registry=registry)
    first, last = days_read([first_step, second_step], (date(2024, 7, 10), date(2024, 7, 20)), registry=registry)
    assert (first, last) == (date(2024, 7, 8), date(2024, 7, 24))


def test_days_read_applies_a_whole_period_margin(tmp_path):
    registry = _days_registry(tmp_path)
    step = resolve("reducer", "month", registry=registry)
    first, last = days_read([step], (date(2024, 7, 15), date(2024, 7, 15)), registry=registry)
    assert (first, last) == (date(2024, 7, 1), date(2024, 7, 31))


# The shipped registry.


def test_the_shipped_delivery_options_state_their_facts():
    registry = load_registry()
    supported = [
        (name, option)
        for name, decision in registry.decisions.items()
        for option in decision.options.values()
        if option.state == "supported" and decision.owner == "delivery"
    ]
    assert len(supported) == 9
    periods = {Kind("rate", "period"), Kind("amount", "period"), Kind("level", "period")}
    for name, option in supported:
        assert option.gives == "product"
        assert option.value_version == "1"
        assert option.datum_from == "input"
        assert option.margins == {"input": Margin(cells=0, days_before=0, days_after=0)}
        assert option.result_grid == ResultGrid("input", role="input")
        gives = [row.gives for row in option.kinds]
        # Only an interval has an end to move a stamp from.
        instants = set() if name == "delivery_stamps" else {Kind("rate", "instant"), Kind("level", "instant")}
        assert len(gives) == len(set(gives))
        assert set(gives) == periods | instants


def test_the_shipped_resampling_options_state_the_days_they_read():
    registry = load_registry()

    def read(decision: str, option: str, **settings: Any) -> tuple[date, date]:
        step = resolve(decision, option, settings, registry=registry)
        return days_read([step], (date(2026, 1, 2), date(2026, 1, 2)), registry=registry)

    one_day = (date(2026, 1, 2), date(2026, 1, 2))
    assert read("instant_rate_period", "from_stamp") == one_day
    assert read("instant_rate_period", "to_stamp") == (date(2026, 1, 2), date(2026, 1, 3))
    assert read("temporal_reducer", "sum", timestep="P1D", smallest_share=1) == one_day
