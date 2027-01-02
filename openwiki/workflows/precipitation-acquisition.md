---
type: workflow
title: MRMS and AORC precipitation acquisition
description: Compares packaged MRMS retrieval and the AORC checked partial store with historical archive, full-tree, and clipped download workflows.
tags: [precipitation, mrms, aorc, acquisition, legacy]
verified:
  - by: openwiki/0.9.0
    at: 2027-01-02T05:57:08.904Z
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
  - id: openwiki-source-e4fcd69c842c7e54a807f33e
    resource: repo://src/hydro_fetch/acquisition/checked_store.py
  - id: openwiki-source-6f3c3d24b9af0b446f8b20c5
    resource: repo://src/hydro_fetch/acquisition/input.py
  - id: openwiki-source-d70e969bc47b5182d2aba570
    resource: repo://src/hydro_fetch/acquisition/sources/aorc.py
  - id: openwiki-source-493afee0071b0eb2ae3ac978
    resource: repo://src/hydro_fetch/acquisition/sources/mrms_amazon.py
  - id: openwiki-source-3385d48c8c65629e5da125a8
    resource: repo://src/hydro_fetch/acquisition/sources/older_mrms.py
  - id: openwiki-source-64eebaff0987414de4ff480d
    resource: repo://src/hydro_fetch/acquisition/transfer.py
  - id: openwiki-source-a576f0803fb85ccd624ace8e
    resource: repo://src/hydro_fetch/product/options.yaml
  - id: openwiki-source-9b6f15cd798abd8529225723
    resource: repo://src/hydro_fetch/query/span.py
generated: { by: "omp", at: "2027-01-02T05:57:08.904Z" }
---

# MRMS and AORC precipitation acquisition

## Choose the acquisition path

In this checkout, use the [project request and acquisition workflow](project-requests-and-store-verdicts.md) for supported source datasets. The registry supports `mrms_v12` (two-minute rate), `mrms_pass2_1hr` (hourly gauge-corrected amount), `mrms_reanalysis` (2001–2011), and `aorc` (hourly version 1.1). The Iowa State `mrms_v11` adapter exists, but its registry entry is not supported for stock projects. Acquisition stops at source files; it does not emit a canonical rainfall product.

For known files, `hydro_fetch.acquisition.transfer` exposes S3, HTTP, and local sources, and `fetch_files` retrieves listed files. To reopen a recorded input, `hydro_fetch.acquisition.input.open_input` takes a caller-supplied reader and can cut the dataset to a rectangle in grid coordinates.

Coverage planning is separate from byte transfer. A coverage listing records the source's answer per UTC day: published, not published, or unknown. The query uses the dataset's first day, accepted losses and the quantity's closing-file rule to determine which files to await or read. Pass 2 and AORC can need a `next_day` closing file without adding a day to the requested product.

## Packaged MRMS and AORC layouts

- **MRMS v12 and Pass 2:** the Amazon adapter lists matching `CONUS/<product>/<YYYYMMDD>/` GRIB gzip objects and groups them into one unit per UTC day. The adapter allows five minutes for two-minute rates and 65 minutes for hourly Pass 2.
- **MRMS reanalysis:** the NSSL adapter checks each year's tar with HEAD, requires length and modification time, and treats each tar as a unit. The source keeps the archive as a file; the legacy extraction steps below are separate. Its expired-certificate exception is pinned to the archive host and certificate.
- **AORC:** the adapter reads each year's consolidated metadata to locate coordinates and time divisions. For the requested days and region it requires the necessary metadata, coordinates, and `APCP_surface` chunks, keeping original Zarr keys. It refuses a day not held in full or a required key not listed. The read-only `CheckedStore` distinguishes a planned chunk missing on disk from a key outside the plan; neither becomes silent Zarr fill. This is a checked partial source store, not a full-tree sync or a rechunked and clipped output.

## Choose a legacy reproduction path

These scripts use different layouts and have no common integrity or retry contract. HPC shell scripts share `__directories.sh` and `__utils.sh`; the absorbed multidriver script uses `_paths.py` and `_local_utils.py`.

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
