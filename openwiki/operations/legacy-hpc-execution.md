---
type: operations
title: Legacy execution environments and data lifecycle
description: Explains cluster-specific SLURM launchers, competing path systems, date arrays, restart evidence, log handling and destructive scratch/raw-data cleanup boundaries.
tags: [operations, hpc, slurm, storage, legacy]
verified:
  - by: openwiki/0.9.0
    at: 2027-01-01T05:25:58.978Z
sources:
  - id: openwiki-source-44430ab12e80984d026cc27f
    resource: repo://_old_code_to_refactor/from_multidriver_swg/_paths.py
  - id: openwiki-source-e66fd2a8108f9006728c7231
    resource: repo://_old_code_to_refactor/hpc/__directories.sh
  - id: openwiki-source-c3d1b21fa9b6deaf26779824
    resource: repo://_old_code_to_refactor/hpc/__env-mrms_analysis.yml
  - id: openwiki-source-7d0cd46817563801cee3af36
    resource: repo://_old_code_to_refactor/hpc/__env-mrms_processing.yml
  - id: openwiki-source-096396e9ce879eb66dba53f0
    resource: repo://_old_code_to_refactor/hpc/__utils.sh
  - id: openwiki-source-65e24ca074df0569b928bae1
    resource: repo://_old_code_to_refactor/hpc/_da2_resampling_to_same_tstep.py
  - id: openwiki-source-4fab31df4fec242b2b7e8e0b
    resource: repo://_old_code_to_refactor/hpc/_script_output_monitoring.sh
  - id: openwiki-source-5c2b8dc9912f3e52d9841c64
    resource: repo://_old_code_to_refactor/hpc/da2_resampling_to_same_tstep.sh
  - id: openwiki-source-8d6213d7493b756b63017477
    resource: repo://_old_code_to_refactor/hpc/da3_deleting_scratch.sh
  - id: openwiki-source-d4a177234778f4e6dfa3750c
    resource: repo://_old_code_to_refactor/hpc/g_mrms_delete_raw_data.sh
  - id: openwiki-source-ec88b79dda2c33f1a0d0e090
    resource: repo://_old_code_to_refactor/local/__filepaths.py
  - id: openwiki-source-18e5e34cd35e574fb3b26052
    resource: repo://docs/cluster-image.md
  - id: openwiki-source-14586213345f63fc2ffbcb43
    resource: repo://docs/installation.md
  - id: openwiki-source-d564ae4c87d55c723425bd57
    resource: repo://docs/limits.md
  - id: openwiki-source-fb74be8ef3d312ff1555014b
    resource: repo://src/hydro_fetch/acquisition/claim_check.py
  - id: openwiki-source-e9b6389bb02a516ff45acbcb
    resource: repo://src/hydro_fetch/orchestration/graph.py
generated: { by: "omp", at: "2027-01-01T05:25:58.978Z" }
---

# Legacy execution environments and data lifecycle

## Environment boundaries

For package development, `uv sync --locked --extra test` installs the checkout's locked dependencies. The current package can generate a Snakemake workflow from a work specification and dependency order, but does not yet support distributing a user project across cluster jobs. The [cluster image](../../docs/cluster-image.md) packages the wheel and locked libraries from a named commit for Apptainer; it is not a scheduler or a port of the legacy wrappers. Neither installing the package nor building its image supplies the wrappers' site modules, paths or data layout.

Historical cluster exports are different environments: `__env-mrms_analysis.yml` pins Python 3.8.13 and `__env-mrms_processing.yml` pins Python 3.10.5, including platform-specific build strings. Do not equate them with the current environment. The resampling wrapper loads `gcc openmpi eccodes miniforge`, activates `mrms_processing`, and manually sets executable/library/Python search paths, including a Python 3.11 site-packages path. That mismatch with the historical processing export requires attention before execution. The wrapper also constructs `LD_LIBRARY_PATH` and `PYTHONPATH` using the current `PATH`, not their respective previous values.

## Three path owners

| Surface | Path ownership | Operational consequence |
|---|---|---|
| HPC scripts | `hpc/__directories.sh` associative array | Site-specific project and scratch roots; script paths still point into `scripts/hpc/` under the historical repository layout. |
| Local analysis | `local/__filepaths.py` | Relative `data/` roots for data, plots and geospatial files; paths depend on the launch directory and expected local tree. |
| Absorbed scripts | `from_multidriver_swg/_paths.py` | Root override via `MULTIDRIVER_SWG_LEGACY_ROOT`, otherwise two directories above launch CWD; gage-directory override via `HRSD_GAGE_DIR`. |

