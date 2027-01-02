# Deliver a product
<!-- passage: deliver-a-product
system: delivery
needs: [product]
relies: [
  function:hydro_fetch.delivery.deliver.deliver, form:swmm_time_series, form:csv, form:json, form:shapefile,
  option:delivery_form.registered, option:delivery_units.linear, option:delivery_clock.zone,
  option:delivery_names.shorten, option:delivery_missing_inside.interpolate,
  option:delivery_missing_inside.dry, option:delivery_missing_ends.hold, option:delivery_missing_ends.dry]
-->

`hydro_fetch.delivery.deliver` writes one product in the form that a model or another program, here
called the consumer, reads. The examples read `sewells_point.nc`, a product of water levels, and
`rain_at_gages.nc`, a product of rainfall. Both hold made-up values, and this page offers them for download.

<!-- output: hidden -->
```python
from hydro_fetch.delivery.deliver import deliver
from hydro_fetch.product.emit import RunContext

# Two texts of your choice that name the code that runs and its settings; the record keeps both.
run = RunContext("my-script-1", "my-settings-1")

# The request: what the consumer needs.
settings = {
    "units": "ft",
    "clock": "-05:00",
    "run_period": ["2024-01-01 00:00", "2024-01-08 00:00"],
    "use": "water_level",
    "vertical_datum": "NAVD88",
    "missing_inside": "interpolate",
    "missing_ends": "hold",
}

deliver("sewells_point.nc", "swmm_time_series", "out/sewells_point", settings, run_context=run)
```

