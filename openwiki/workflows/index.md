# Files

- [Coastal water levels, tides, and surge characterization](coastal-water-levels.md) - Describes the hard-coded Sewells Point CO-OPS downloader, partial-product handling, UTC surge products, SWMM export and hourly-versus-six-minute characterization, separating retained event selection.
- [Building daily MRMS products](mrms-daily-preprocessing.md) - Legacy MRMS GRIB preprocessing into daily Zarr stores, with grid alignment, timestamp normalization, quality metadata, and restart constraints.
- [Acquiring MRMS and AORC precipitation](precipitation-acquisition.md) - Provider-specific legacy precipitation retrieval paths, their active date ranges, local products, download guards, and AOI-clipped AORC behavior.
- [Quality control, aggregation, and comparison products](quality-control-and-aggregates.md) - Scientific correction diagnostics, rainfall aggregation units, legacy format mismatches, and local gage and reference comparisons.
- [Temporal normalization and reference-based correction](temporal-normalization-and-bias-correction.md) - Legacy daily MRMS cadence normalization, hourly reference correction and filling, diagnostics, persistence, and failure hazards.
