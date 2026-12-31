# Delivering a product

This chapter belongs to the usage page of the documentation, `docs/usage.md`. It stands here while `delivery` is unfinished, and goes back there when `delivery` is finished.

`hydro_fetch.delivery.deliver` renders one canonical product in the form a consumer's model reads:

```python
from hydro_fetch.delivery.deliver import deliver

deliver(
    "sewells_point.nc",
    "swmm_time_series",
    "out/sewells_point",
    {
        "units": "ft",
        "clock": "-05:00",
        "run_period": ["2024-01-01 00:00", "2024-01-08 00:00"],
        "use": "water_level",
        "vertical_datum": "NAVD88",
        "missing_inside": "interpolate",
        "missing_ends": "hold",
    },
    run_context=run,
)
```

The call writes the directory `out/sewells_point` with one `.dat` file for each variable and
feature, and the sidecar `out/sewells_point.provenance.json` that records the source product, the
form and the request, and each change made for the consumer with its settings. The request is the
first step, `delivery_form`, with the run period in UTC and the version of each option used. The step of a treatment appears only where
it changed something. The source product is not changed.

`units` and `clock` are required in every form and have no default: they are the consumer model's,
not the product's. `clock` is a zone name such as `America/New_York` or `UTC`, or an offset such as
`-05:00`. A form whose rows carry no UTC offset accepts only a clock that keeps one offset over the
delivery and the run period; a clock whose offset changes, including one that changes and returns
between two stamps, is refused. `run_period` is two times on that clock without an offset, as the
model reads them; the record holds them in UTC.

A form states which request keys it requires. For `swmm_time_series` the request also gives `use`,
`water_level` or `rainfall`, and for a water level `vertical_datum` (the model's datum, which must
equal the datum recorded on the product; a product on another datum or with none is refused). A form
whose reader supplies values of its own, as SWMM does, also requires `run_period` and accepts the two
treatments `missing_inside` (`interpolate` or `dry`) and `missing_ends` (`hold` or `dry`). `dry` is
refused for a water level, where zero is a real elevation, and `hold` for rainfall. A gap or a product shorter than the run is refused
until a treatment covers it, and the record then lists the affected times in UTC as pairs. A
reading that is still missing stops the delivery and names the variable, the feature, the times and
the key to set. A form that can show a missing reading, such as CSV, needs neither a run period nor
a treatment.

Any key left out or unknown is refused, and so is a format that is not a delivery form (a container
format such as `netcdf` reads products; it does not deliver them). `DeliveryError` names the
refusal and nothing is left on disk.

SWMM has no marker for a missing value and raises a level below the outfall's invert to the invert
without a message. Each delivered `.dat` file therefore states the lowest value in it, and the
model's outfall invert must not lie above that value.

## Rainfall for a SWMM rain gage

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

A rate is delivered in `in/h` or `mm/h` and an amount in `in` or `mm`. Every dry step is a row with
the value zero. SWMM cannot read the settings of the rain gage from the file, so the header of each
file states them under `SWMM rain gage`: enter the rainfall type, the recording interval and a flow
unit of the stated unit system in the model, with the file as its time series.

SWMM applies a value from its stamp for one recording interval. Stamps that mark the end of an
interval are therefore moved to its start, which the record states as the step `delivery_stamps`,
and the last row covers one interval after its stamp. A product is refused when its stamps mark
moments and no intervals (`instantaneous`): resample it to intervals first. A negative value is
refused too, because rain cannot be negative.

SWMM can be one second off. It looks up the rate one second ahead of its clock, so in a model with
time steps of one second each rate begins one second early. For some start and end times it also ends
the run one second early, whatever the time steps. A rate inside the run still lasts its whole
interval, but up to one second of rain can be missing or added at each end of the run. An interval
shorter than one minute is refused for that reason.

## Asking whether a delivery still fits

`misfits` takes the arguments of `deliver`, without the run, and says why the delivery at the target
no longer fits them:

```python
from hydro_fetch.delivery.deliver import misfits

reasons = misfits("sewells_point.nc", "swmm_time_series", "out/sewells_point", settings)
if reasons:
    ...  # deliver again
```

It gives no reason when the record beside the delivery names the same product, form, settings and
product class, and the code that wrote it has the same version. A product made again with other
values or another record is another product. A record that is absent, cannot be read or states no
request is a reason too. The delivered files themselves are not read, so a file changed by hand or
deleted is not noticed. Ask once the product is finished, because one that is still to be made again
is compared as it stands. A wanted request with a key left out or unknown raises `DeliveryError`.

The version is the `value_version` of each option the delivery used, as its first step states it. The one of `delivery_form`
stands for the code that writes every form, found through the writers in `profile.yaml`: a change to
it that gives other files needs a new version, and `scripts/check_value_versions.py` refuses a change
that does not say which it is. A new form is such a change too. It alters no file that exists, so it
is stated as `same`, for `delivery_form.registered` and, because the profile changed, for `shared`.
