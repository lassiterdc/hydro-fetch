# Extending Hydro Fetch
<!-- passage: extending
system: product
relies: [
  file:tests/product/test_add_without_edit.py, script:src/hydro_fetch/product/options.py,
  script:src/hydro_fetch/product/profile.py]
-->

Product classes, axis roles, datasets, delivery forms and methodological options are entries in two
data files under `src/hydro_fetch/product/`, `profile.yaml` and `options.yaml`. A product class is the
shape of a product, an axis role the meaning of one of its axes, and a decision is a choice of method
with its options. Adding one of these changes no existing code:

| To add | Edit | Also write |
| --- | --- | --- |
| an option of a decision | `options.yaml` | one module that implements it |
| a dataset | `options.yaml` | for a supported dataset, a description of its source files or a note |
| a product class | `profile.yaml` | nothing |
| an axis role | `profile.yaml` | nothing |
| a delivery form | `profile.yaml` | one module that writes it |

`tests/product/test_add_without_edit.py` tries this in a copy of the package: it adds a class, an axis
role, a dataset and options, then writes a product, reads it back and describes it. [Add a delivery form](#add-a-delivery-form) names the test of a new form.

A state says whether an entry can be selected. Only `supported` can. `enabled_future` needs one entry
and its own code; `blocked` also gives `interface_change`, the change it needs first; `ruled_out`
gives its `reason`. The header of `options.yaml` lists every key with the values it takes.

Every decision, option, setting and dataset, whatever its state, has a `text` that says what it is in
one or two sentences. So does every product class, output form and field of `profile.yaml` and of
`result.yaml` beside it, which states what the record of a result holds. An entry without one is refused when the file is read. A text is no value: changing it
changes no version.

## Add an option
<!-- passage: add-an-option
system: product
relies: [script:src/hydro_fetch/product/options.py, file:tests/product/option_paths.py]
-->

An option is one way of making a methodological decision. Write a new module, such as
`src/hydro_fetch/quantile_mapping.py`, with a function that implements it, then list it under the
decision. What the function takes and returns depends on the decision: follow the module of another
of its options, or for a new decision the interface that you give it in
`tests/product/option_paths.py`:

```yaml
decisions:
  estimator:
    text: How the values are corrected.
    owner: product
    policy: selection_required
    options:
      quantile_mapping:
        text: Correct the values by quantile mapping.
        state: supported
        gives: product
        value_version: "1"
        implementation: "hydro_fetch.quantile_mapping:correct"
        window_dependence: {temporal: dependent, spatial: independent}
        margins:
          input: {cells: 0, days_before: 0, days_after: 0}
        result_grid: {input: input}
        kinds:
          - accepts: {input: {kind: amount, time: period}}
            gives: {kind: amount, time: period}
```

`gives` is `product` for an option that makes values, as above, and `result` for one that judges or
describes them. Both state a `value_version`, which labels the values the option gives and changes when
they do. For a product option, `margins` states for each input how many cells around the request it
needs, and how many days before and after it or, as `whole_period`, which whole period. `result_grid`
says what grid the result has: that of an input, a written grid
(`{crs, x: [low, high], y: [low, high], nx, ny}`), `none` or `unknown`. `whole_period` is `P1M`, `P1Y`
or the name of a text setting. `kinds` says which
quantities the option takes and what it makes of them, and `window_dependence` whether the values depend
on the time span or the area processed, as `temporal` and `spatial`, each `dependent` or `independent`. A result option states no `margins`, `result_grid` or
`window_dependence`. It states `roles`, the inputs it takes and how many products each, rows of `kinds`
that name what it takes and no result, and, unless every role takes any quantity, `vertical_datum`,
which says whether a product with a vertical datum is `accepted` or `refused`. Under `settings`, a contested setting
lists its competing `values` or `range` and has no default; a settled one has a `default` and its
`ground`.

`selection_required` refuses a run that names no option. `named_default` is for a decision where one
option is right in nearly every case; it states that `default` and its `ground`. Adding an option does
not change the policy.

A new decision also needs an entry in `PATHS` in `tests/product/option_paths.py`, which tells the test
how to run it. The test fails for a registered decision that has none.

## Add a dataset
<!-- passage: add-a-dataset
system: product
relies: [script:src/hydro_fetch/product/options.py, file:src/hydro_fetch/acquisition/sources/__init__.py,
  file:src/hydro_fetch/normalization/sources/__init__.py, file:src/hydro_fetch/normalization/normalize.py]
-->

List the dataset with the quantities it supplies, the product classes and axis roles of its data, and
how that data arose. A supported dataset also states its `version`, `first_day` and `grid`. A
dataset of stations states `grid: none` and its `full_domain`, the area it covers, as
`{crs, geometry: {type: Polygon, coordinates: […]}}`. For a quantity over a period, `closing_file`
says which source file holds the last period of a UTC day: that of the `same_day` or of the
`next_day`. The facts below are only for the example:

```yaml
datasets:
  aorc:
    text: Analysis of rainfall on a grid.
    state: supported
    quantities:
      rainfall: {kind: amount, time: period, closing_file: next_day}
    classes: [grid]
    axes: [valid_time, horizontal]
    arose: analysis
    version: "1.1"
    first_day: 1979-02-01
    grid: {crs: EPSG:4326, x: [-130, -60], y: [20, 55], nx: 7000, ny: 3500}
```

The registry entry describes the dataset and retrieves nothing. The code that retrieves it lives in
`src/hydro_fetch/acquisition/sources/`. Mark a dataset `supported` once code can retrieve it.
For each supported dataset, add one file under `src/hydro_fetch/normalization/sources/`: either
`{dataset}.yaml`, a description of its source files, or `{dataset}.note.yaml` when there is no
usable description yet. Do not add both. To make a product from source files, the package needs a
description that agrees with the registry and a reader for the described file format. Neither is
needed to write a product from values that are already prepared with `hydro_fetch.product.emit.emit`.

## Add a product class
<!-- passage: add-a-product-class
system: product
relies: [script:src/hydro_fetch/product/profile.py]
-->

A class names its geometry, a short name of the shape such as `grid` or `points`, its axis roles, any
extra fields and the status of every physical field (`required`, `optional` or `not_applicable`):

```yaml
classes:
  trajectory:
    text: Values along the track of a moving thing.
    geometry: track
    axes: [valid_time, horizontal]
    extension_fields: [storm_id]
    physical:
      units: required
      quantity_kind: required
      timestep: required
      timezone: required
      crs: required
      datum: not_applicable
      time_stamp_position: required
```

Declare each extra field under `fields`, in the group `extension`. `determinism` is `deterministic` or
`volatile`, and `subsumption`, how a stored value satisfies a requested one, `exact`, `contains` or
`not_compared`:

```yaml
fields:
  storm_id:
    text: Name of the storm the values belong to.
    group: extension
    determinism: deterministic
    subsumption: exact
```

## Add an axis role
<!-- passage: add-an-axis-role
system: product
relies: [script:src/hydro_fetch/product/profile.py]
-->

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

## Add a delivery form
<!-- passage: add-a-delivery-form
system: delivery
needs: [product]
relies: [file:src/hydro_fetch/delivery/form.py, file:tests/delivery/test_add_form.py,
  script:scripts/check_value_versions.py]
-->

A delivery form is an entry under `formats` in `profile.yaml`:

```yaml
formats:
  csv:
    text: "A comma-separated table with one row for each time and feature."
    channel_class: sidecar_only
    writer: hydro_fetch.delivery.tables:write_csv
    reader: hydro_fetch.delivery.tables:read_csv
```

`channel_class` says where the record goes: `container`, inside the file, for a form that holds
products; `comment`, in comments of the delivered files; or `sidecar_only`, in the file beside them
alone. The writer is called as `writer(data, path, fields=…, record=…)` and the reader as
`reader(path)`, which returns an xarray dataset. The module of the writer holds `FORMS`, a mapping
from the name of the form to a `hydro_fetch.delivery.form.Form`, which states what the request must
name and what the form refuses. `tests/delivery/test_add_form.py` adds a form to a copy of the package
and delivers with it.

In a checkout, `value_statements.yaml` at the top records whether a change of the code gives other
values or files. A new form changes no file that an earlier delivery wrote, so record `same` for the
code that writes the forms and, because the profile changed, for the code all products share:

```bash
python scripts/check_value_versions.py --restate delivery_form.registered --change same --reason TEXT
python scripts/check_value_versions.py --restate shared --change same --reason TEXT
```

A change to an existing form that gives other files needs a new `value_version` of
`delivery_form.registered` and `--change new`.

## Version the profile
<!-- passage: version-the-profile
system: product
relies: [script:scripts/check_profile_diff.py]
-->

A change to `profile.yaml` raises its `version`: the minor number for an added entry, the major number
for a removed or changed one. A change to the `text` of an entry raises nothing. Check a change against
the branch you started from:

```bash
python scripts/check_profile_diff.py --base develop
```

## What still needs code
<!-- passage: what-still-needs-code
system: product
relies: [script:src/hydro_fetch/product/profile.py]
-->

A new extent kind, a new format channel class, and a method whose inputs or outputs differ from those
of its decision each need a code change. The file `CONTRIBUTING.md` of the repository says how to send
one.
