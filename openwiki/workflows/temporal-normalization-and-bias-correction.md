---
type: workflow
title: Temporal normalization and reference-based correction
description: Where to use installed time and grid resampling, and how the separate legacy MRMS reference-correction workflow handles data, diagnostics, and failures.
tags: [mrms, aorc, stageiv, bias-correction, legacy]
verified:
  - by: openwiki/0.9.0
    at: 2027-01-02T05:57:08.904Z
sources:
  - id: openwiki-source-1c9a863a881fb1372313da4f
    resource: repo://_old_code_to_refactor/hpc/__utils.py
  - id: openwiki-source-65e24ca074df0569b928bae1
    resource: repo://_old_code_to_refactor/hpc/_da2_resampling_to_same_tstep.py
  - id: openwiki-source-b6a2f56aed9a4077efb09069
    resource: repo://_old_code_to_refactor/hpc/_db_resampling_to_hourly_and_daily_timesteps.py
  - id: openwiki-source-5c2b8dc9912f3e52d9841c64
    resource: repo://_old_code_to_refactor/hpc/da2_resampling_to_same_tstep.sh
  - id: openwiki-source-d564ae4c87d55c723425bd57
    resource: repo://docs/limits.md
  - id: openwiki-source-06b65fc9252bf5deb7a0dbed
    resource: repo://docs/python/change-time-step.md
  - id: openwiki-source-070780080ced50ed7e1cd15c
    resource: repo://src/hydro_fetch/delivery/changes.py
  - id: openwiki-source-a576f0803fb85ccd624ace8e
    resource: repo://src/hydro_fetch/product/options.yaml
generated: { by: "omp", at: "2027-01-02T05:57:08.904Z" }
---

# Temporal normalization and reference-based correction

## Choose the installed or legacy workflow

For a canonical product that needs a different cadence, use `hydro_fetch.resampling.aggregate.aggregate` with the steps from a resolved request. To compare two products on a common grid and time axis, use `hydro_fetch.resampling.align.align`: it aligns a sampled variable to the other product's axes without writing a product. The ordinary reducers track measured time share and do not scale data up to a full period. See [Resample canonical products in time and space](product-resampling-and-alignment.md) for coverage rules and entry points.

For reproducing older values, the registry exposes `sum_scaled_up`, `fill_forward`, `fill_backward`, and `average_one_area`. These preserve individual operations—scaling measured means to full periods, carrying instantaneous rates minute by minute, or averaging over the whole grid with no-data cells read as zero—without a `smallest_share` threshold. They do not implement the reference loading, hourly ratio and additive fill, or diagnostics below. Use the legacy path only when that full correction is what you need to reproduce.

## Ownership and inputs

`_da2_resampling_to_same_tstep.py` consumes the daily Zarrs from [MRMS preprocessing](mrms-daily-preprocessing.md). Active settings choose AORC, a **two-minute** target interval, Zarr output, and no scratch NetCDF copy. These local settings take precedence over any expectation based on the shared five-minute constant in `__utils.py`.

The shell wrapper supplies raw/consolidated directories, scratch Zarr and CSV roots, and the AORC root. Its day-of-year array loops over 2001–2024, deletes date-prefixed scratch products before and after each invocation, and does not pass the optional transposition-domain shapefile in its active call. This deletion is not scoped by a run identifier: shared scratch directories require care.

An absent input Zarr exits successfully. Resume logic checks recorded export status plus an opened output's duplicate spatial coordinates; it does not validate all data chunks or scientific completeness. On failed checks, prior output and diagnostic CSVs are removed. In particular, `check2` becomes true before opening the output, and a broad exception handler can leave it true if opening fails after the CSV check succeeds. Existence or the resume message is not proof of validity.

## Normalize time and coordinates

Raw NA and negative values become zero, losing the distinction between missing observations and dry cells. Optional clipping uses a buffered rectangle from the first shapefile feature's bounds, assumes degree coordinates, and adds 360 to longitude bounds without CRS conversion. For AORC, upper-left MRMS coordinates are shifted south/east by half `grid_spacing` to centers.

`time_step_min` and record count determine a duration diagnostic. A duration other than 24 hours is flagged, not rejected. When cadence differs from the two-minute target, the script reindexes onto 1440 one-minute records beginning at the first timestamp, forward-fills, and averages to target intervals. It materializes and reloads a rechunked raw MRMS Zarr before correction.

