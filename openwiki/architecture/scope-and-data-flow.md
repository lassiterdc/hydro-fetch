---
type: architecture
title: System scope and hydrologic data flow
description: Maps project planning, acquisition, product writing and delivery, and distinguishes them from the historical hydrologic scripts and their consumers.
tags: [architecture, hydrology, legacy, data-flow]
verified:
  - by: openwiki/0.9.0
    at: 2027-01-02T05:57:08.904Z
sources:
  - id: openwiki-source-be2bb014ab8f008d5bce1a23
    resource: repo://_old_code_to_refactor/from_multidriver_swg/_a_dwnld_and_process_water-level-data.py
  - id: openwiki-source-8c9825890d580fe47036da2d
    resource: repo://_old_code_to_refactor/from_multidriver_swg/_a2_dwnld_aorc_pre_mrms.py
  - id: openwiki-source-828e147ffd4218bc88d6e77d
    resource: repo://_old_code_to_refactor/from_multidriver_swg/_b_gen_wshed-precip-tseries-from-mrms.py
  - id: openwiki-source-44430ab12e80984d026cc27f
    resource: repo://_old_code_to_refactor/from_multidriver_swg/_paths.py
  - id: openwiki-source-5b2014db34bf61e6cec33af3
    resource: repo://_old_code_to_refactor/from_multidriver_swg/README.md
  - id: openwiki-source-e66fd2a8108f9006728c7231
    resource: repo://_old_code_to_refactor/hpc/__directories.sh
  - id: openwiki-source-ad23a55cea0b69e88c721eaf
    resource: repo://_old_code_to_refactor/hpc/_i_extract_mrms_at_gages.py
  - id: openwiki-source-d564ae4c87d55c723425bd57
    resource: repo://docs/limits.md
  - id: openwiki-source-06b65fc9252bf5deb7a0dbed
    resource: repo://docs/python/change-time-step.md
  - id: openwiki-source-05ccef8d4cf1698187f20464
    resource: repo://pyproject.toml
  - id: openwiki-source-e4fcd69c842c7e54a807f33e
    resource: repo://src/hydro_fetch/acquisition/checked_store.py
  - id: openwiki-source-b571edc77610f1c5899ec8bc
    resource: repo://src/hydro_fetch/acquisition/command.py
  - id: openwiki-source-6f3c3d24b9af0b446f8b20c5
    resource: repo://src/hydro_fetch/acquisition/input.py
  - id: openwiki-source-f2391ed19aa5b23d95612bc6
    resource: repo://src/hydro_fetch/acquisition/records.py
  - id: openwiki-source-64eebaff0987414de4ff480d
    resource: repo://src/hydro_fetch/acquisition/transfer.py
  - id: openwiki-source-93e6971d9eb68b6074840b4d
    resource: repo://src/hydro_fetch/delivery/deliver.py
  - id: openwiki-source-58817e6c0ff9c86c20715d10
    resource: repo://src/hydro_fetch/equivalence/corpus_record.py
  - id: openwiki-source-756f798048e21e02e4859735
    resource: repo://src/hydro_fetch/orchestration/steps.py
  - id: openwiki-source-2e674159b17d0309113e2e99
    resource: repo://src/hydro_fetch/product/emit.py
  - id: openwiki-source-c8c163641d8259a23babb8e2
    resource: repo://src/hydro_fetch/query/command.py
generated: { by: "omp", at: "2027-01-02T05:57:08.904Z" }
---

# System scope and hydrologic data flow

## Legacy workflows and installable infrastructure

The package declares no console script. Run `python -m hydro_fetch.query.command` to resolve a project against coverage listings, save the request and optionally report what existing stores can supply. The query command neither retrieves data nor writes products. This checkout also has an acquisition command, but the acquisition stage is not released and neither command turns a source into a product. The historical workflows below live under `_old_code_to_refactor/`; treat them as research implementations, not as a supported package API.

## Installable data boundaries

- **Source discovery to raw store.** In this checkout, `python -m hydro_fetch.acquisition.command look-up` asks a dataset adapter and saves coverage and file listings. Feed the coverage to the query command; acquisition `plan` then reads the saved request and file listings and plans for published days not supplied by derived stores. `fetch` retrieves planned units and records their files. The transport supports S3, the web and local disk. The raw store keeps numbered retrieval records separately from the bytes they describe.
- **Raw store or product to processing.** `open_input` resolves retrieval records or a product in a named store. For raw inputs it selects files for the requested days and passes their paths and facts to the reader; for a product it passes the artifact path and returns the sidecar as facts. An optional rectangle cuts the opened grid. Not all source reads follow this generic pattern: AORC's `CheckedStore` serves planned Zarr keys from retrieved files and refuses missing or unplanned parts instead of treating them as fill.
- **Processing to product.** The caller owns source-to-product processing and passes its result to `hydro_fetch.product.emit.emit`. The writer validates the artifact against the package profile, then writes it and its provenance sidecar. It takes the origin and run context explicitly, using retrieval metadata or the records of parent artifacts rather than inferring provenance from project configuration or logs. The raw-store retrieval record and product sidecar are distinct contracts. The registry supports three MRMS rainfall datasets, AORC rainfall and three NOAA tide-station datasets, but lists no method that corrects one rainfall product by another.
The historical flows below do not write through `emit`.

