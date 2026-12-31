---
type: architecture
title: Product profile, method options, and reuse declarations
description: How the product profile and option registry govern artifact declarations and selections, and what they expose to a downstream store query.
tags: [products, profile, options, reuse, compatibility]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-30T05:28:50.428Z
sources:
  - id: openwiki-source-bb09a76cd68531380aeea585
    resource: repo://scripts/check_profile_diff.py
  - id: openwiki-source-93e6971d9eb68b6074840b4d
    resource: repo://src/hydro_fetch/delivery/deliver.py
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
  - id: openwiki-source-6b07817d7ac51b780b83a166
    resource: repo://src/hydro_fetch/product/schema.py
  - id: openwiki-source-3ea54af4839eb75404d71b28
    resource: repo://.github/workflows/checks.yml
  - id: openwiki-source-478b34fb642ff04710119d26
    resource: repo://scripts/check.py
generated: { by: "omp", at: "2026-12-30T05:28:50.428Z" }
---

# Product profile, method options, and reuse declarations

## The profile defines the artifact vocabulary

[`profile.yaml`](../../src/hydro_fetch/product/profile.yaml) declares fields, axis roles, classes, and formats. A field's group identifies its role in the record; its determinism controls where it can be recorded; its subsumption declares whether reuse compares it by equality, containment, or not at all. A class references declared axes and extension fields and assigns a required, optional, or not-applicable status to every physical field. For example, both shipped classes require units, timestep, timezone, and CRS; datum is optional for `time_series` and not applicable to `grid`. The shipped format entries bind netCDF and Zarr to container readers and writers. `load_profile` validates and caches the declaration per path; emission uses it to select the writer and check the output's declarations.

Delivery adds a comment channel for SWMM time series and sidecar-only channels for CSV, JSON and shapefile. Adding a [delivery form](../integrations/model-product-delivery.md) with an existing channel requires a profile format entry and a writer module with a matching `FORMS` entry. `deliver` looks up that declaration in the writer module rather than maintaining a second list of formats. The declaration supplies form-specific settings, checks, gap and clock constraints, and any name-length limit.

New classes and axis roles can use the existing field and extent vocabularies without changing the loaders. An axis declares its reuse relation separately from its extent kind: `valid_time` and `forecast_reference_time` are both intervals, but the former declares containment and the latter exact comparison. The containment helper compares closed bounds for intervals, set inclusion for labels, and geometry coverage in the same CRS for areas. Adding a new extent kind or format channel class takes code, not just YAML.

## The registry decides what can be selected

[`options.yaml`](../../src/hydro_fetch/product/options.yaml) ships five delivery decisions: treatment of missing readings inside and at the ends of a series, unit conversion, clock conversion, and name shortening. The `datasets` map is still empty, so no dataset can be selected from the stock registry. `enabled_future`, `blocked`, and `ruled_out` document unavailable choices; only `supported` entries can be resolved. Declaring a supported option names an implementation and its temporal and spatial window dependence. Declaring a dataset describes its quantities, classes, axes, and how the data arose; it does not implement retrieval.

`resolve` accepts an explicit option or uses the decision's named default when permitted. It normalizes settings to their declared types, fills in settled defaults, and refuses missing contested settings and unknown keys. Contested values or ranges are declarations; resolution checks the supplied type, not membership in that list or range. It warns on known issues and returns a `MethodStep`, not a result of running the method. The caller imports the implementation separately and supplies the step's inputs and produced variables. `resolve_source` requires explicitly named, supported datasets that provide the quantity and removes repeats in selection order. `emit` separately rejects unsupported new steps or retrieved sources; it does not run either resolver for the caller.

## Reuse is declared, not performed

[`declare_relation`](../../src/hydro_fetch/product/relation.py) gives a store query the field, axis, and setting relations, the class exceptions (none currently), and the strongest window dependence across selected steps for each arm. If any step is dependent in an arm, the declaration calls for equal extents on that arm's axes: roles with standard name `time` for the temporal arm and area roles for the spatial arm. An unknown or unsupported step is refused. This API declares the comparison rules; it neither finds a matching artifact nor decides whether a candidate satisfies a request.

`describe_store` sorts supplied `StoreRecord` entries by path. The description is a non-authoritative index that can be stale. It is not a provenance record; confirm what a candidate holds from the artifact and its record, not the index.

## Profile compatibility

The `forms` step of `python3 scripts/check.py`, which `checks.yml` runs, runs `scripts/check_profile_diff.py` against the accepted base (for a pull request, its base commit). It checks field classifications and compares entries in all four profile mappings: adding an entry requires at least a minor increase, changing or removing one requires a major increase, and the version cannot go backwards. Adding a role and also modifying an existing class to use it is therefore a major change. At read time, parent provenance from the hydro-fetch profile family is refused if its major version differs from the reader's profile.

Related: [Artifact identity, emission, and provenance](artifact-identity-and-provenance.md) and [Verification and release](../development/verification-and-release.md).
