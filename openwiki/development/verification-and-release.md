---
type: development
title: Development checks, documentation, and release
description: Configured verification for package development, legacy equivalence and product profile changes, plus documentation builds and trusted-publisher release ordering.
tags: [development, verification, documentation, release]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-30T05:28:50.428Z
sources:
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
  - id: openwiki-source-757f2a5291d89612677f740d
    resource: repo://mkdocs.yml
  - id: openwiki-source-05ccef8d4cf1698187f20464
    resource: repo://pyproject.toml
  - id: openwiki-source-23775c3de52f3ab95a13cb8b
    resource: repo://README.md
  - id: openwiki-source-bb09a76cd68531380aeea585
    resource: repo://scripts/check_profile_diff.py
  - id: openwiki-source-2511457a38d3d5d988e25411
    resource: repo://src/hydro_fetch/equivalence/environment.py
  - id: openwiki-source-ee09e1ca5155eb150e2bec82
    resource: repo://src/hydro_fetch/equivalence/release_check.py
  - id: openwiki-source-2aee0d3ec729fdf1999ccc89
    resource: repo://THIRD_PARTY_NOTICES.md
  - id: openwiki-source-3ea54af4839eb75404d71b28
    resource: repo://.github/workflows/checks.yml
  - id: openwiki-source-546f582eda05ab4b98911e20
    resource: repo://.github/workflows/daily-scan.yml
  - id: openwiki-source-478b34fb642ff04710119d26
    resource: repo://scripts/check.py
  - id: openwiki-source-33d07e3a5ec3ed8c46781db5
    resource: repo://scripts/scan_private.py
  - id: openwiki-source-84321598744d84dbee2318e6
    resource: repo://uv.lock
  - id: openwiki-source-89ac84c97886f707ff4ca7d1
    resource: repo://.github/settings.yaml
  - id: openwiki-source-c5175610592ce29ea8498f5d
    resource: repo://docs/releasing.md
generated: { by: "omp", at: "2026-12-30T05:28:50.428Z" }
---

# Development checks, documentation, and release

## Verification surfaces

`python3 scripts/check.py` runs every check of the repository, on a laptop and on GitHub. Name steps to run some of them. It needs only Python and `uv`; the libraries of a step come from `uv.lock`, and test reports are left in `build/reports/`. Set `UV_PYTHON` to run the tests on another Python.

| Step | What it runs |
| --- | --- |
| `style` | Ruff lint and format check, and a check that no workflow installs a library by name |
| `tests` | The default pytest collection, which excludes the equivalence `corpus` and `locked` directories |
| `corpus` | The corpus and locked tests in the locked equivalence environments, which have their own lock, not the project `uv.lock`; on `main` also the release check |
| `docs` | `mkdocs build --strict` |
| `scan` | The private-reference scan below |
| `package` | Builds the package files and tries them |
| `forms` | The product profile and value-statement checks against the accepted base |
| `history` | On `develop`, and for pull requests into it, the last release is part of the history |
| `statements` | The statements the repository makes about itself agree |

To run only the tests, use `uv run --locked --extra test pytest`. `--locked` refuses a mismatch between `pyproject.toml` and `uv.lock`; after an intentional dependency change, run `uv lock` and commit the result. Read the run record's `pass`, `fail` or `VOID` verdict, not just pytest's counts: an interrupted run can show no failed tests. A `hydro_fetch` import from outside the checkout makes the run `VOID`. Use `--purpose TEXT` to state the claim the run supports and `--junitxml=PATH` to include the same facts in the XML test suite.

There are three workflows:

- `checks.yml` runs on branch pushes and pull requests, and `publish.yml` calls it. Its jobs run `check.py` steps, with the tests on Python 3.11 and 3.14. The `divergence-ledger` job runs `src/hydro_fetch/equivalence/ledger_check.py`. The job `checks-passed` fails if any other job failed, was cancelled or was skipped, and is the one check the branch rules ask for.
- `daily-scan.yml` scans every branch and tag once a day, because some pushes start no workflow.
- `publish.yml` publishes a version tag.

