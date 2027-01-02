---
type: integration
title: Gage extraction and SWMM rainfall inputs
description: Follows normalized MRMS and AORC grids into gage-area stores, nearest-cell watershed series and SWMM rainfall files, with spatial, temporal and column-identity caveats.
tags: [mrms, aorc, gis, swmm, rainfall]
verified:
  - by: openwiki/0.9.0
    at: 2027-01-02T05:57:08.904Z
sources:
  - id: openwiki-source-828e147ffd4218bc88d6e77d
    resource: repo://_old_code_to_refactor/from_multidriver_swg/_b_gen_wshed-precip-tseries-from-mrms.py
  - id: openwiki-source-44430ab12e80984d026cc27f
    resource: repo://_old_code_to_refactor/from_multidriver_swg/_paths.py
  - id: openwiki-source-5b2014db34bf61e6cec33af3
    resource: repo://_old_code_to_refactor/from_multidriver_swg/README.md
  - id: openwiki-source-ad23a55cea0b69e88c721eaf
    resource: repo://_old_code_to_refactor/hpc/_i_extract_mrms_at_gages.py
  - id: openwiki-source-bec148ad02516240d91fb80d
    resource: repo://_old_code_to_refactor/hpc/i_extract_mrms_data_at_gages.sh
  - id: openwiki-source-cd5c6f59ac6b5e2aae5e4f8c
    resource: repo://_old_code_to_refactor/local/a2_create_mrms_vs_gage_csv.py
  - id: openwiki-source-04c24cab9b3799448fda83a0
    resource: repo://docs/python/deliver.md
  - id: openwiki-source-93e6971d9eb68b6074840b4d
    resource: repo://src/hydro_fetch/delivery/deliver.py
  - id: openwiki-source-914226a9eab443e01dbd49e9
    resource: repo://src/hydro_fetch/delivery/swmm_series.py
generated: { by: "omp", at: "2027-01-02T05:57:08.904Z" }
---

# Gage extraction and SWMM rainfall inputs

## Product chain

The cluster extractor `_i_extract_mrms_at_gages.py` reduces normalized daily MRMS stores to a gage-area grid. The absorbed `_b_gen_wshed-precip-tseries-from-mrms.py` consumes its yearly rainfall and QAQC stores plus local AORC, builds spatial associations, and writes model-input products. These are standalone legacy scripts, not a callable SWMM integration API. The absorption record explicitly includes SWMM rainfall formatting in hydro-fetch's producer scope.

## Gage-area extraction is a bounding-box operation

The extractor accepts input MRMS directory, reference directory, gage shapefile, output directory and optional year as positional arguments. It buffers gages by 2,500 in their source CRS units, transforms the result to EPSG:4326 and clips each daily grid to the combined bounding box, adding 360 to longitude bounds. This is not extraction of one interpolated value per gage.

Before processing, it checks duplicate latitude/longitude coordinates and takes coordinate arrays from the first nonduplicate dataset. Problematic daily coordinates are replaced with those reference arrays. It also captures a bias-corrected dataset as a variable-structure template and fills absent variables on uncorrected days with NaNs. Missing usable reference datasets are not handled as a validated input case; the implementation assumes they exist.

Time-bearing fields are concatenated on `time`; other fields gain a `date` coordinate and become a separate QAQC product. Outputs are `{year}_mrms_at_gages.zarr` and `{year}_mrms_at_gages_qaqc.zarr`, both written with overwrite mode. The wrapper derives a year from the SLURM array index and, on index 1, additionally invokes the script without a year to attempt all-year consolidation. That is not a dependency barrier proving the other array jobs are finished.

## Subcatchments to grid cells

The watershed script loads all matching rainfall stores on `time` and QAQC stores on `date`, plus `f_aorc_data`. Longitude coordinates above 180 are shifted by -360. QAQC daily totals feed hexbin comparisons separately from rainfall time series.

Spatial association proceeds in two stages:

1. Form subcatchment centroids and a full MRMS latitude/longitude point grid. Reproject the grid points to EPSG:2284 and use `sjoin_nearest` against the centroids. The subcatchment CRS must already be compatible: the function does not reproject those centroids.
2. Reproject selected MRMS points and AORC points to EPSG:2284 and find AORC neighbors of the selected MRMS cells. The script exits if the resulting AORC coordinate rows contain duplicates.

This is **nearest-cell assignment**, not polygon integration or area-weighted watershed averaging. The series function later computes `rain_mean` as an unweighted mean over selected unique grid-cell series, skipping missing values. Subcatchment area is not a weight.

## Series, identity and temporal behavior

For each selected coordinate, `create_time_series` selects `rainrate` exactly, drops missing rain values, removes duplicate rows and sorts timestamps. It concatenates these series as columns and adds `rain_mean`. Where a `bias_corrected` coordinate exists, it verifies that status series agree across selected cells and exits on disagreement; one common status column is then attached.

AORC and MRMS are exported to **separate** CSVs. The commented alternative AORC loading line is not an active temporal gap-fill pipeline. There is no active merge that fills missing MRMS timestamps with AORC in this script.

The subcatchment mapping CSV uses the selected-row index as `raingage_id`; do not assume it is a physical station identifier. Output paths are declared by the absorbed `_paths.py`, including `mrms_rainfall.csv`, `aorc_rainfall.csv` and the SWMM filename template.

## SWMM rainfall serialization and known hazard

The active export divides rainfall values by 25.4, converting mm/hr to in/hr. It writes one `.dat` file per column with two semicolon-comment header lines, followed by tab-separated date (`MM/DD/YYYY`), time and precipitation value, without a station column or column header. Only positive values remain. This describes the actual export, not the different station/year/month/day layout quoted in the script comment.

The export selects **all** columns as gage IDs, including `rain_mean` and potentially boolean `bias_corrected`. It therefore writes a mean-as-gage file and can convert status flags into spurious rainfall. A downstream reader must distinguish grid-cell columns from metadata rather than infer that every `.dat` corresponds to a valid gage. This defect is recorded in the absorption README as well as visible in the code.

## Installed SWMM delivery starts from a point product

The installed `swmm_time_series` form accepts `use="rainfall"` with an existing canonical `time_series` product holding one feature per gage. It does not select cells or create that product from a grid. It writes one file per variable and feature, with a header describing how to configure the rain gage. Unlike the legacy positive-only export, it writes explicit zero rows for dry intervals, and refuses unresolved missing readings. It moves interval-end stamps to interval starts so SWMM applies each value for one recording interval. The operator enters the header settings in the model; SWMM does not read them from the file.

The separate `use="water_level"` contract requires the recorded vertical datum to match the model datum. A `.dat` extension does not make rain-gage, water-level and legacy exports interchangeable. See [Model product delivery](model-product-delivery.md) for both installed contracts.

## Separate gage-event comparison

`local/a2_create_mrms_vs_gage_csv.py` is a validation/export branch, not the SWMM formatter. It loads MRMS/reference point CSVs, assigns UTC to their times and requires the observed gage event timestamps to be UTC. Per gage, it backfills onto a one-minute grid, averages into 15-minute bins and converts rate to depth with `rate * 15/60 / 25.4`. It joins gage events, removes rows without an event ID and exports MRMS-versus-gage and reference-versus-gage CSVs. This rate-to-depth conversion differs intentionally from the SWMM rate conversion.

## Related pages

- [System scope](../architecture/scope-and-data-flow.md)
- [Precipitation acquisition](../workflows/precipitation-acquisition.md)
- [Quality control and aggregates](../workflows/quality-control-and-aggregates.md)
- [Coastal water levels](../workflows/coastal-water-levels.md)
