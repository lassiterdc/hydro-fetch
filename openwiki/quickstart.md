---
type: guide
title: Quickstart and task routing
description: Install Hydro Fetch, choose acquisition, product, and delivery APIs or legacy workflows, and find the locked development checks.
tags: [quickstart, installation, navigation, products, legacy]
verified:
  - by: openwiki/0.9.0
    at: 2027-01-02T05:57:08.904Z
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
  - id: openwiki-source-f317ee207e1653d2033c81a4
    resource: repo://CONTRIBUTING.md
  - id: openwiki-source-3ec2ec210b257aa5c573d15b
    resource: repo://docs/index.md
  - id: openwiki-source-14586213345f63fc2ffbcb43
    resource: repo://docs/installation.md
  - id: openwiki-source-d564ae4c87d55c723425bd57
    resource: repo://docs/limits.md
  - id: openwiki-source-04c24cab9b3799448fda83a0
    resource: repo://docs/python/deliver.md
  - id: openwiki-source-578be1dc5f53b796e8783a2c
    resource: repo://docs/releasing.md
  - id: openwiki-source-05ccef8d4cf1698187f20464
    resource: repo://pyproject.toml
  - id: openwiki-source-23775c3de52f3ab95a13cb8b
    resource: repo://README.md
  - id: openwiki-source-998f86849be36c8415518127
    resource: repo://scripts/check.py
  - id: openwiki-source-8afb032ee298bf179ecece39
    resource: repo://src/hydro_fetch/__init__.py
  - id: openwiki-source-b571edc77610f1c5899ec8bc
    resource: repo://src/hydro_fetch/acquisition/command.py
  - id: openwiki-source-6f3c3d24b9af0b446f8b20c5
    resource: repo://src/hydro_fetch/acquisition/input.py
  - id: openwiki-source-f2391ed19aa5b23d95612bc6
    resource: repo://src/hydro_fetch/acquisition/records.py
  - id: openwiki-source-e9b6389bb02a516ff45acbcb
    resource: repo://src/hydro_fetch/orchestration/graph.py
  - id: openwiki-source-8d68b3790dd4504059828aed
    resource: repo://src/hydro_fetch/orchestration/machine.py
  - id: openwiki-source-2e674159b17d0309113e2e99
    resource: repo://src/hydro_fetch/product/emit.py
  - id: openwiki-source-a576f0803fb85ccd624ace8e
    resource: repo://src/hydro_fetch/product/options.yaml
  - id: openwiki-source-c8c163641d8259a23babb8e2
    resource: repo://src/hydro_fetch/query/command.py
  - id: openwiki-source-2aee0d3ec729fdf1999ccc89
    resource: repo://THIRD_PARTY_NOTICES.md
  - id: openwiki-source-1eb6a61d042052ba1402c2eb
    resource: repo://uv.lock
generated: { by: "omp", at: "2027-01-02T05:57:08.904Z" }
---

# Quickstart and task routing

## What the checkout and releases provide

The top-level `hydro_fetch.__version__` reads the installed distribution's version, which is built from Git tags, and returns `unknown` when it finds no installation. The installable package contains `hydro_fetch.product` for artifact identity, validation, emission, and provenance. The `hydro_fetch.equivalence` tooling for comparing legacy behavior is checkout-only.

Use `hydro_fetch.acquisition` to fetch, record, and reopen source files with a caller-supplied reader. A numbered raw-store retrieval record tracks source bytes; it is not a canonical product or its provenance sidecar. Use `hydro_fetch.product` to emit the artifact and its sidecar. Use `hydro_fetch.delivery` to render an existing canonical point time series without changing the source product.

There is no packaged console script. `python -m hydro_fetch.query.command` resolves and saves a request from project configuration and supplied coverage; it can check stores, but does not fetch data or make products. The internal workflow engine takes a separate work specification and is not a supported project-to-cluster launcher.

The checkout registry supports seven datasets: `mrms_v12`, `mrms_pass2_1hr`, `mrms_reanalysis`, `aorc`, `tide_gage_level_6min`, `tide_gage_level_1hr`, and `tide_gage_prediction_6min`. The checkout's acquisition module can look up, plan, fetch, and record their source files. The public guide describes acquisition as unreleased and does not promise a command that turns a download into a canonical product. Check the installed version before following checkout instructions.

The hydrologic processing corpus lives under `_old_code_to_refactor/`. Those research scripts require external datasets, project-specific geographic inputs, adapted filesystem paths, and sometimes cluster modules and scheduler allocations. Installing the package does not make them portable or automatically runnable.

## Minimal source installation and import

For a published release, use `pip install hydro-fetch` with Python 3.11 or newer. From a source checkout, install the locked development dependencies with `uv`:

```bash
uv sync --locked --extra test
```

The documentation libraries are a separate dependency group, not an install extra. See [Installation](../docs/installation.md) for the locked Python 3.13 site build.

```python
import hydro_fetch

print(hydro_fetch.__version__)
```