Shell wrappers source `__directories.sh` and `__utils.sh` by relative name. Their working directory must resolve these helpers; moving a wrapper without the associated files changes behavior. Paths frequently rely on trailing separators and unquoted shell concatenation.

The directory array separates raw archives, scratch Zarr/CSV/GRIB workspaces, normalized full-resolution products, hourly/daily products, yearly aggregates, gage products and plots. Not all intermediate daily data are durable: `out_fullres_dailyfiles` points into the scratch repository, while the normalized constant-timestep directory and many downstream outputs point into project storage. Classify each resolved path rather than infer retention from a variable name.

## SLURM dispatch and positional contracts

`da2_resampling_to_same_tstep.sh` requests one task, four CPUs and 36,000 MB per CPU for a 48-hour array indexed 1–366. Each array index loops over 2001–2024 and calls `determine_month_and_day`; it dispatches the same day-of-year across years, not one year per task. The helper branches on `YEAR % 4` for leap years and manually builds padded month/day strings. It does not implement general Gregorian-century rules or validate arbitrary day indices, so do not reuse it as a general calendar API.

The Python resampler receives date, raw daily store directory, normalized output directory, scratch Zarr directory, scratch CSV directory and reference directory; an optional seventh argument selects a clipping shapefile. These positional arguments, rather than package configuration objects, are the runtime contract.

## Logs and restart evidence

Wrappers create `_script_outputs/<job-name>` and call a shared archiver. `is_first_array_job` queries `scontrol` for the first array index, defaulting to 1 if parsing fails. Only that selected task moves top-level `.out` files not prefixed by the current master job ID into `_archive`; failures are suppressed. Resampling stdout and stderr both use that output directory with different filename markers. Other wrappers, such as raw deletion, use a separate `_script_errors` directory: inspect each header rather than assume one convention.

`_script_output_monitoring.sh` contains scheduler directives and comments describing desired runtime monitoring and rescheduling, but no executable monitor. It is not a working watchdog.

The Python resampler's restart check is stronger than mere output existence but is not a content checksum. When overwrite is disabled, it reads a per-date performance CSV, checks export status, opens the output store and checks duplicate spatial coordinates. If those checks permit skipping, it exits without recomputation; otherwise it deletes existing output and associated CSVs before rebuilding. Missing input stores also cause exit status 0, so a successful process exit alone does not prove a product was generated. The final `script finished` message follows performance and input-attribute CSV exports; inspect recorded export errors as well as that message.

## Destructive lifecycle boundaries

Do not treat these legacy launchers as safe copy-paste quickstart commands:

- The resampling wrapper removes date-prefix scratch stores before and after each Python invocation, with no success-status guard on the second removal. The Python script also tries to delete matching previous-year intermediates and removes registered temporary stores at the end.
- `da3_deleting_scratch.sh` independently loops over years and recursively removes wildcard-matched scratch entries. Its `DIR` names `rainyday` while activation names `mrms_processing`, another environment inconsistency.
- `g_mrms_delete_raw_data.sh` recursively deletes entire raw NSSL or Mesonet roots by array index, not just validated processed dates. Its completion echo does not verify downstream completeness or backups.

Before any operational run, resolve the actual site paths, inspect expected date coverage and retained performance evidence, and separate temporary data from irreplaceable raw inputs. These scripts contain no transactional handoff tying raw deletion to verified downstream products.

## Check a shared filesystem before using a raw store

The package's raw-store claim probe is separate from the legacy SLURM wrappers. On each of two machines, run `python -m hydro_fetch.acquisition.claim_check run DIR --rank R --starts N` with the same shared probe directory and start count, using ranks `0` and `1`. Then run `python -m hydro_fetch.acquisition.claim_check summary DIR` on one machine. Each start races for a fresh store and leaves the winning claim open. A `supported` result requires one winner per start across the two hosts and at least one observed loss at the hard-link operation. Read the printed verdict: both `supported` and `not supported` exit with status 0. See [Source files and the raw store](../workflows/source-files-and-raw-store.md) for the acquisition workflow.

## Related pages

- [Quickstart](../quickstart.md)
- [Precipitation acquisition](../workflows/precipitation-acquisition.md)
- [MRMS daily preprocessing](../workflows/mrms-daily-preprocessing.md)
- [Temporal normalization and bias correction](../workflows/temporal-normalization-and-bias-correction.md)
- [Development checks and release](../development/verification-and-release.md)
