---
type: integration
title: Deliver canonical products to models
description: Choose a delivery form for a canonical point time series and understand consumer clock, units, datum, missing readings and lineage.
tags: [delivery, swmm, time-series, provenance]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-30T05:28:50.428Z
sources:
  - id: openwiki-source-642add6b4a8bd8436dd0bc71
    resource: repo://docs/usage.md
  - id: openwiki-source-070780080ced50ed7e1cd15c
    resource: repo://src/hydro_fetch/delivery/changes.py
  - id: openwiki-source-93e6971d9eb68b6074840b4d
    resource: repo://src/hydro_fetch/delivery/deliver.py
  - id: openwiki-source-f318cc0bfd06271cb58f4d38
    resource: repo://src/hydro_fetch/delivery/shapes.py
  - id: openwiki-source-914226a9eab443e01dbd49e9
    resource: repo://src/hydro_fetch/delivery/swmm_series.py
  - id: openwiki-source-4935a9d1261053fdd0d7614d
    resource: repo://src/hydro_fetch/delivery/tables.py
  - id: openwiki-source-2e674159b17d0309113e2e99
    resource: repo://src/hydro_fetch/product/emit.py
  - id: openwiki-source-87a038027795c9171eee9772
    resource: repo://src/hydro_fetch/product/profile.yaml
generated: { by: "omp", at: "2026-12-30T05:28:50.428Z" }
---

# Deliver canonical products to models

`hydro_fetch.delivery.deliver.deliver(product, form, target, settings, run_context=...)` renders an existing canonical point time series for a consumer. It does not acquire observations, run the model or change the parent product. The loader requires a single datetime axis with nonempty, unique, increasing stamps, a UTC product record and feature identifiers; a grid without feature identifiers is refused.

## Choose the consumer form

| Form | What it writes | Missing readings and clock |
| --- | --- | --- |
| `swmm_time_series` | A directory with a comment-headed `.dat` file per variable and feature. Each row has a local date, time and value. | No missing readings may remain. The model clock must keep one UTC offset over the delivery and run period. **Water level only**, not rainfall. |
| `csv` | A table with one row per time and feature: `time`, `feature_id`, variables and coordinate marks. | Empty cells represent missing readings; each time carries its UTC offset. The reader restores marks as text. |
| `json` | The same table as an array of row objects. | Missing readings are `null`; each time carries its UTC offset. The reader retains mark types. |
| `shapefile` | A directory containing `series.shp` and companion files. Each time-feature row is a point with longitude as x and latitude as y in the recorded CRS. | Requires finite positions. Measurements have numeric and exact round-trip text columns; missing measurements stay empty. Full column names are restored from the sidecar. |

The profile points to each writer, and the writer's module must declare the matching `FORMS` entry. `netcdf` and `zarr` are canonical containers, not delivery forms. All delivery forms require explicit model `units` and `clock`, with no defaults. `clock` can be a zone name or a fixed offset. Missing required keys and unknown keys are reported together before the product is opened.

## Set the SWMM water-level contract

Supply `use: water_level`, `vertical_datum`, and `run_period` in addition to `units` (`m` or `ft`) and `clock`. The model datum must match the recorded datum of every variable; delivery does not transform datum. Give `run_period` as two local times in the requested clock, without offsets.

Delivery lays out expected readings on the product's fixed timestep across its existing times and the requested run. Set `missing_inside: interpolate` to fill bounded interior gaps and `missing_ends: hold` to extend endpoint values when appropriate. Any remaining missing reading is refused. `dry` is refused for water level because zero is an elevation, not a missing marker. CSV, JSON and shapefile do not accept `run_period` or gap-treatment keys; they can represent missing readings without filling them.

Each SWMM `.dat` header states the delivered minimum. Set the TIMESERIES outfall invert no higher than that minimum: SWMM raises levels below the invert without a message. For the historical rainfall path, see [Watershed and SWMM rainfall](watershed-and-swmm-rainfall.md); it is not this delivery form.

## Read the delivery record

After any gap treatments, delivery applies unit and clock changes and, where required by the form, shortens names. It records gap treatments only where they changed readings, with affected spans in UTC; the clock step records the requested run period in UTC when supplied. The output is emitted as a derived artifact with the canonical product as parent, not as an in-place edit. The writer refuses an existing target. Keep the `.provenance.json` sidecar with the output, particularly for CSV, JSON and shapefile, whose provenance channel is sidecar-only.

See [Artifact identity and provenance](../products/artifact-identity-and-provenance.md) for the write contract, [Profile and method options](../products/profile-and-method-options.md) for registration, and [Coastal water levels](../workflows/coastal-water-levels.md) for the historical source workflow.
