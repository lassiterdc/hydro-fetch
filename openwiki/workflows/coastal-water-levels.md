---
type: workflow
title: Coastal water levels, tides, and surge characterization
description: Explains packaged NOAA CO-OPS retrieval and how it differs from legacy surge characterization and delivery of canonical water-level products to SWMM.
tags: [coastal, water-level, tides, surge, noaa, qaqc]
verified:
  - by: openwiki/0.9.0
    at: 2027-01-02T05:57:08.904Z
sources:
  - id: openwiki-source-be2bb014ab8f008d5bce1a23
    resource: repo://_old_code_to_refactor/from_multidriver_swg/_a_dwnld_and_process_water-level-data.py
  - id: openwiki-source-44430ab12e80984d026cc27f
    resource: repo://_old_code_to_refactor/from_multidriver_swg/_paths.py
  - id: openwiki-source-5b2014db34bf61e6cec33af3
    resource: repo://_old_code_to_refactor/from_multidriver_swg/README.md
  - id: openwiki-source-d564ae4c87d55c723425bd57
    resource: repo://docs/limits.md
  - id: openwiki-source-04c24cab9b3799448fda83a0
    resource: repo://docs/python/deliver.md
  - id: openwiki-source-3875df5131f17c7ffdf7cee6
    resource: repo://src/hydro_fetch/acquisition/sources/tide_gages.py
  - id: openwiki-source-93e6971d9eb68b6074840b4d
    resource: repo://src/hydro_fetch/delivery/deliver.py
  - id: openwiki-source-914226a9eab443e01dbd49e9
    resource: repo://src/hydro_fetch/delivery/swmm_series.py
  - id: openwiki-source-a576f0803fb85ccd624ace8e
    resource: repo://src/hydro_fetch/product/options.yaml
generated: { by: "omp", at: "2027-01-02T05:57:08.904Z" }
---

# Coastal water levels, tides, and surge characterization

## Retrieve NOAA replies with the package

The registry supports `tide_gage_level_6min` (`water_level`), `tide_gage_level_1hr` (`hourly_height`), and `tide_gage_prediction_6min` (`predictions`). The first two are observed elevations; the third is predicted astronomical tide. High/low observations are not supported by the packaged adapter. Acquisition ends with source JSON replies, not a canonical product or a calculated surge series.

Supply both station and vertical datum using letters, digits, hyphens, or underscores. The adapter sends inclusive date ranges in GMT and requests English units. It rechecks overlapping recorded request spans first; new contiguous requests stay within a calendar month for six-minute products or a calendar year for hourly levels.

The adapter retains replies with a nonblank value on at least one day in the span. It retries uncovered days in shorter spans or as individual days. An explicit NOAA no-data reply answers the span without adding coverage; a transfer or parse failure is recorded separately, and exceeding the reply-byte cap stops the lookup. These are day-level acquisition results, not a check that every expected reading is present.

See [project requests](project-requests-and-store-verdicts.md) for planning and [the raw store](source-files-and-raw-store.md) for persistence.

## Legacy Sewells Point workflow

### Entrypoint

The legacy implementation is the interactive-cell script `from_multidriver_swg/_a_dwnld_and_process_water-level-data.py`, not an installed `hydro_fetch` API. Hydro-fetch's absorption record claims acquisition and characterization; the section beginning `#%% transferred to script b2` is retained for context but remains `multidriver-swg` event-selection scope.

Station and record selection are hard-coded: Sewells Point `8638610`, record start July 1, 1927, through the current date at execution. Requests use NAVD datum, English units and local standard time (`lst`). Although the product list names additional NOAA products, `dwnld_data` actually requests four: `water_level`, `predictions`, `hourly_height` and `high_low`. There is no generic station/configuration interface in this script.

### Acquisition and failure behavior

The annual loop constructs the first partial year, full intervening years and the current partial year. On its first pass it also attempts a preceding-day cushion to accommodate time conversion. The cushion flag is set after that attempt even when some products are absent.

Each product request has its own exception handler. Failure leaves that product `None` and appends a message to `lst_errors`; successful products can still be returned and collected. A surrounding `while err` loop retries exceptions that escape the helper, **not product failures already caught inside it**. When the helper returns, `err` becomes false regardless of its error list. Conversely, an exception repeatedly escaping the helper has no retry cap or backoff in that loop.

The caller appends only non-`None` results, prints product errors and records outer exceptions in `lst_problems`. This permits partial records, not guaranteed complete annual coverage. The later `pd.concat` calls assume nonempty product lists, so a product absent for the whole run can still stop downstream processing.

### Surge, timestamps and retained rows

