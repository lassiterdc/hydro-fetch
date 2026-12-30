---
type: guide
title: Quickstart and task routing
description: Install Hydro Fetch, choose acquisition, product, and delivery APIs or legacy workflows, and find the locked development checks.
tags: [quickstart, installation, navigation, products, legacy]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-30T05:28:50.428Z
sources:
  - id: openwiki-source-e66fd2a8108f9006728c7231
    resource: repo://_old_code_to_refactor/hpc/__directories.sh
  - id: openwiki-source-07e449fff0127d77cc6d82e9
    resource: repo://_old_code_to_refactor/hpc/_da_cmbn_to_dly_ncs_frmtd_for_RainyDay.py
  - id: openwiki-source-65e24ca074df0569b928bae1
    resource: repo://_old_code_to_refactor/hpc/_da2_resampling_to_same_tstep.py
  - id: openwiki-source-b6a2f56aed9a4077efb09069
    resource: repo://_old_code_to_refactor/hpc/_db_resampling_to_hourly_and_daily_timesteps.py
  - id: openwiki-source-174450642d1137d72cf66546
    resource: repo://_old_code_to_refactor/hpc/da_cmbn_to_dly_ncs_frmtd_for_RainyDay.sh
  - id: openwiki-source-a9f7ffa53f7068fa5590b65e
    resource: repo://.github/workflows/equivalence.yml
  - id: openwiki-source-14586213345f63fc2ffbcb43
    resource: repo://docs/installation.md
  - id: openwiki-source-642add6b4a8bd8436dd0bc71
    resource: repo://docs/usage.md
  - id: openwiki-source-790678b0228405d401f13444
    resource: repo://environment.yaml
  - id: openwiki-source-05ccef8d4cf1698187f20464
    resource: repo://pyproject.toml
  - id: openwiki-source-23775c3de52f3ab95a13cb8b
    resource: repo://README.md
  - id: openwiki-source-8afb032ee298bf179ecece39
    resource: repo://src/hydro_fetch/__init__.py
  - id: openwiki-source-6f3c3d24b9af0b446f8b20c5
    resource: repo://src/hydro_fetch/acquisition/input.py
  - id: openwiki-source-f2391ed19aa5b23d95612bc6
    resource: repo://src/hydro_fetch/acquisition/records.py
  - id: openwiki-source-64eebaff0987414de4ff480d
    resource: repo://src/hydro_fetch/acquisition/transfer.py
  - id: openwiki-source-5d4b309b850b64f5d71bec1a
    resource: repo://src/hydro_fetch/equivalence/__init__.py
  - id: openwiki-source-2e674159b17d0309113e2e99
    resource: repo://src/hydro_fetch/product/emit.py
  - id: openwiki-source-87a038027795c9171eee9772
    resource: repo://src/hydro_fetch/product/profile.yaml
  - id: openwiki-source-2aee0d3ec729fdf1999ccc89
    resource: repo://THIRD_PARTY_NOTICES.md
generated: { by: "omp", at: "2026-12-30T05:28:50.428Z" }
---

# Quickstart and task routing

## What works as a package today

The top-level `hydro_fetch` module exposes `hello(name)` and `__version__` (`0.1.0`). The installable package also contains `hydro_fetch.product` for artifact identity, validation, emission, and provenance, and `hydro_fetch.equivalence` for recording and comparing legacy behavior. The project declares no CLI entrypoint; these tools do not provide an end-to-end MRMS, AORC, or water-level pipeline.

For new Python workflows, use `hydro_fetch.acquisition` to fetch, record, and reopen source files. A raw-store retrieval record tracks source bytes; it is not a canonical product or its provenance sidecar. Use `hydro_fetch.product` to emit the canonical artifact, then `hydro_fetch.delivery` to render an existing canonical point time series for a model without changing the source product.

The hydrologic processing corpus lives under `_old_code_to_refactor/`. Those research scripts require external datasets, project-specific geographic inputs, adapted filesystem paths, and sometimes cluster modules and scheduler allocations. Installing the package does not make them portable or automatically runnable.

## Minimal source installation and import

From the repository root, following `docs/installation.md`:

```bash
conda create -n hydro_fetch python=3.11
conda activate hydro_fetch
pip install -e .
```

For local documentation dependencies instead use `pip install -e ".[docs]"`. The package requires Python 3.11 or newer; the example environment selects 3.11.

```python
import hydro_fetch

print(hydro_fetch.hello("world"))  # Hello, world!
print(hydro_fetch.__version__)     # 0.1.0
```

