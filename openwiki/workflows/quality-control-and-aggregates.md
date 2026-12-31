---
type: workflow
title: Quality control, aggregation, and comparison products
description: Scientific correction diagnostics, rainfall aggregation units, legacy format mismatches, and local gage and reference comparisons.
tags: [qaqc, precipitation, aggregation, legacy, verification]
verified:
  - by: openwiki/0.9.0
    at: 2026-11-20T07:39:11.002Z
sources:
  - id: openwiki-source-c56d5a8dfeb0d9ff564c3488
    resource: repo://_old_code_to_refactor/from_multidriver_swg/_c_gen_ncei_hrly_and_daily_data.py
  - id: openwiki-source-44430ab12e80984d026cc27f
    resource: repo://_old_code_to_refactor/from_multidriver_swg/_paths.py
  - id: openwiki-source-e66fd2a8108f9006728c7231
    resource: repo://_old_code_to_refactor/hpc/__directories.sh
  - id: openwiki-source-1c9a863a881fb1372313da4f
    resource: repo://_old_code_to_refactor/hpc/__utils.py
  - id: openwiki-source-71fa59864d1be78d25063e4d
    resource: repo://_old_code_to_refactor/hpc/_da3_qaqc_resampling.py
  - id: openwiki-source-dcefdaae9ac4e316ecbd7ad3
    resource: repo://_old_code_to_refactor/hpc/_da3b_qaqc_preprocessing.py
  - id: openwiki-source-b6a2f56aed9a4077efb09069
    resource: repo://_old_code_to_refactor/hpc/_db_resampling_to_hourly_and_daily_timesteps.py
  - id: openwiki-source-42c31666a44c8f1be95b37d9
    resource: repo://_old_code_to_refactor/hpc/_dc_combining_daily_totals_in_annual_netcdfs.py
  - id: openwiki-source-07459417ddad28c8fd8ab7f1
    resource: repo://_old_code_to_refactor/hpc/_ha_generate_annual_statistics_netcdfs.py
  - id: openwiki-source-af5686ffd410cd5714a96335
    resource: repo://_old_code_to_refactor/hpc/_ha2_generate_annual_statistics_netcdfs_stageIV.py
  - id: openwiki-source-762c3e762e2c459c6c979a79
    resource: repo://_old_code_to_refactor/local/a0_qaqc_bias_corrected_mrms_data.py
  - id: openwiki-source-ceda3f46cce5973c24a14397
    resource: repo://_old_code_to_refactor/local/d_compare_gaga_vs_mrms_events_vs_stageIV.py
generated: { by: "omp", at: "2026-11-20T07:39:11.002Z" }
---

# Quality control, aggregation, and comparison products

## Scientific QAQC is not software testing

The legacy scripts assess rainfall products and scientific comparisons. A CSV success field, plot, or annual total does not establish package correctness or a complete observation record. Software verification belongs in [verification and release](../development/verification-and-release.md); correction mechanics are covered by [temporal normalization and bias correction](temporal-normalization-and-bias-correction.md).

## Correction diagnostics and state

`_da3_qaqc_resampling.py` consolidates `da2_resampling_*.csv` performance records and `qaqc_of_daily_fullres_data_*.csv` records when processing the configured starting year. Other year jobs read the consolidated performance CSV, creating an ordering dependency on that first job. Export-success fields select the dates used to identify year/month groups.

Within those months, the script opens daily products, skips days whose first `bias_corrected` coordinate is false, and extracts only data variables without a time coordinate. These diagnostics are not an archive of every uncorrected day. Daily scratch Zarrs are combined into monthly scratch stores and then `_qaqc_of_resampled_data_<year>.zarr`, with intermediate stores removed. Duplicate spatial coordinates are handled by assigning coordinates from the first duplicate-free daily diagnostic dataset, not by recomputing the scientific field; the code requires such a reference dataset to exist.