The import does not fetch data. The [Python guide](../docs/index.md#from-python) starts with existing products and shows how to open, compare, resample, and deliver them. Use your own product or download the synthetic starting products provided by the example pages; they are site downloads, not sample products bundled in the distribution. Release 0.1.0 predates the guide's APIs.

## Scientific environment versus implementation

Dependencies are locked in `uv.lock`; the root `environment.yaml` was removed. Installed dependencies do not establish a working workflow or CLI. The legacy HPC wrappers separately activate `mrms_processing` and use site-specific modules and roots. Consult operational requirements before launching any legacy script.

## Route by task

| Task | Start here |
| --- | --- |
| Understand package versus research-code ownership and downstream consumers | [System scope and data flow](architecture/scope-and-data-flow.md) |
| Resolve a project into a request, supply coverage, or interpret a store verdict | [Project requests, coverage, and store verdicts](workflows/project-requests-and-store-verdicts.md) |
| Trace internal resource planning, Snakemake steps, or recorded run outcomes | [Workflow engine](operations/workflow-engine.md) |
| Fetch, record, and reopen source files, optionally cutting to a grid rectangle | [Fetch, record, and open source files](workflows/source-files-and-raw-store.md) |
| Emit a canonical retrieved or derived product with identity and provenance | [Artifact identity, emission, and provenance](products/artifact-identity-and-provenance.md) |
| Change time steps or align canonical products on a common grid and time axis | [Resample canonical products in time and space](workflows/product-resampling-and-alignment.md) |
| Deliver a canonical point time series as SWMM rainfall or water-level files, CSV, JSON, or shapefile | [Deliver canonical products to models](integrations/model-product-delivery.md) |
| Register a dataset or method, extend the profile, or declare reuse rules | [Product profile, method options, and reuse declarations](products/profile-and-method-options.md) |
| Locate frozen legacy ranges, stored text, or migration rulings | [Legacy corpus records](development/legacy-corpus-records.md) |
| Compare replacement behavior with legacy behavior or interpret a failure | [Legacy equivalence tests](development/equivalence-testing.md) |
| Acquire historical/operational MRMS or full-tree versus AOI-clipped AORC | [Precipitation acquisition](workflows/precipitation-acquisition.md) |
| Turn daily MRMS GRIB inputs into standardized daily Zarr stores | [Building daily MRMS products](workflows/mrms-daily-preprocessing.md) |
| Reproduce legacy cadence normalization, reference-based rainfall correction, and filling | [Temporal normalization and reference-based correction](workflows/temporal-normalization-and-bias-correction.md) |
| Interpret scientific diagnostics, hourly/daily/annual aggregates, or gage/reference plots | [Quality control and comparison products](workflows/quality-control-and-aggregates.md) |
| Extract watershed rainfall and serialize model-facing rainfall inputs | [Watershed and SWMM rainfall](integrations/watershed-and-swmm-rainfall.md) |
| Retrieve coastal water levels/tides and characterize surge | [Coastal water levels](workflows/coastal-water-levels.md) |
| Adapt cluster launch settings, paths, environments, and scratch/log lifecycle | [Legacy HPC execution](operations/legacy-hpc-execution.md) |
| Check package behavior, documentation, CI, or release mechanics | [Verification and release](development/verification-and-release.md) |
| Build the published Sphinx site, trace reference generation, or review a guide page | [Documentation build and review](development/documentation-build-and-review.md) |
| Run documentation examples from a wheel, find their starting files, or trace live-source checks | [Executable documentation examples and source checks](development/executable-documentation-examples.md) |

## Check the source checkout

Run `python3 scripts/check.py` for every check, or name steps such as `python3 scripts/check.py style tests`. To run only the tests, use `uv run --locked --extra test pytest`: a mismatch between `pyproject.toml` and `uv.lock` prevents the run. Read the recorded `pass`, `fail`, or `VOID` verdict rather than pytest's counts alone: an import from outside the checkout makes the result `VOID`. `develop` and `main` take changes through pull requests only. See [Verification and release](development/verification-and-release.md).

## Before using legacy products

Read the acquisition, processing, and consumer pages together. Active daily preprocessing and correction export Zarr, whereas older aggregation consumers expect NetCDF. Missing reference data can fail before an intended uncorrected fallback. Existence checks and success flags are not comprehensive integrity checks. These boundaries are documented at the responsible workflow rather than hidden behind a runnable-looking universal command.

## License context

The current checkout declares AGPL-3.0-or-later, including the legacy corpus except for four scripts absorbed from `multidriver-swg` under `_old_code_to_refactor/from_multidriver_swg/`. Those scripts carry MIT notices documented in [`THIRD_PARTY_NOTICES.md`](../THIRD_PARTY_NOTICES.md). Version 0.1.0 was published under MIT. Use the relevant checkout or distribution's license information rather than inferring it solely from the version string. The [release instructions](../docs/releasing.md) cover the one-time trusted-publisher setup for PyPI and TestPyPI.
