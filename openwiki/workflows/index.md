# Files

- [Coastal water levels, tides, and surge characterization](coastal-water-levels.md) - Describes the historical Sewells Point CO-OPS downloader, partial records, UTC surge products and characterization, and distinguishes legacy SWMM export from delivery of a canonical water-level product.
- [Building daily MRMS products](mrms-daily-preprocessing.md) - Legacy MRMS GRIB preprocessing into daily Zarr stores, with grid alignment, timestamp normalization, quality metadata, and restart constraints.
- [Acquiring MRMS and AORC precipitation](precipitation-acquisition.md) - Provider-specific legacy precipitation retrieval paths, their active date ranges, local products, download guards, and AOI-clipped AORC behavior.
- [Project requests, coverage, and store verdicts](project-requests-and-store-verdicts.md) - How Hydro Fetch validates estate configuration and caller-supplied coverage, saves a portable request, and checks raw and derived stores without running work.
- [Quality control, aggregation, and comparison products](quality-control-and-aggregates.md) - Scientific correction diagnostics, rainfall aggregation units, legacy format mismatches, and local gage and reference comparisons.
- [Fetch, record, and open source files](source-files-and-raw-store.md) - How to stage transfers, publish numbered raw-store records, approve source changes, and reopen an input by day and grid rectangle.
- [Temporal normalization and reference-based correction](temporal-normalization-and-bias-correction.md) - Legacy daily MRMS cadence normalization, hourly reference correction and filling, diagnostics, persistence, and failure hazards.
