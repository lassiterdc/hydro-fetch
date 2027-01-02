# Files

- [Coastal water levels, tides, and surge characterization](coastal-water-levels.md) - Explains packaged NOAA CO-OPS retrieval and how it differs from legacy surge characterization and delivery of canonical water-level products to SWMM.
- [Building daily MRMS products](mrms-daily-preprocessing.md) - Legacy MRMS GRIB preprocessing into daily Zarr stores, with grid alignment, timestamp normalization, quality metadata, and restart constraints.
- [MRMS and AORC precipitation acquisition](precipitation-acquisition.md) - Compares packaged MRMS retrieval and the AORC checked partial store with historical archive, full-tree, and clipped download workflows.
- [Resample canonical products in time and space](product-resampling-and-alignment.md) - Explains how resolved requests drive temporal aggregation and how alignment samples a variable onto another time axis and grid without writing a product.
- [Project requests, coverage, and store verdicts](project-requests-and-store-verdicts.md) - Traces estate configuration, source publication, accepted losses, and store verdicts through a portable request to source-file retrieval demand.
- [Quality control, aggregates, and comparison products](quality-control-and-aggregates.md) - Distinguishes canonical product comparison and result records from scientific QAQC, historical rainfall aggregates, and legacy diagnostics.
- [Fetch, record, and open source files](source-files-and-raw-store.md) - How a source look-up becomes a bounded retrieval plan, a numbered raw-store record, and an input to downstream processing.
- [Temporal normalization and reference-based correction](temporal-normalization-and-bias-correction.md) - Where to use installed time and grid resampling, and how the separate legacy MRMS reference-correction workflow handles data, diagnostics, and failures.
