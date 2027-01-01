---
type: workflow
title: Building daily MRMS products
description: Legacy MRMS GRIB preprocessing into daily Zarr stores, with grid alignment, timestamp normalization, quality metadata, and restart constraints.
tags: [mrms, precipitation, preprocessing, zarr, legacy]
verified:
  - by: openwiki/0.9.0
    at: 2027-01-01T05:25:58.978Z
sources:
  - id: openwiki-source-e66fd2a8108f9006728c7231
    resource: repo://_old_code_to_refactor/hpc/__directories.sh
  - id: openwiki-source-1c9a863a881fb1372313da4f
    resource: repo://_old_code_to_refactor/hpc/__utils.py
  - id: openwiki-source-07e449fff0127d77cc6d82e9
    resource: repo://_old_code_to_refactor/hpc/_da_cmbn_to_dly_ncs_frmtd_for_RainyDay.py
  - id: openwiki-source-65e24ca074df0569b928bae1
    resource: repo://_old_code_to_refactor/hpc/_da2_resampling_to_same_tstep.py
  - id: openwiki-source-ad23a55cea0b69e88c721eaf
    resource: repo://_old_code_to_refactor/hpc/_i_extract_mrms_at_gages.py
  - id: openwiki-source-dbf2297042fa43b1d2a26338
    resource: repo://_old_code_to_refactor/hpc/ab_unzip_mrms_grib_nssl.sh
  - id: openwiki-source-174450642d1137d72cf66546
    resource: repo://_old_code_to_refactor/hpc/da_cmbn_to_dly_ncs_frmtd_for_RainyDay.sh
  - id: openwiki-source-2e674159b17d0309113e2e99
    resource: repo://src/hydro_fetch/product/emit.py
generated: { by: "omp", at: "2027-01-01T05:25:58.978Z" }
---

# Building daily MRMS products

## Ownership and execution

This is the legacy HPC pipeline under `_old_code_to_refactor/hpc`, not an installed package command. `da_cmbn_to_dly_ncs_frmtd_for_RainyDay.sh` activates `mrms_processing`, loads GCC/OpenMPI/ecCodes/Miniforge, and passes a date and directories to `_da_cmbn_to_dly_ncs_frmtd_for_RainyDay.py`. Its array spans days 1–366 and loops over 2024–2025; the configured lower bound is 20240927, and today and later dates are excluded.

Despite the NetCDF-oriented filename, active export writes `<YYYYMMDD>.zarr` with `mode="w"`, automatic dimension chunks, and Blosc Zstandard level 5 with shuffle for `rainrate`. The NetCDF export is commented out. `__directories.sh` currently routes full-resolution daily stores to scratch, while consolidated downstream products live under project data.

This is a direct xarray export, not a canonical product emitted by `hydro_fetch.product.emit`. The `.zarr` suffix alone does not imply the package's product identity or provenance record.

## Input and restart decisions

- Dates containing `NULL` exit successfully, covering day 366 in non-leap years. An empty input list also exits successfully without a product.
- Inputs combine date-matching Mesonet and NSSL GRIB files. `__utils.use_quantized_data` defaults to false. Enabling it only adds NetCDF filenames: the active non-GRIB branch aborts rather than processing the historical quantized data.
- The daily writer matches unpacked `.grib2`, not `.gz`. `ab_unzip_mrms_grib_nssl.sh` is a separate array wrapper that runs `gunzip` in the raw NSSL directory for each matching date; its configured years are 2001–2011, not those of the daily-writer wrapper.
- `overwrite_all=False` skips dates recorded as processed. The lookup matches the same month/day across existing years; `reprocess_last_existing_indate=True` removes the latest matching date from the skip list. Thus the default reprocesses the most recent existing year for each month/day, not simply the newest store globally.
- The script requires at least one Mesonet GRIB somewhere in its input directory even for an NSSL-only processing date: the lexicographically last Mesonet file supplies the modern reference grid before data are opened.

## GRIB ingestion and grid normalization

The first GRIB iteration validates the complete file list with cfgrib. An EOF error triggers a Mesonet gzip redownload attempt; an invalid gzip response causes deletion of the downloaded archive and original file. Other indexing exceptions are printed and omitted from the valid-file list. This is not a comprehensive retry service: acquisition and filesystem prerequisites still matter.

Each valid dataset is sorted spatially. Differing coordinate labels are replaced with modern-grid labels; explicit length checks attempt to reject missing spatial coordinates. This is coordinate reassignment, not interpolation or conservative remapping. The datasets are concatenated over time, `unknown` becomes `rainrate`, coordinates become float32, and metadata declares UTC, mm/hour, east longitudes, and center-referenced source cells.

## Daily time and quality contract

`process_for_rainyday` sorts time and space and infers the modal interval. It accepts two- or five-minute cadence, with minute-divisibility fallbacks. It stores `time_step_min` and `time_step_original_min`; mixed intervals or a duration other than 24 hours mark completeness false. Incomplete days are reindexed from midnight over a full day at the inferred cadence, leaving absent records as NA and listing them in `missing_timesteps_filled_with_NA_values`.

The code uses the literal interval label `proceeding`. Its generic conversion branch shifts `preceding` timestamps back by one interval; GRIB metadata is already marked `proceeding`. Do not infer an independent validation of source timestamp semantics from that label.

The final spatial conversion shifts modern cell centers half a cell north and west to upper-left coordinates. Negative rainfall and values at least 9000 become NaN, so missing observations and out-of-domain fill values are not distinguished in the exported field. Warning entries become top-level attributes, source metadata becomes a string, and rainrate metadata declares `mm/hr` and NaN fill values. `remove_vars` subsequently removes configured coordinates and the `source` and `problems` attributes; the generated diagnostic `problems` string is therefore not retained as an export guarantee.

## Downstream boundary and prerequisites

Temporal normalization reads `time_step_min`, derives duration from time count and interval, and resamples to its target cadence. Preserve that metadata when moving or rebuilding daily products; file existence alone does not prove a complete or usable day.

The later gage-area extraction is not a direct reader of these raw daily outputs: it expects daily stores with a `bias_corrected` coordinate, clips to the buffered gage bounds, and writes separate precipitation and QAQC Zarr stores.

Before operational use, reconcile the hard-coded project/scratch roots and historical `scripts/hpc/` layout with this repository's `_old_code_to_refactor/hpc/` location, supply the external GRIB archive and compatible legacy environment, and review scheduler/account/date settings. These pages document source behavior, not an executed cluster deployment.

## Related workflows

- [Legacy HPC execution](../operations/legacy-hpc-execution.md)
- [Precipitation acquisition](precipitation-acquisition.md)
- [Temporal normalization and bias correction](temporal-normalization-and-bias-correction.md)