The call writes the directory `out/sewells_point` with one file for each variable and feature, named
`{variable}@{feature}.dat`. A feature is one place that the product has a series for, such as a
station or a rain gage. Rainfall of a product that states which grid cells each feature uses, its
map, can have fewer files: features with the same cells, the same weights, the same cells lying wholly in
them and exactly the same values share one file, named after the first of them. The header of the
file lists them under `features`, and the table `features.csv` in the directory names the file of
each feature, in the columns `variable`, `feature` and `file`. In the model, give each rain gage
or catchment the file that the table names for it. Beside the directory stands `out/sewells_point.provenance.json`, the record
of the delivery: the source product, the form, the request, and each change made for the consumer
with its settings. Each change is a [step](open-a-product.md#how-it-was-made). The first,
`delivery_form`, holds the request, with the run period in UTC and the version of each option used.
A target that exists is refused, and the source product is not changed.

`units` and `clock` are required in every form and have no default: they are the consumer model's,
not the product's. SWMM takes a water level in `m` or `ft`. `csv`, `json` and `shapefile` take any
unit that the product's unit converts to by a factor, such as `mm` or `in`; a unit with its own zero
point, such as degrees Celsius, is refused. `clock` is a zone name such as `America/New_York` or
`UTC`, or an offset such as `-05:00`. A form whose rows carry no UTC offset accepts only a clock that
keeps one offset over the delivery and the run period; a clock whose offset changes, including one
that changes and returns between two stamps, is refused. `run_period` is the start and end of the
model run: two times on that clock without an offset, as the model reads them; the record holds them
in UTC.

`csv`, `json` and `shapefile` require no other key. For `swmm_time_series` the request also gives
`use`, `water_level` or `rainfall`, and `run_period`, and for a water level `vertical_datum`. That is
the model's datum, which must equal the datum of the product, the entry `datum` of
[its record](open-a-product.md#what-the-record-says); a product on another datum or with none is
refused.

SWMM supplies values of its own where a series has none, so this form accepts two keys that say how
to fill missing values, each by a treatment. `missing_inside` is for gaps between the first and the
last reading: `interpolate` draws a straight line across a gap, and `dry` writes zero.
`missing_ends` is for the times of the run before the first reading or after the last: `hold`
repeats the nearest reading, and `dry` writes zero. `dry` is refused for a water level, where zero is
a real elevation, and `hold` for rainfall. A gap or a product shorter than the run is refused until a
treatment covers it. The record has a step for a treatment only where it changed something, and lists
the affected times in UTC as pairs. A reading that is still missing stops the delivery and names the
variable, the feature, the times and the key to set. A form that can show a missing reading, such as
CSV, needs neither a run period nor a treatment.

Any key left out or unknown is refused, and so is a format that is not a delivery form (a container
format such as `netcdf` reads products; it does not deliver them). `DeliveryError` names the
refusal and nothing is left on disk.

The delivery forms are `swmm_time_series`, `csv`, `json` and `shapefile`. A shapefile is refused for a
product without the coordinates `longitude` and `latitude`. It limits a name to 10 bytes, so a delivery
in that form shortens the longer names of variables and other coordinates. A variable keeps at most
8 bytes, as does a share, because the column with its exact text takes the same name followed by
`_t`, and names that
would collide are numbered. The step `delivery_names` of the record says which short name stands for
which full one. The other forms keep names whole.

A delivery takes a product of areas as it takes one of points, and keeps the class of the product.
A variable of the kind `none`, such as the share of an area that was measured, is no value to convert
or to fill: `csv`, `json` and `shapefile` write it in a column beside the values, and a SWMM file
holds the values alone. These three forms write every feature.

SWMM has no marker for a missing value and raises a level below the outfall's invert to the invert
without a message. Each delivered `.dat` file therefore states the lowest value in it, and the
model's outfall invert must not lie above that value.

## Rainfall for a SWMM rain gage
<!-- passage: rainfall-for-a-rain-gage
system: delivery
needs: [product]
relies: [function:hydro_fetch.delivery.deliver.deliver, form:swmm_time_series, option:delivery_stamps.interval_start]
-->

<!-- output: hidden -->
```python
deliver(
    "rain_at_gages.nc",
    "swmm_time_series",
    "out/rain",
    {
        "units": "in/h",
        "clock": "-05:00",
        "run_period": ["2024-01-01 00:00", "2024-01-08 00:00"],
        "use": "rainfall",
        "missing_inside": "dry",
        "missing_ends": "dry",
    },
    run_context=run,
)
```

`rain_at_gages.nc` is a `time_series` product of rainfall with one feature for each gage. A rate is
delivered in `in/h` or `mm/h` and an amount in `in` or `mm`. Every dry step is a row with
the value zero. SWMM cannot read the settings of the rain gage from the file, so the header of each
file states them under `SWMM rain gage`: enter the rainfall type, the recording interval and a flow
unit of the stated unit system in the model, with the file as its time series.

SWMM applies a value from its stamp for one recording interval. Stamps that mark the end of an
interval are therefore moved to its start, which the record states as the step `delivery_stamps`,
and the last row covers one interval after its stamp. A product is refused when its stamps mark
moments and no intervals (`instantaneous`): give its rates a period first, as
[Change the time step](change-time-step.md) says. A negative value is refused too, because rain cannot be negative.

SWMM can be one second off. It looks up the rate one second ahead of its clock, so in a model with
time steps of one second each rate begins one second early. For some start and end times it also ends
the run one second early, whatever the time steps. A rate inside the run still lasts its whole
interval, but up to one second of rain can be missing or added at each end of the run. An interval
shorter than one minute is refused for that reason.

## Asking whether a delivery still fits
<!-- passage: whether-a-delivery-still-fits
system: delivery
needs: [product]
relies: [function:hydro_fetch.delivery.deliver.misfits, script:scripts/check_value_versions.py]
-->

`misfits` takes the arguments of `deliver`, without the run, and says why the delivery at the target
no longer fits them:

```python
from hydro_fetch.delivery.deliver import misfits

# `settings` is the request of the delivery above.
reasons = misfits("sewells_point.nc", "swmm_time_series", "out/sewells_point", settings)
if reasons:
    ...  # deliver again
```

It gives no reason when the record beside the delivery names the same product, form, settings and
product class, and each option the delivery used still has the `value_version` that the record
states for it. That label changes when the code of the option comes to give other values or, for
`delivery_form`, which stands for the code that writes every form, other files. A product made again
with other values or another record is another product. A record that is absent, cannot be read or
states no request is a reason too. The delivered files themselves are not read, so a file changed by
hand or deleted is not noticed. Ask once the product is finished, because one that is still to be
made again is compared as it stands. A wanted request with a key left out or unknown raises
`DeliveryError`. To describe your own projects, go on to
[the folder for projects](../projects.md).
