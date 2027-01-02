# Change the time step
<!-- passage: change-the-time-step
system: resampling
needs: [query, product]
relies: [file:src/hydro_fetch/resampling/aggregate.py, option:temporal_reducer.sum,
  option:temporal_reducer.mean, option:temporal_reducer.max, option:temporal_reducer.min,
  option:temporal_reducer.instantaneous, option:instant_rate_period.from_stamp,
  option:instant_rate_period.to_stamp]
-->

`hydro_fetch.resampling.aggregate.aggregate` makes a product with longer or shorter periods, up to
months and years, from other products, with the steps that a [resolved request](../projects.md#the-command)
gives. The example reads `request.json`, a saved request whose entry `daily` adds hourly rain up to days,
and `hourly_rain.nc`, a product with made-up values. This page offers both for download.

<!-- output: hidden -->
```python
from datetime import date

from hydro_fetch.product.emit import RunContext
from hydro_fetch.query.request import read_request
from hydro_fetch.resampling.aggregate import aggregate

# Two texts of your choice that name the code that runs and its settings; the record keeps both.
run = RunContext("my-script-1", "my-settings-1")

request = read_request("request.json")
parents = ["hourly_rain.nc"]  # the paths of the products to read, in the order of time
days = request.document["products"]["entries"]["daily"]["days"]["covered"]
aggregate(
    parents,
    request.steps("daily"),
    "daily.nc",
    format="netcdf",
    days=[date.fromisoformat(day) for day in days],
    requested_extent=request.requested_extent("daily", "interval_start"),
    lost_days=request.lost_days("daily"),
    run_context=run,
    memory=8000,  # megabytes
)
```

The current options of the decision `temporal_reducer` are `sum`, `mean`, `max`, `min` and
`instantaneous`, and a step names one:

```yaml
timestep: P1D
steps:
  - {decision: temporal_reducer, option: sum, settings: {timestep: P1D, smallest_share: 0.9}}
```

`timestep` is `PT2M`, `PT5M`, `PT15M`, `PT1H`, `P1D`, `P1M` or `P1Y`, and the last step of an entry
that states a `timestep` must state the entry's own. Periods count from 00:00 UTC. Each new value states in `{variable}_time_share` the share of its
period that was measured. `smallest_share` is the smallest share you accept, from 0 to 1: below it,
or where nothing was measured, the value is missing. Nothing is scaled up.

| Option | Rate | Amount | Level | Result |
| --- | --- | --- | --- | --- |
| `sum` | each times the time measured | added up | refused | amount |
| `mean` | weighted by time | total divided by the time measured | mean | rate, or level |
| `max`, `min` | largest or smallest | refused | largest or smallest | rate, or level |
| `instantaneous` | refused | refused | the reading at the start of each period | level at an instant |

`max` of a partly measured period may be too low and `min` too high.

A value that the border of a new period cuts is divided only when its own period was fully measured.
A rate at an instant first needs a period, by the decision `instant_rate_period`: `from_stamp` (each
reading holds for one time step from its stamp) or `to_stamp` (for the one time step before it,
which reads one day more).

## Months and years
<!-- passage: months-and-years
system: resampling
needs: [query, product]
relies: [file:src/hydro_fetch/resampling/aggregate.py, file:src/hydro_fetch/resampling/calendar.py,
  project-file:lost_days]
-->

A value of `P1M` or `P1Y` is stamped at the start of its month or year and is made from all of its
days. A request for 15 July reads all of July and gives the value of July; the record keeps the days
asked for and states the span covered. No value is made before every file that holds a period of the
month or year is published. A month or year can be the product of a step from hours or days, and
months can be the input of a further step to years.

A source that never publishes a day would hold back its month and year. The project file can list
such days as accepted as lost, each with its dataset:

```yaml
lost_days:
  - {dataset: radar, day: 2024-07-12}
```

A listed day is not waited for. Periods that begin on it count as not measured, also when the source
publishes it later, until it is taken off the list; `smallest_share` then decides whether the month
has a value. A stored product serves a request only if both list the same days for the periods asked
for.

## Another grid and time axis
<!-- passage: another-grid-and-time-axis
system: resampling
needs: [product]
relies: [file:src/hydro_fetch/resampling/align.py, option:spatial_method.average,
  option:spatial_method.nearest, option:spatial_method.bilinear, option:time_axis.within_period]
-->

`hydro_fetch.resampling.align.align` puts one variable on the time axis, and on the grid, of a second
product, for example to compare the two. It writes nothing, and its values are computed when you
read them, except with [`average_one_area`](#the-rules-of-the-earlier-scripts).

The variable is a `hydro_fetch.resampling.share.Sampled`: an xarray array whose first dimension is
`time`, its shares of time and of area (`None` where every value is fully measured), the kind, unit,
time step and time stamp position of its values, and its grid. The second product is an `Axis`: its
grid, time stamps, time step and time stamp position. A grid is a `hydro_fetch.product.grid.Grid`,
which holds the coordinate system, the outer edges in x and in y, and the count of cells along each.

In this example `rain` holds rates in mm/h every two minutes, with the dimensions `time`, `y` and `x`
and the cell centers of `fine` as coordinates, and `hours` holds the time stamps of the wanted hours. The
example makes both with made-up values:

```python
import numpy as np
import xarray as xr

from hydro_fetch.product.grid import Grid
from hydro_fetch.product.options import resolve
from hydro_fetch.resampling.align import Axis, align
from hydro_fetch.resampling.share import Sampled

fine = Grid("EPSG:4326", (-76.5, -76.0), (36.5, 37.0), 50, 50)
coarse = Grid("EPSG:4326", (-76.5, -76.0), (36.5, 37.0), 5, 5)
hours = np.array(["2026-01-01T00:00"], dtype="datetime64[ns]")
centers = (np.arange(50) + 0.5) * 0.01
rain = xr.DataArray(
    np.full((30, 50, 50), 2.0),
    coords={"time": hours[0] + np.arange(30) * np.timedelta64(2, "m"), "y": 37.0 - centers, "x": -76.5 + centers},
    dims=("time", "y", "x"),
)
out = align(
    Sampled(rain, None, None, "rate", "mm/h", "PT2M", "interval_start", grid=fine),
    Axis(coarse, hours, "PT1H", "interval_start"),
    method=resolve("spatial_method", "average", {"smallest_share": 0.9}),
    reducer=resolve("temporal_reducer", "sum", {"timestep": "PT1H", "smallest_share": 0.9}),
)
hourly = out.values.compute()  # the amount of each hour on the coarse grid, in mm
```

The `method` is a step of the decision `spatial_method`, needed when the grids differ. Both grids
have the same coordinate system.

| Option | Value of a target cell |
| --- | --- |
| `average` | the mean of the input cells, weighted by the area they share with it |
| `nearest` | the input cell under its center |
| `bilinear` | interpolated between the input cells around its center |

A target cell gets a value only when the share of its area that was measured reaches
`smallest_share`. `nearest` and `bilinear` also give none where the input cell under its center has
no value. `bilinear` refuses target cells that are too wide for its setting `margin_cells`.

The `reducer` is a step of `temporal_reducer`, as above, and is needed when a wanted period takes
from several values; `sum_scaled_up`, which takes no `smallest_share`, is refused. Where each wanted
period lies in one period of the variable, leave the reducer out and give `smallest_share` to `align` itself. The option `within_period` of the decision
`time_axis` then gives each wanted period that value: a rate keeps its value, and an amount is
divided in proportion to the time. A level over a period is not held over a shorter one: that is
refused.

## The rules of the earlier scripts
<!-- passage: the-rules-of-the-earlier-scripts
system: resampling
needs: [product]
relies: [file:src/hydro_fetch/resampling/legacy.py, option:temporal_reducer.sum_scaled_up,
  option:instant_rate_period.fill_forward, option:instant_rate_period.fill_backward,
  option:spatial_method.average_one_area]
-->

Four options keep the rules of the scripts that came before the package, for work that has to give
the same values as those did. They apply no `smallest_share`, so a value can rest on very little
data.

| Decision | Option | What it does |
| --- | --- | --- |
| `temporal_reducer` | `sum_scaled_up` | takes the mean of what is there times the full length of the period; every fourth year has 366 days |
| `instant_rate_period` | `fill_forward` | carries each reading minute by minute to the next stamp, over a gap of any length, and the last one to the end of the days; a missing reading takes the one before it |
| `instant_rate_period` | `fill_backward` | carries each reading backward in the same way, as far as the first stamp; a missing reading stays missing, and the minutes then count as beginning at their stamp |
| `spatial_method` | `average_one_area` | averages in one call over the whole area, as soon as you call it; a cell that the library marks as without data is 0 |

Use `sum`, `from_stamp`, `to_stamp` and `average` unless you need those earlier values. Next,
[reduce a grid to gauges and areas](reduce-to-features.md).
