# Usage

## Getting started

Import the package and call the sample function:

```python
import hydro_fetch

result = hydro_fetch.hello("world")
print(result)  # Hello, world!
```

## Extending Hydro Fetch

Product classes, axis roles, datasets, output forms and methodological options are entries in two
data files under `src/hydro_fetch/product/`. Adding one changes no existing code:

| To add | Edit | Also write |
| --- | --- | --- |
| an option of a decision | `options.yaml` | one module that implements it |
| a dataset | `options.yaml` | nothing |
| a product class | `profile.yaml` | nothing |
| an axis role | `profile.yaml` | nothing |
| an output form | `profile.yaml` | one module that writes it |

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
    owner: product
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
