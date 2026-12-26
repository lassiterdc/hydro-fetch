---
type: development
title: Development checks, documentation, and release
description: Configured verification for package development, legacy equivalence and product profile changes, plus documentation builds and trusted-publisher release ordering.
tags: [development, verification, documentation, release]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-26T05:45:29.862Z
sources:
  - id: openwiki-source-a9f7ffa53f7068fa5590b65e
    resource: repo://.github/workflows/equivalence.yml
  - id: openwiki-source-ff9d28e05b78a73c37546a3a
    resource: repo://.github/workflows/planning-reference-guard.yml
  - id: openwiki-source-6585d02eb468a6ac8f4ac95d
    resource: repo://.github/workflows/profile-gate.yml
  - id: openwiki-source-f2608d0d515da097485b6ec5
    resource: repo://.github/workflows/publish.yml
  - id: openwiki-source-bc2d5dc4dc9e4c0bc96de362
    resource: repo://.omp/mcp.json
  - id: openwiki-source-4d1645cb6317345817452838
    resource: repo://.pre-commit-config.yaml
  - id: openwiki-source-6e09e0d9c31ea84dca1d9414
    resource: repo://.readthedocs.yaml
  - id: openwiki-source-98b4fef5bee3b5a0d880f16b
    resource: repo://docs/api.md
  - id: openwiki-source-642add6b4a8bd8436dd0bc71
    resource: repo://docs/usage.md
  - id: openwiki-source-790678b0228405d401f13444
    resource: repo://environment.yaml
  - id: openwiki-source-757f2a5291d89612677f740d
    resource: repo://mkdocs.yml
  - id: openwiki-source-05ccef8d4cf1698187f20464
    resource: repo://pyproject.toml
  - id: openwiki-source-23775c3de52f3ab95a13cb8b
    resource: repo://README.md
  - id: openwiki-source-373640cd8a0886cee69db282
    resource: repo://requirements.txt
  - id: openwiki-source-0214d61012bf83ecd64f24fe
    resource: repo://scripts/check_planning_references.py
  - id: openwiki-source-bb09a76cd68531380aeea585
    resource: repo://scripts/check_profile_diff.py
generated: { by: "omp", at: "2026-12-26T05:45:29.862Z" }
---

# Development checks, documentation, and release

## Verification surfaces and current gaps

`pyproject.toml` selects `tests` for pytest. Git `HEAD` includes product and equivalence test modules and the reference-scanner self-test, but those modules are absent from this working tree; test data directories remain. The documented test paths and CI configuration are not evidence of passing coverage in this checkout.

| Check | Configured execution |
| --- | --- |
| Planning-reference guard | On pushes and pull requests, runs `tests/test_planning_references.py` before the scanner under Python 3.12. The self-test path is absent here. |
| Legacy equivalence | On pushes and pull requests, installs pytest and runs `python -m pytest tests/equivalence -q` with `PYTHONPATH=src` on 3.11, 3.12 and 3.13. The test modules are absent here. |
| Product profile gate | On pull requests, fetches history and uses Python 3.12 with PyYAML to compare `profile.yaml` to the pull request base SHA. It checks field classifications, rejects version decreases, and requires a minor or higher bump for added entries and a major bump for changed or removed entries. Without a base profile it checks field classifications only. Run `python scripts/check_profile_diff.py --base main` to compare locally against `main`. |

The Conda environment supplies Python 3.11, Ruff, pytest, coverage, scientific and geospatial libraries, cloud access and data-format support, plus an editable `.[test]` install. Snakemake and its SLURM plugin are dependencies, not proof of implemented orchestration. Package metadata requires Python >=3.11 and setuptools >=77, and declares version 0.1.0. Runtime dependencies are NumPy, xarray, Zarr, netCDF4, PyYAML and Shapely. Optional groups are `docs` for MkDocs and `test` for pytest, rocrate and pyld; neither extra substitutes for the Conda research environment.

Ruff hooks use revision `v0.9.0`, apply fixes and formatting, and exclude `_old_code_to_refactor/`. The configured lint selection covers errors, warnings, imports, naming, modern Python, bugbear, comprehensions and simplifications, with line length 120 and E501 ignored. These hooks do not establish scientific equivalence of legacy processing.

## Reference scanner

The local pre-commit hook always runs `python3 scripts/check_planning_references.py` with no filename list. CI configures Python 3.12 and runs the same scanner after its self-test. The scanner uses Git's tracked-plus-untracked, nonignored file list, not just changed lines.

Its exclusions are narrow: the scanner and its named test exclude themselves, and legacy `.py`, `.sh` and `.ipynb` files are out of scope. Legacy Markdown is not excluded. It checks paths and UTF-8 text for curated identifier and private-process patterns. Files containing NUL bytes or invalid UTF-8 skip text scanning. A same-line `planning-ref-ok:` marker suppresses a text match and prints the skip; it does not suppress filename matches.

Exit status is 0 for a clean scan, 1 for matches, and 2 when no text files were scanned. A clean result is not a confidentiality guarantee: unrecognized phrases, copied prose and machine paths can evade its patterns.

## Documentation systems

MkDocs publishes the conventional `docs/` site with Material, search and mkdocstrings. Its navigation includes home, installation, usage and API reference; `docs/api.md` expands `hydro_fetch`, with the Python handler searching `src`. ReadTheDocs configures Ubuntu 24.04/Python 3.11, installs the package and `requirements.txt`, then uses `mkdocs.yml`. The requirements file contains the three documentation packages, not the scientific stack.

OpenWiki is a separate repository-memory publication under `openwiki/`, not an entry in the MkDocs navigation. `.omp/mcp.json` configures the host to launch `openwiki mcp --host omp`; this is an MCP server configuration, not evidence of scheduled execution or successful generation. None of the repository workflows establishes scheduled OpenWiki updates or partial-progress update PRs.

## Distribution and release ordering

A push of a tag matching `v*` starts the release workflow:

1. Build a wheel and source distribution using `python -m build`; upload `dist/` as a workflow artifact.
2. Publish that artifact to TestPyPI in the `testpypi` environment.
3. Only after both build and TestPyPI succeed, publish the same artifact to PyPI in the `pypi` environment.

Both publication jobs request `id-token: write` and use the PyPA publishing action. The README requires one-time trusted-publisher setup on **both** package indexes. Environment approvals and index-side publisher configuration are external prerequisites; the YAML alone cannot demonstrate that they exist. The release workflow contains no test job or installation check between build and publication.

Current tracked metadata and the README declare AGPL-3.0-or-later, including the legacy corpus. The README separately records that the already published `v0.1.0` distribution predates relicensing and carries PolyForm Noncommercial 1.0.0 metadata that cannot be changed after publication. Do not use current source licensing to describe that historical artifact's metadata.

## Related pages

- [Quickstart](../quickstart.md)
- [System scope](../architecture/scope-and-data-flow.md)
- [Legacy HPC execution](../operations/legacy-hpc-execution.md)
- [Quality control and aggregates](../workflows/quality-control-and-aggregates.md)
- [Legacy equivalence tests](equivalence-testing.md)
- [Product profile and method options](../products/profile-and-method-options.md)