The separate equivalence, profile-gate and planning-reference-guard workflows were removed. `.github/settings.yaml` states that `main` and `develop` take changes only through pull requests with `checks-passed`; `scripts/check_settings.py` compares those rules with GitHub.

The product profile check, `scripts/check_profile_diff.py`, checks field classifications, rejects version decreases, and requires a minor or higher bump for added entries and a major bump for changed or removed entries. Without a base profile it checks field classifications only.

Dependencies are declared in `pyproject.toml` (Python >=3.11, setuptools >=77, runtime dependencies and the `docs`, `test` and `check` extras) and locked in `uv.lock`. The root `environment.yaml` and `requirements.txt` were removed.

The pre-commit configuration has Ruff hooks, which exclude `_old_code_to_refactor/`, and a `divergence-ledger` hook; the `checks.yml` job is the gate. The lint selection covers errors, warnings, imports, naming, modern Python, bugbear, comprehensions and simplifications, with line length 120 and E501 ignored. None of this establishes scientific equivalence of legacy processing.

## Private-reference scan

`scripts/scan_private.py` runs `gitleaks`, at a version the script fixes, with the patterns of `.gitleaks.toml`. It reads files, file names, commit messages, and the names and messages of branches and tags. `check_planning_references.py` was removed in its favour. Private patterns come from `--private-list FILE` or the `PRIVATE_PATTERNS` variable. A finding is shown by rule and place, never by its text. Exit status is 0 when nothing is found, 1 for findings and 2 when no scan was made.

The `.githooks/pre-push` hook scans what is about to be pushed; switch it on with `git config core.hooksPath .githooks`. A clean result is not a confidentiality guarantee.

## Documentation systems

MkDocs publishes the conventional `docs/` site with Material, search and mkdocstrings; `docs/api.md` expands `hydro_fetch`, with the Python handler searching `src`. ReadTheDocs configures Ubuntu 24.04/Python 3.11, fetches the tags the version is read from, and installs with `uv sync --locked --extra docs`.

OpenWiki is a separate repository-memory publication under `openwiki/`, not an entry in the MkDocs navigation. `.omp/mcp.json` configures the host to launch `openwiki mcp --host omp`; this is an MCP server configuration, not evidence of scheduled execution or successful generation. None of the repository workflows establishes scheduled OpenWiki updates or partial-progress update PRs.

## Distribution and release ordering

The version comes from git tags through `setuptools-scm`. Pushing a tag matching `v*` starts `publish.yml`; `docs/releasing.md` gives the steps. A version ending in `rc` and a number is a trial: it goes to TestPyPI only and gets a GitHub pre-release.

1. `conditions` requires a version tag whose commit is in `main` and files that agree with it; `checks` runs `checks.yml`, which builds the package files once; `equivalence` runs the locked release check with `--tag`.
2. `files` checks the stored files' checksums and text and that the test runs passed.
3. `testpypi` uploads, and `install` installs from TestPyPI with the newest and the locked libraries.
4. For a release, `pypi` uploads the same files and `release` creates the GitHub release; for a trial, `trial-release` creates a pre-release instead.

The release check reruns the corpus and reads its report and JUnit evidence rather than using pytest's exit code as the release verdict. It stops on a wrong environment or missing or invalid evidence for released systems. With `--tag`, unreleased systems must be named in the tagged version's `HISTORY.md` section and not described in `README.md` or `docs/`.

The upload jobs request `id-token: write` and use the PyPA publishing action. Trusted publishers on **both** package indexes and environment approvals are external prerequisites; the YAML alone cannot demonstrate that they exist.

Current package metadata declares AGPL-3.0-or-later. The README identifies four absorbed scripts under MIT and separately records that the already published `v0.1.0` distribution predates relicensing and carries immutable PolyForm Noncommercial 1.0.0 metadata.

## Related pages

- [Quickstart](../quickstart.md)
- [System scope](../architecture/scope-and-data-flow.md)
- [Legacy HPC execution](../operations/legacy-hpc-execution.md)
- [Quality control and aggregates](../workflows/quality-control-and-aggregates.md)
- [Legacy equivalence tests](equivalence-testing.md)
- [Product profile and method options](../products/profile-and-method-options.md)
