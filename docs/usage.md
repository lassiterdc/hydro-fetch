# Usage

## Getting started

Import the package and call the sample function:

```python
import hydro_fetch

result = hydro_fetch.hello("world")
print(result)  # Hello, world!
```

## Delivering a product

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

### Rainfall for a SWMM rain gage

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

### Asking whether a delivery still fits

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

## Extending Hydro Fetch

Product classes, axis roles, datasets, delivery forms and methodological options are entries in two
data files under `src/hydro_fetch/product/`. Adding one changes no existing code:

| To add | Edit | Also write |
| --- | --- | --- |
| an option of a decision | `options.yaml` | one module that implements it |
| a dataset | `options.yaml` | nothing |
| a product class | `profile.yaml` | nothing |
| an axis role | `profile.yaml` | nothing |
| a delivery form | `profile.yaml` | one module that writes it |

`tests/product/test_add_without_edit.py` proves this in a copy of the package: it makes each kind of
addition, then writes an artifact, reads it back and describes it.

A state says whether an entry can be selected. Only `supported` can. `enabled_future` needs one entry
and its own code; `blocked` also gives `interface_change`, the change it needs first; `ruled_out`
gives its `reason`. The header of `options.yaml` lists every key.

### Add an option

An option is one way of making a methodological decision. Write a module with a function that takes
and returns what the decision's other options do, then list it under the decision:

```yaml
decisions:
  estimator:
    owner: correction
    policy: selection_required
    options:
      quantile_mapping:
        state: supported
        implementation: "hydro_fetch.quantile_mapping:correct"
        window_dependence: {temporal: dependent, spatial: independent}
```

`window_dependence` says whether the values depend on the time span or the area processed. Under
`settings`, a contested setting lists its competing `values` or `range` and has no default; a settled
one has a `default` and its `ground`.

`selection_required` refuses a run that names no option. `named_default` is for a decision where one
option is right in nearly every case; it states that `default` and its `ground`. Adding an option does
not change the policy.

A new decision also needs an entry in `PATHS` in `tests/product/option_paths.py`, which tells the test
how to run it. The test fails for a registered decision that has none.

### Add a dataset

List the dataset with the quantities it supplies, the product classes and axis roles of its data, and
how that data arose:

```yaml
datasets:
  aorc:
    state: supported
    quantities:
      rainfall: {kind: amount, time: period, closing_file: next_day}
    classes: [grid]
    axes: [valid_time, horizontal]
    arose: analysis
```

Mark a dataset `supported` once code can retrieve it. Writing an artifact from a dataset that is not
listed as supported is refused.

### Add a product class

A class names its geometry, its axis roles, any extra fields and the status of every physical field
(`required`, `optional` or `not_applicable`):

```yaml
classes:
  trajectory:
    geometry: track
    axes: [valid_time, horizontal]
    extension_fields: [storm_id]
    physical:
      units: required
      timestep: required
      timezone: required
      crs: required
      datum: not_applicable
```

Declare each extra field under `fields`:

```yaml
fields:
  storm_id:
    group: extension
    determinism: deterministic
    subsumption: exact
```

### Add an axis role

An axis role says what an axis means. Its extent is an `interval` (two bounds), `labels` (a list) or
an `area` (a polygon in a stated CRS). `relation` says how a stored extent satisfies a requested one:
`contains`, `exact` or `not_compared`. Declare the role, then name it in the `axes` of a class:

```yaml
axis_roles:
  tide_phase:
    standard_name: null
    extent_kind: labels
    relation: exact
```

### Version the profile

Every change to `profile.yaml` raises its `version`: the minor number for an addition, the major
number for a removed or changed entry. Check a change against the branch you started from:

```bash
python scripts/check_profile_diff.py --base main
```

### What still needs code

A new extent kind, a new format channel class, and a method whose inputs or outputs differ from those
of its decision each need a code change.