`_da3b_qaqc_preprocessing.py` is an older consumer: it expects a single `_qaqc_of_resampled_data.nc` via h5netcdf, not those yearly Zarrs. It groups diagnostics by year, calendar month, or year-month and computes sum/min/max/mean and 0.1/0.5/0.9 quantiles. Its Stage IV template call supplies only one argument to `process_dans_stageiv`, whereas the current helper requires both source and target. These stages are not a seamless executable chain.

## Rate to depth: aggregation semantics

`_db_resampling_to_hourly_and_daily_timesteps.py` expects `<date>.nc`, opens only `rainrate`, and resets auxiliary coordinates. That conflicts with the currently configured consolidated Zarr outputs; an explicit format handoff is required.

For input rates in mm/hour, hourly `mean(skipna=True)` is relabeled total hourly precipitation in mm. For complete evenly spaced samples covering one hour, the numerical mean rate equals one-hour depth. It then multiplies hourly values by 24 and takes a daily mean, labeling the result mm. With complete 24-hour coverage this equals the sum of hourly depths. With missing observations, both means use the available values: neither operation enforces complete coverage, and the daily operation can extrapolate observed hours rather than sum only observed rainfall. Hourly output passes through scratch Zarr to compressed NetCDF; daily output is compressed NetCDF, and a per-date CSV records errors and success.

`_dc_combining_daily_totals_in_annual_netcdfs.py` intends to concatenate daily NetCDFs through scratch Zarr into annual NetCDF and retain daily files by default. Its active `lst_all_ncs` is a pattern string, however, and the subsequent loop iterates characters instead of glob results. Do not treat annual concatenation as operationally verified.

## Annual comparisons

`_ha_generate_annual_statistics_netcdfs.py` averages daily depths by year, multiplies by 365 or 366, and labels mm/year. It excludes 2012–2014 when quantized input is disabled. This estimates a full-year depth from the available-day mean, not necessarily the observed sum.

The Stage IV counterpart shifts timestamps back one hour, masks negative and at-least-9000 values, averages hourly values by year, and scales by hours in the year. It converts spatial labels to east longitudes and common latitude/longitude names before exporting via scratch Zarr to NetCDF. Both annual scripts use divisibility by four for leap years and import `return_chunking_parameters`; that helper is commented out in the current `__utils.py`, so these historical commands require reconciliation before execution.

## Local comparison paths

- `local/a0_qaqc_bias_corrected_mrms_data.py` reads diagnostic Zarrs and compares corrected, uncorrected, and reference daily totals after sums by year and year-month. Hexbin plots support visual comparison against the one-to-one relationship. Its data root is a hard-coded Windows path.
- `local/d_compare_gaga_vs_mrms_events_vs_stageIV.py` inner-joins prepared gage/MRMS and gage/Stage IV event tables, masks readings at least 10 inches, and sums event/gage groups with at least four nonmissing samples. It produces difference histograms, selected event time series, and spatial comparisons; selected gages/events and a LaTeX plotting requirement are embedded in the script. These are analysis choices, not automatic acceptance thresholds.
- The absorbed NCEI script reads externally supplied daily and hourly station CSVs, normalizes `HPCP` to `PRCP`, and retains stations whose endpoint-year difference is strictly greater than the global minimum record length. Its function's `cutoff` argument does not control that comparison. A plotting helper regularizes cadence with zeros, filters nonpositive rainfall and the 999.99 flag, and plots annual rainfall and gaps between wet observations. Defining that helper does not itself run those plots. `_paths.py` flags the hourly input alias as an unresolved mismatch between multi-station daily and single-airport hourly holdings.

Resolve data provenance, units, observation coverage, path configuration, and format compatibility before interpreting any comparison as a scientific validation. For model-facing exports see [watershed and SWMM rainfall](../integrations/watershed-and-swmm-rainfall.md); for cluster execution see [legacy HPC execution](../operations/legacy-hpc-execution.md).