The greeting exercises the import; it does not fetch data. The usage guide separately shows model delivery from an existing product. The README also advertises `pip install hydro-fetch`, but a source checkout and a published artifact are not interchangeable evidence of current behavior.

## Scientific environment versus implementation

`environment.yaml` creates the `hydro_fetch` environment with Python 3.11, scientific/geospatial libraries, GRIB/NetCDF/Zarr support, S3 access, development tools, Snakemake, Typer, and a SLURM executor plugin. It installs the checkout editable with the `[test]` extra:

```bash
conda env create -f environment.yaml
conda activate hydro_fetch
```

Those dependencies do not establish a working workflow or CLI. The legacy HPC wrappers separately activate `mrms_processing` and use site-specific modules and roots. Consult operational requirements before launching any legacy script; the broad environment is not a guarantee of compatibility with every historical dependency API.

## Route by task

| Task | Start here |
| --- | --- |
| Understand package versus research-code ownership and downstream consumers | [System scope and data flow](architecture/scope-and-data-flow.md) |
| Fetch, record, and reopen source files, optionally cutting to a grid rectangle | [Fetch, record, and open source files](workflows/source-files-and-raw-store.md) |
| Emit a canonical retrieved or derived product with identity and provenance | [Artifact identity, emission, and provenance](products/artifact-identity-and-provenance.md) |
| Deliver a canonical point time series as SWMM water-level files, CSV, JSON, or shapefile | [Deliver canonical products to models](integrations/model-product-delivery.md) |
| Register a dataset or method, extend the profile, or declare reuse rules | [Product profile, method options, and reuse declarations](products/profile-and-method-options.md) |
| Locate frozen legacy ranges, stored text, or migration rulings | [Legacy corpus records](development/legacy-corpus-records.md) |
| Compare replacement behavior with legacy behavior or interpret a failure | [Legacy equivalence tests](development/equivalence-testing.md) |
| Acquire historical/operational MRMS or full-tree versus AOI-clipped AORC | [Precipitation acquisition](workflows/precipitation-acquisition.md) |
| Turn daily MRMS GRIB inputs into standardized daily Zarr stores | [Building daily MRMS products](workflows/mrms-daily-preprocessing.md) |
| Normalize cadence, align reference data, apply correction and fill missing rainfall | [Temporal normalization and reference-based correction](workflows/temporal-normalization-and-bias-correction.md) |
| Interpret scientific diagnostics, hourly/daily/annual aggregates, or gage/reference plots | [Quality control and comparison products](workflows/quality-control-and-aggregates.md) |
| Extract watershed rainfall and serialize model-facing rainfall inputs | [Watershed and SWMM rainfall](integrations/watershed-and-swmm-rainfall.md) |
| Retrieve coastal water levels/tides and characterize surge | [Coastal water levels](workflows/coastal-water-levels.md) |
| Adapt cluster launch settings, paths, environments, and scratch/log lifecycle | [Legacy HPC execution](operations/legacy-hpc-execution.md) |
| Check package behavior, documentation, CI, or release mechanics | [Verification and release](development/verification-and-release.md) |

## Check the source checkout

Run `uv run --locked --extra test pytest` from the repository root. A mismatch between `pyproject.toml` and `uv.lock` prevents the run. Read the recorded `pass`, `fail`, or `VOID` verdict rather than pytest's counts alone: an import from outside the checkout makes the result `VOID`. The locked equivalence corpus has a separate entrypoint and environment; see [Verification and release](development/verification-and-release.md).

## Before using legacy products

Read the acquisition, processing, and consumer pages together. Active daily preprocessing and correction export Zarr, whereas older aggregation consumers expect NetCDF. Missing reference data can fail before an intended uncorrected fallback. Existence checks and success flags are not comprehensive integrity checks. These boundaries are documented at the responsible workflow rather than hidden behind a runnable-looking universal command.

## License context

The current checkout declares AGPL-3.0-or-later, including the legacy corpus except for four scripts absorbed from `multidriver-swg` under `_old_code_to_refactor/from_multidriver_swg/`. Those scripts carry MIT notices documented in `THIRD_PARTY_NOTICES.md`. The README records that the published `v0.1.0` distribution predates relicensing and carries immutable PolyForm Noncommercial 1.0.0 metadata. Use the relevant checkout or distribution's license information rather than inferring it solely from the version string. Publishing requires one-time trusted-publisher setup for both PyPI and TestPyPI.
