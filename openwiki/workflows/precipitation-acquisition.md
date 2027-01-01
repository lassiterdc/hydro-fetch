---
type: workflow
title: Acquiring MRMS and AORC precipitation
description: Provider-specific legacy precipitation retrieval paths, their active date ranges, local products, download guards, and AOI-clipped AORC behavior.
tags: [precipitation, mrms, aorc, acquisition, legacy]
verified:
  - by: openwiki/0.9.0
    at: 2027-01-01T05:25:58.978Z
sources:
  - id: openwiki-source-8c9825890d580fe47036da2d
    resource: repo://_old_code_to_refactor/from_multidriver_swg/_a2_dwnld_aorc_pre_mrms.py
  - id: openwiki-source-44430ab12e80984d026cc27f
    resource: repo://_old_code_to_refactor/from_multidriver_swg/_paths.py
  - id: openwiki-source-e66fd2a8108f9006728c7231
    resource: repo://_old_code_to_refactor/hpc/__directories.sh
  - id: openwiki-source-07e449fff0127d77cc6d82e9
    resource: repo://_old_code_to_refactor/hpc/_da_cmbn_to_dly_ncs_frmtd_for_RainyDay.py
  - id: openwiki-source-d4d75e60b6e6ddd867a59be2
    resource: repo://_old_code_to_refactor/hpc/aa_download_mrms_nssl.sh
  - id: openwiki-source-dbf2297042fa43b1d2a26338
    resource: repo://_old_code_to_refactor/hpc/ab_unzip_mrms_grib_nssl.sh
  - id: openwiki-source-7bac7d65137bce1759654f1f
    resource: repo://_old_code_to_refactor/hpc/b_download_mrms_quantized_netcdf.sh
  - id: openwiki-source-bd31a52c93ab2b7ee563741a
    resource: repo://_old_code_to_refactor/hpc/c_download_mrms_mesonet.sh
  - id: openwiki-source-ac728d16e9feea37bb9b4dad
    resource: repo://_old_code_to_refactor/hpc/d_download_AORC.sh
  - id: openwiki-source-d564ae4c87d55c723425bd57
    resource: repo://docs/limits.md
  - id: openwiki-source-6f3c3d24b9af0b446f8b20c5
    resource: repo://src/hydro_fetch/acquisition/input.py
  - id: openwiki-source-64eebaff0987414de4ff480d
    resource: repo://src/hydro_fetch/acquisition/transfer.py
  - id: openwiki-source-a576f0803fb85ccd624ace8e
    resource: repo://src/hydro_fetch/product/options.yaml
  - id: openwiki-source-9b6f15cd798abd8529225723
    resource: repo://src/hydro_fetch/query/span.py
generated: { by: "omp", at: "2027-01-01T05:25:58.978Z" }
---

# Acquiring MRMS and AORC precipitation

## Choose the acquisition path

These scripts are legacy workflows, not a unified downloader API. HPC shell scripts share `__directories.sh` and `__utils.sh`; the absorbed multidriver script uses `_paths.py` and `_local_utils.py`. They produce different artifacts and do not provide a common integrity or retry contract.

For a new Python workflow fetching known source files, use `hydro_fetch.acquisition.transfer`: its S3, HTTP, and local sources expose file listings, and `fetch_files` retrieves the listed files. To reopen a recorded input, `hydro_fetch.acquisition.input.open_input` takes a caller-supplied reader and can cut the dataset to a rectangle in grid coordinates. Use the legacy routes below for their provider-specific dates, archive handling, and AORC output layouts; the file API is not a drop-in replacement for those workflows.

Coverage planning is separate from byte transfer. A coverage listing records the source's answer per UTC day: published, not published, or unknown. The query uses the dataset's first day, accepted losses and the quantity's closing-file rule to determine which files to await or read. A `next_day` closing file can be needed without adding a day to the requested product. These rules do not discover or download source data. The shipped registry has no datasets, so neither MRMS nor AORC is selectable in a stock project.