- **Product to product or comparison.** `aggregate` makes a new product from existing parent products using resolved resampling steps. `align` maps a variable to a second product's time axis and grid without writing an artifact. Neither is a raw-source decoder.

- **Product to consumer.** `deliver` opens a canonical product, applies the requested form's unit and clock settings and any applicable missing-reading treatment, then writes the result through `emit` with the canonical product as its parent.

## Migration evidence

The equivalence tooling records the legacy corpus as source line ranges in a manifest. This is migration and verification infrastructure, not a runtime stage in precipitation or water-level processing.

## Producer and consumer boundaries

The absorption record assigns acquisition and preprocessing of observed hydrologic inputs to hydro-fetch; stochastic weather generation remains with `multidriver-swg`. It explicitly includes watershed rainfall processing and SWMM rainfall formatting. Coastal-water-level acquisition and distributional characterization also belong here, but surge-event selection does not. The copied water-level script physically retains an event-selection tail for context; physical presence is not scope ownership.

The record is evidence of this repository's ownership decision, not proof of runtime correctness or of changes made in another repository. In particular, do not assume the original files have been removed from `multidriver-swg`.

## Artifact flow

```text
MRMS daily normalized stores
  -> hpc/_i_extract_mrms_at_gages.py
  -> yearly gage-area rainfall Zarr + separate daily QAQC Zarr
                                              \
AORC public S3 yearly Zarr                      \
  -> absorbed _a2 downloader -> local aorc.zarr ---> absorbed _b watershed script
                                                   -> nearest-cell/subcatchment mapping
                                                   -> MRMS and AORC rainfall CSVs
                                                   -> SWMM rainfall .dat files

NOAA CO-OPS station products
  -> absorbed _a water-level script
  -> water level minus tide = surge
  -> UTC CSVs, metadata JSON, gage shapefile, SWMM water-level .dat
  -> hourly-versus-six-minute characterization
  -> [retained event-selection tail: multidriver-swg scope]
```

The watershed consumer separates `_qaqc.zarr` from rainfall stores, concatenating the former on `date` and the latter on `time`. It reads AORC independently, assigns subcatchments to nearby MRMS cells, associates AORC cells with those MRMS locations, and emits time series. Thus QAQC is a companion product, not merely console logging. SWMM is an output format here; these scripts do not run the SWMM solver.

NCEI station exploration is a separate branch: the absorption record identifies station QAQC as in scope but records missing acquisition and pending extraction of the consumer-side NCEI preprocessing. Do not infer a completed NCEI acquisition pipeline from that ownership claim.

## State and operational seams

Cluster paths are assembled in `hpc/__directories.sh` from site-specific project and scratch roots. The absorbed scripts instead share `_paths.py`: `MULTIDRIVER_SWG_LEGACY_ROOT` overrides a default based on the interpreter's working directory, while `HRSD_GAGE_DIR` identifies the rain-gage shapefile directory. These are different path systems, not a unified project configuration.

The gage-area extractor overwrites its rainfall and QAQC Zarr outputs; the AORC downloader also writes with `mode="w"`. Stage ordering therefore matters: these legacy consumers open existing stores rather than requesting upstream work through a scheduler. The package has workflow-engine components, but does not expose a supported way to distribute project work across cluster jobs.

## Boundaries that affect consumers

- Watershed output adds `rain_mean` and potentially `bias_corrected` to the rainfall table, but the SWMM export iterates every column. It can therefore emit non-gage files; consumers must not interpret every exported column as a physical gage.
- Water-level acquisition catches product failures separately and can collect incomplete records. Its combined CSVs retain only rows where the required water level and tide are both present.
- The gage shapefile export passes latitude before longitude to `points_from_xy`; do not treat its geometry as verified.
- The absorption record describes legacy defects and incomplete seams. It is not a successful execution report.

## Next reads

- [Quickstart](../quickstart.md): task routing and implementation status.
- [Precipitation acquisition](../workflows/precipitation-acquisition.md): external sources and download paths.
- [Temporal normalization and bias correction](../workflows/temporal-normalization-and-bias-correction.md): upstream MRMS processing.
- [Watershed and SWMM rainfall](../integrations/watershed-and-swmm-rainfall.md): spatial mapping and consumer formats.
- [Coastal water levels](../workflows/coastal-water-levels.md): CO-OPS products and characterization.
- [Legacy corpus records](../development/legacy-corpus-records.md): source ranges and migration evidence.
- [Artifact identity and provenance](../products/artifact-identity-and-provenance.md): product writer and records.
- [Source files and raw store](../workflows/source-files-and-raw-store.md): transfer, retrieval records and input selection.
- [Model product delivery](../integrations/model-product-delivery.md): canonical product to consumer format.
- [Project requests and store verdicts](../workflows/project-requests-and-store-verdicts.md): plan a request and check existing coverage.
- [Product resampling and alignment](../workflows/product-resampling-and-alignment.md): change time steps or align products for comparison.
- [Workflow engine](../operations/workflow-engine.md): step execution and run state.