## Reference preparation

- **AORC:** locate `<reference-root>/data/<year>*`, open the first Zarr match, select that date's `APCP_surface`, and rename it `rainrate`. Units must equal `kg/m^2` exactly or the script exits; the algorithm treats these as hourly depths numerically equivalent to mm/hour. Negative longitudes become east longitudes. This path expects the full-tree [HPC acquisition](precipitation-acquisition.md), not the absorbed clipped store's renamed variable/layout.
- **Stage IV:** locate the first matching year/date file, normalize spatial names/longitudes with `process_dans_stageiv`, and shift timestamps back one hour to the code's `proceeding` interval convention.

Available reference data are clipped if requested, sorted, filled with zero for NA/negative values, and written/reopened as scratch Zarr. The spatial helper assigns EPSG:4326 to source and target, uses rasterio average `reproject_match`, and converts values at least `3.403e+37` to its default zero fill. It assumes geographic input rather than discovering an arbitrary CRS.

## Hourly correction and reference filling

1. Average MRMS rates to hourly intervals and spatially resample them to the reference grid.
2. Divide reference rainfall by hourly MRMS. Set factors to one where MRMS is nonpositive or reference is nonpositive. A reference zero therefore does **not** force positive MRMS to zero.
3. Clamp remaining factors to **0.01–20**, from `__utils.py`, and spatially resample them back to MRMS resolution.
4. Resample reference rainfall to MRMS space. Where hourly MRMS is exactly zero and reference is positive, retain reference intensity as an additive fill field.
5. Reindex both hourly factors and fill fields to native MRMS time and forward-fill. Final rainfall is `MRMS × factor + reference_fill`.

Thus a zero individual native timestep inside a nonzero hourly MRMS interval is not independently filled. Multiple intermediate Zarr writes materialize fill fields, factors, and corrected rainfall; correction is not just an in-memory expression.

Both upsampling steps reindex by exact timestamp before forward-filling. A reference hour whose label is not on the normalized MRMS time axis is not matched to the nearest sample; a leading gap with no matched hour to carry forward can remain missing.

## Diagnostics and product state

Corrected products include factor quantiles (0.1/0.5/0.9), daily factor mean/min/max, corrected/uncorrected/reference daily depths, reference-fill depth and fraction, fill hours, and differences from reference. Factor summaries exclude native MRMS zeros. Daily depth uses mean rate × 24; domain-wide attributes use a spatial-and-temporal mean × 24, not a sum of grid-cell depths. Reference-total ratios become NaN when the reference domain total is nonpositive.

The intended export branch adds a singleton `bias_corrected=True` dimension to corrected products, or false to normalized uncorrected products. Final Zarr export uses overwrite mode, consolidated metadata, and Blosc zstd compression. Optional NetCDF export follows successful Zarr writing; selecting NetCDF removes the Zarr afterward. The NetCDF exception branch incorrectly sets `problem_exporting_nc=False`, so inspect error text as well as flags.

The downstream `_db_resampling_to_hourly_and_daily_timesteps.py` opens a dated NetCDF, not the default Zarr. Provide that format explicitly before handing off corrected rates for aggregation.

## Failure boundary and records

The intended uncorrected fallback is **not reliable when reference loading fails**: after the loading try/except, the script sorts `ds_ref` outside the availability guard. Missing references can leave `ds_ref` undefined; partial failures can leave it malformed. This can abort before fallback, scratch cleanup, or CSV emission. Several intermediate writes also occur outside final-export exception handling.

On reaching the end, the script attempts to delete tracked scratch stores, then writes `da2_resampling_<date>.csv` with performance/export fields and `qaqc_of_daily_fullres_data_<date>.csv` with captured input attributes. These files are not transactional completion markers. [QAQC and aggregates](quality-control-and-aggregates.md) explains their consumers and the legacy format boundaries; [HPC execution](../operations/legacy-hpc-execution.md) covers deployment prerequisites. No external-data correction job was executed for this documentation.

## Installed delivery is not reference correction

The installed registry has [no method that corrects one product by another](../../docs/limits.md#correct-rainfall). Its delivery options work on a single input series: interpolate interior gaps in time or write zeros, and hold the first/last value or write zeros at the ends. They do not read a reference rainfall grid or estimate correction factors. See [profile and method options](../products/profile-and-method-options.md).
