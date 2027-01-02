# Reduce to gauges and areas
<!-- passage: reduce-to-gauges-and-areas
system: reduction
needs: [query, product]
relies: [function:hydro_fetch.reduction.reduce.reduce, script:src/hydro_fetch/query/request.py]
-->

`hydro_fetch.reduction.reduce.reduce` makes one product with a series for each gauge, catchment or
watershed of your file from gridded products of a run of whole days. A project asks for it in an
entry that starts from a grid:

```yaml
watershed:
  quantity: rainfall
  input: rain          # the entry that holds the grid
  class: area_series   # time_series for points
  timestep: PT1H
  features: {file: basins.geojson, name_column: name, named_by: my model}
  steps:
    - {decision: cell_to_feature, option: area_mean, settings: {smallest_share: 0.9}}
```

The saved [request](../projects.md#the-command) gives what the function takes, apart from the
gridded products themselves. The example reads `watershed_request.json`, a saved request with the entry
`watershed` above and one area, and `basin_rain.nc`, two days of hourly rain of `aorc` with made-up values.
Both files can be downloaded from this page.

<!-- output: hidden -->
```python
from datetime import date

from hydro_fetch.product.emit import RunContext
from hydro_fetch.product.options import load_registry
from hydro_fetch.query.request import read_request
from hydro_fetch.reduction.reduce import reduce

# Two texts of your choice that name the code that runs and its settings; the record keeps both.
run = RunContext("my-script-1", "my-settings-1")

request = read_request("watershed_request.json")
parents = ["basin_rain.nc"]  # the paths of the gridded products of those days
days = request.document["products"]["entries"]["watershed"]["days"]["covered"]
reduce(
    parents,
    request.steps("watershed")[0],
    request.features("watershed"),
    load_registry().datasets["aorc"].grid,  # the grid of the dataset the products come from
    "watershed.nc",
    format="netcdf",
    days=[date.fromisoformat(day) for day in days],
    requested_extent=request.requested_extent("watershed", "interval_end"),
    lost_days=request.lost_days("watershed"),
    run_context=run,
    memory=8000,  # megabytes
)
```

## The two ways
<!-- passage: the-two-ways
system: reduction
needs: [query, product]
relies: [option:cell_to_feature.one_cell, option:cell_to_feature.area_mean,
  option:cell_to_feature.legacy_nearest_cell, option:cell_to_feature.legacy_cell_mean,
  file:src/hydro_fetch/reduction/apply.py, file:src/hydro_fetch/reduction/legacy.py]
-->

| Option | Features | Value |
| --- | --- | --- |
| `one_cell` | points and areas | that of the cell that holds the point, or the centre of the area |
| `area_mean` | areas | the mean of the cells, each weighted by the ground it shares with the area |

Each states `smallest_share`, from 0 to 1, with no default. Nothing is scaled up or filled in. A
value is missing when less than that share of the feature was measured, and when nothing was; with
`one_cell`, that is the share of the cell it takes. Ground beyond the edge of the grid and cells
without a value count as not measured. A cell that was itself measured only in part counts with that
part where it lies wholly inside the feature. Where the feature cuts a cell, the cell counts only if
all of its area was measured and, for values that were brought to their grid from another one, all of
its time too.

Two further options keep the rules of an older script, to make its values again. `legacy_nearest_cell`
takes the cell whose center is nearest to the center of the shape in the map projection `projection`,
`EPSG:2284` unless you state another. `legacy_cell_mean` takes those cells for all areas of the file,
counts each once and gives every area their mean, without the cells that have no value; with a mark on
the grid, it stops at a time at which these cells differ in it or only some of them have a value. Both
need `through`: `none`, or a dataset on whose grid the nearest cell is found first. The run is then
refused when two different cells of that grid lead to one cell. Neither has a `smallest_share`. Use
the two ways above for new products.

## What the product holds
<!-- passage: what-the-product-holds
system: reduction
needs: [query, product]
relies: [function:hydro_fetch.reduction.reduce.reduce, file:src/hydro_fetch/reduction/apply.py]
-->

Each variable stands beside `{variable}_area_share` and `{variable}_time_share`, which say how much of
the feature's ground and of the time was measured. `feature` holds
the names in the order of your file. A feature also has its point as `longitude` and `latitude`, and an
area its ground in square metres as `feature_area`. The map is in the coordinates `map_feature`,
`map_x`, `map_y`, `map_weight` and `map_cell_inside`: which cells each feature uses, by the centre of
the cell, and how much each one counts. With the gridded products it gives every value again.

A mark on the grid, such as a flag that says how a value was made, is carried with `one_cell` and
with the two older rules. With `area_mean` it becomes the share of the measured ground that has each
value, `{mark}_{meaning}_share`, named from its attributes `flag_values` and `flag_meanings`, or
`{mark}_share` for a true-or-false mark. A mark that holds for whole times, with no cells, is carried
as it is.

Every time of the days stands on the time axis. A day listed as lost and a time without a reading are
missing. Faulty features are refused with one message that names all of them. Also refused, before a
value is read, are products that lack a needed cell, that repeat a day or leave out one that is not
listed as lost, or that were not made alike. Next, [deliver a product](deliver.md).
