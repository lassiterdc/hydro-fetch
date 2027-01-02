---
type: architecture
title: Product profile, method options, and reuse declarations
description: How the product profile and option registry govern artifact declarations and selections, and what they expose to a downstream store query.
tags: [products, profile, options, reuse, compatibility]
verified:
  - by: openwiki/0.9.0
    at: 2027-01-02T05:57:08.904Z
sources:
  - id: openwiki-source-cd9ba4e69e55e460553a85cc
    resource: repo://.github/workflows/checks.yml
  - id: openwiki-source-a22f98fc06ad84d8c23bf6e0
    resource: repo://docs/extending.md
  - id: openwiki-source-d564ae4c87d55c723425bd57
    resource: repo://docs/limits.md
  - id: openwiki-source-bb09a76cd68531380aeea585
    resource: repo://scripts/check_profile_diff.py
  - id: openwiki-source-90fcb889628f0389686755f3
    resource: repo://scripts/check_value_versions.py
  - id: openwiki-source-998f86849be36c8415518127
    resource: repo://scripts/check.py
  - id: openwiki-source-13b99d839b3ac4673cd31672
    resource: repo://src/hydro_fetch/delivery/form.py
  - id: openwiki-source-2e674159b17d0309113e2e99
    resource: repo://src/hydro_fetch/product/emit.py
  - id: openwiki-source-c5867926be93ef1255c3d26e
    resource: repo://src/hydro_fetch/product/options.py
  - id: openwiki-source-a576f0803fb85ccd624ace8e
    resource: repo://src/hydro_fetch/product/options.yaml
  - id: openwiki-source-db67e96c6daa6fbec13b4fad
    resource: repo://src/hydro_fetch/product/profile.py
  - id: openwiki-source-87a038027795c9171eee9772
    resource: repo://src/hydro_fetch/product/profile.yaml
  - id: openwiki-source-fe714e1e1e30b9a2ddd7621b
    resource: repo://src/hydro_fetch/product/projection.py
  - id: openwiki-source-1206da53e0533eb1e7ce8301
    resource: repo://src/hydro_fetch/product/relation.py
  - id: openwiki-source-8f0e567ba70735306a99d6a8
    resource: repo://src/hydro_fetch/product/result.yaml
generated: { by: "omp", at: "2027-01-02T05:57:08.904Z" }
---

# Product profile, method options, and reuse declarations

## The profile defines the artifact vocabulary

[`profile.yaml`](../../src/hydro_fetch/product/profile.yaml) declares fields, axis roles, classes, and formats. A field's group identifies its role in the record; its determinism controls where it can be recorded; its subsumption declares whether reuse compares it by equality, containment, or not at all. A class references declared axes and extension fields and assigns a required, optional, or not-applicable status to every physical field. For example, both shipped classes require units, timestep, timezone, and CRS; datum is optional for `time_series` and not applicable to `grid`. The shipped format entries bind netCDF and Zarr to container readers and writers. `load_profile` validates and caches the declaration per path; emission uses it to select the writer and check the output's declarations.

Delivery adds a comment channel for SWMM time series and sidecar-only channels for CSV, JSON and shapefile. Adding a [delivery form](../integrations/model-product-delivery.md) with an existing channel requires a profile format entry and a writer module with a matching `FORMS` entry. `deliver` looks up that declaration in the writer module rather than maintaining a second list of formats. The declaration supplies form-specific settings, checks, gap and clock constraints, and any name-length limit.

New classes and axis roles can use the existing field and extent vocabularies without changing the loaders. An axis declares its reuse relation separately from its extent kind: `valid_time` and `forecast_reference_time` are both intervals, but the former declares containment and the latter exact comparison. The containment helper compares closed bounds for intervals, set inclusion for labels, and geometry coverage in the same CRS for areas. Adding a new extent kind or format channel class takes code, not just YAML.

## The registry decides what can be selected

[`options.yaml`](../../src/hydro_fetch/product/options.yaml) registers delivery and resampling decisions. Its supported datasets are MRMS v12, MRMS Pass 2 hourly, the 2001–2011 MRMS reanalysis, AORC, NOAA tide-gage observations at six-minute and hourly intervals, and NOAA six-minute tide predictions. MRMS v11 and tide-gage high/low waters are marked `enabled_future`, not selectable. Only `supported` options and datasets can be resolved. A dataset entry describes its quantities, classes, axes, and how the data arose; it does not implement retrieval.

Resampling decisions assign periods to instantaneous rates, reduce values onto new periods, or map values onto another time axis or grid. The registry also keeps `fill_forward`, `fill_backward`, `sum_scaled_up`, and `average_one_area` as supported options that reproduce legacy behavior; their settings record the method pair and divergence-ledger version. None is a method for correcting one rainfall product against another reference product; the registry has no such correction option. See [Change the time step](../../docs/python/change-time-step.md) for the public resampling workflow.

`resolve` accepts an explicit option or uses its named default when permitted. It normalizes typed settings, fills in settled defaults, and refuses missing contested settings or unknown keys. It does not enforce the declared contested list or range, but it separately refuses negative numeric settings used by margins. It warns on known issues and returns a `MethodStep` without running the implementation; the caller supplies the inputs and produced variables. `resolve_source` requires explicitly named, supported datasets that provide the quantity and removes repeats in selection order. `emit` separately checks new steps and checks a retrieved source's registry support and version; it does not run either resolver for the caller.

An option that gives a `product` declares input margins, result grid, quantity kinds, and time and space window dependence. An option that gives a `result` describes or judges products instead: it declares input roles and counts, accepted kinds, and datum handling where applicable. Product emission refuses result options; result emission takes `FromProducts` and requires at least one result option. The stock registry declares no result options. [`result.yaml`](../../src/hydro_fetch/product/result.yaml) defines the result record separately, with its own version and no product identity.

## Reuse is declared, not performed

[`declare_relation`](../../src/hydro_fetch/product/relation.py) gives a store query the field, axis, and setting relations, the class exceptions (none currently), and the strongest window dependence across selected steps for each arm. If any step is dependent in an arm, the declaration calls for equal extents on that arm's axes: roles with standard name `time` for the temporal arm and area roles for the spatial arm. An unknown, unsupported, or result-producing step is refused. This API declares the comparison rules; it neither finds a matching artifact nor decides whether a candidate satisfies a request.

`describe_store` sorts supplied `StoreRecord` entries by path. The description is a non-authoritative index that can be stale. It is not a provenance record; confirm what a candidate holds from the artifact and its record, not the index.

## Profile compatibility

The `forms` step of `python3 scripts/check.py`, which `checks.yml` runs, checks the product profile and result form against the accepted base (for a pull request, its base commit). The check enforces field classifications; an added entry needs at least a minor increase, and a changed or removed entry needs a major increase. Changes to an entry's explanatory `text` do not require a bump. Adding a role and modifying an existing class to use it is therefore a major change. At read time, parent provenance from the Hydro Fetch profile family is refused if its major version differs from the reader's profile.

The same step checks value versions separately. `value_statements.yaml` holds an append-only log for shared code and each supported option. A change to an owner's tracked inputs requires a fresh statement: `same` keeps the label, `new` requires an unused label, and a removed option retains its log with a final `removed` entry. The current label must agree with the registry. Editing explanatory text alone changes neither the form nor the value version.

Related: [Artifact identity, emission, and provenance](artifact-identity-and-provenance.md) and [Verification and release](../development/verification-and-release.md).