For each product, duplicate timestamps keep the first occurrence. Water-level and tide series drop missing values independently; concatenation followed by `dropna()` retains only common valid observations. The derived field is:

`surge_ft = waterlevel_ft - tide_ft`

The hourly branch pairs `hourly_height` with tide predictions and computes `surge_ft_hrly` the same way. It does not average six-minute heights to obtain the hourly product.

Both combined indexes are localized to fixed `EST`, converted to UTC and then made timezone-naive. CSV timestamps therefore represent UTC but carry no timezone offset. This is a local-standard-time conversion, not daylight-saving-aware local civil time. Consumers must preserve that interpretation when reading the CSVs.

### Outputs and path contract

`_paths.py` derives the root from `MULTIDRIVER_SWG_LEGACY_ROOT`, otherwise from two parents above the launch working directory. Water-level outputs are under the legacy stochastic-rescaling output tree, while the SWMM `.dat` resides in its SWMM time-series tree. The acquisition section does not create these output directories before writing.

| Product | Content |
|---|---|
| `a_water-lev_tide_surge.csv` | Paired full-resolution water level, tide and surge, indexed by `date_time`. |
| `a_water-lev_tide_surge_hrly.csv` | Hourly-height/tide pairs and hourly surge. |
| `sewells_pt_water_level_metadatap.json` | NOAA station metadata; the filename includes the literal `metadatap` spelling. |
| `sewells_pt.shp` | Station attributes and geometry; see coordinate defect below. |
| `a_water_levels_ft.dat` | Full-resolution water level, not surge, formatted for SWMM. |

The SWMM export rereads the full-resolution CSV, selects `waterlevel_ft`, formats `MM/DD/YYYY` plus time, writes two semicolon-comment lines and appends tab-separated date/time/value rows with no index or header. Unlike rainfall export, it does not filter to positive values.

The shapefile call uses `points_from_xy(df.lat, df.lng)`, reversing longitude/x and latitude/y. No CRS is assigned in that construction. The file must not be treated as a validated station location simply because its attributes are correct.

## Deliver an existing water-level product to SWMM

Use [`deliver`](../integrations/model-product-delivery.md) with `swmm_time_series` and `use: water_level` when you already have a canonical netCDF or Zarr water-level product. It reads that product, not the legacy CSV or `.dat`, and does not download CO-OPS observations or compute surge. Supply the model's `vertical_datum`; it must match the recorded datum for every variable. The delivery writes one `{variable}@{feature}.dat` per variable and feature plus an adjacent `.provenance.json` sidecar, leaving the source product unchanged.

The [Python delivery guide](../../docs/python/deliver.md) shows the Sewells Point request. Give the model's units (`m` or `ft`), a clock with a fixed offset over the delivery and run, and the run bounds on that clock. If data are missing, choose `interpolate` for interior gaps and `hold` for uncovered run ends as appropriate; SWMM water-level delivery refuses `dry` because zero is an elevation. Keep the model's outfall invert at or below the minimum stated in the file header: SWMM silently raises lower levels to the invert.

## Characterization is exploratory QAQC

`sum_square_diffs` aligns paired series, computes squared differences and reports their exactly-equal fraction. It compares instantaneous full-resolution heights with hourly heights and high/low products. The exact-zero fraction uses `value_counts().loc[0]`, which assumes an exact-zero difference exists; this can itself raise when none do.

`compare_stats` applies two-sample Cramér–von Mises and rank-sum tests at alpha 0.05. Optional plots compare histograms, means and medians. The search iterates January 1 start dates of the hourly record, trimming the hourly series forward while keeping the full-resolution series intact. It compares raw surge distributions and daily maxima. It stops when **either** test fails to reject for raw values, or, failing that, when either test fails to reject for daily maxima.

This is not a requirement that both tests pass, not a comparison restricted to a common time window, and not proof that distributions are identical. The characterization figures are created interactively; this section does not save them as durable QAQC artifacts.

## Retained event-selection code is not an execution recommendation

After characterization the copied file defines `surge_event_selection`, explores 72-hour events and a target near five events per year, and contains event CSV exports. The active calls instead name `wlevel_event_selection`, which is neither defined nor imported by the local `_paths.py`. A full-file execution can therefore fail in this tail after earlier products have already been written. Its presence does not make event selection hydro-fetch's responsibility or establish that the event outputs can be regenerated here.

## Related pages

- [System scope](../architecture/scope-and-data-flow.md): ownership and data-flow boundaries.
- [Legacy HPC execution](../operations/legacy-hpc-execution.md): separate path and environment assumptions.
- [Watershed and SWMM rainfall](../integrations/watershed-and-swmm-rainfall.md): rainfall serialization, which is a different product contract.