| Path | Active selection | Local artifact |
| --- | --- | --- |
| NSSL MRMS reanalysis | Array 1–11 maps to 2001–2011 | Annual tar extraction, then daily gzip decompression |
| Mesonet MRMS | 2024–2025, dates from 20240927 through yesterday | Individual uncompressed `.grib2` files |
| Quantized Mesonet | 2012–2014, every minute of each valid day | `a2m_YYYYMMDDHHMM.nc` |
| HPC AORC | Array 1–2 with start year 2024 | Full 2024 and 2025 Zarr trees |
| Absorbed AOI AORC | `range(1979, 2024)` | Clipped `aorc.zarr`, covering requested years 1979–2023 |

## MRMS archive mechanics

`aa_download_mrms_nssl.sh` retrieves `MRMS_PrecipRate_<year>.tar` from the Open Science Data Cloud object store using `wget -c --no-check-certificate`, extracts it, then removes the tar. There is no conditional guard around extraction or removal. Certificate verification is explicitly disabled. `ab_unzip_mrms_grib_nssl.sh` maps day-of-year array entries to dates across 2001–2011 and runs `gunzip` on matching date-stamped gzip files when any exist.

`c_download_mrms_mesonet.sh` constructs the Iowa State archive URL `<year>/<month>/<day>/mrms/ncep/PrecipRate/`, derives a sorted unique filename list from the fetched listing, and streams each missing `.grib2.gz` through `gunzip` into its uncompressed filename. Existence of the uncompressed file skips acquisition; no size, checksum, or GRIB parse check is performed here. A pipeline failure prints an error and continues, but does not remove the destination created by shell redirection. Consequently a failed/partial file can be skipped on the next run. The script does not enable `pipefail`, so pipeline status is not an independent check of each command.

The quantized downloader requests `raster2netcdf.py` with `prod=mrms_a2m` at one-minute intervals and skips existing names. After either branch it runs `find -size -2k -delete`, which tests size in rounded-up KiB units rather than validating the content or retrying immediately. Its working-directory construction concatenates `repo` with an already absolute `raw_mrms_quantized` path from `__directories.sh`; review that defect before use. Acquisition does not establish downstream support: daily preprocessing disables quantized data by default and its active non-GRIB branch aborts.

## Full-tree AORC on HPC

`d_download_AORC.sh` loads `awscli`, enters `raw_aorc`, and anonymously synchronizes `s3://noaa-nws-aorc-v1-1-1km/<YEAR>.zarr/` into `./data/<YEAR>.zarr/`. The extra `data/` component matters when configuring consumers. A remote recursive listing reports total bytes; a background loop prints local disk usage every minute until sync returns. Neither report compares local and remote contents. The script prints completion timing after stopping the monitor, without a script-level success guard around `aws s3 sync`.

## AOI-clipped AORC from the absorbed workflow

`_a2_dwnld_aorc_pre_mrms.py` opens anonymous S3 maps for an exclusive-end year range. With `current_year=2024`, the active call requests 1979–2023, not 2024 and not a dynamically current year. It selects `APCP_surface`, renames it `rainrate`, buffers the gage geometries by 2500 **in their existing CRS units**, then reprojects the buffered geometry to the raster CRS and clips its bounding box. This is a rectangular subset, not polygon masking; the buffer cannot be assumed to mean metres without checking the input CRS. If the minimum longitude is negative, the script adds 360 to the entire longitude coordinate.

The active write uses overwrite mode, consolidated Zarr metadata, and chunks of 720 time records × 2 latitude × 3 longitude cells. Historical separate pre-MRMS and 2012–2014 writes are commented out, but final inspection statements still open those separate stores, so the script may fail after successfully writing the combined store if they are absent.

`_paths.py` resolves its root from `MULTIDRIVER_SWG_LEGACY_ROOT`, otherwise two directories above the current working directory. `HRSD_GAGE_DIR` supplies the directory prefix for `rain_gages.shp` and must include an appropriate separator because it is concatenated directly. Without configuration it is a placeholder, not a bundled AOI.

## Operational handoff

Reconcile external roots, historical script layout, scheduler accounts, provider access, and environments before running. Preserve source-specific filenames for [daily MRMS preprocessing](mrms-daily-preprocessing.md). For reference-grid and temporal integration, see [temporal normalization and bias correction](temporal-normalization-and-bias-correction.md); for launch assumptions see [legacy HPC execution](../operations/legacy-hpc-execution.md). No live provider downloads were exercised to produce this page.
