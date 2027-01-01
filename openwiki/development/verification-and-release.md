---
type: development
title: Development checks, documentation, and release
description: Configured verification for package development, legacy equivalence and product profile changes, plus documentation builds and trusted-publisher release ordering.
tags: [development, verification, documentation, release]
verified:
  - by: openwiki/0.9.0
    at: 2027-01-01T05:25:58.978Z
sources:
  - id: openwiki-source-baf30c604828cfde90a8ab63
    resource: repo://.githooks/pre-push
  - id: openwiki-source-cd9ba4e69e55e460553a85cc
    resource: repo://.github/workflows/checks.yml
  - id: openwiki-source-f213b9abea4bf9551713bf95
    resource: repo://.github/workflows/daily-scan.yml
  - id: openwiki-source-b7aa8518c713a86013b034d8
    resource: repo://.github/workflows/docs-links.yml
  - id: openwiki-source-f2608d0d515da097485b6ec5
    resource: repo://.github/workflows/publish.yml
  - id: openwiki-source-07e977c76b7335cf9f5532cb
    resource: repo://.github/workflows/reference-changes.yml
  - id: openwiki-source-bc2d5dc4dc9e4c0bc96de362
    resource: repo://.omp/mcp.json
  - id: openwiki-source-4d1645cb6317345817452838
    resource: repo://.pre-commit-config.yaml
  - id: openwiki-source-6e09e0d9c31ea84dca1d9414
    resource: repo://.readthedocs.yaml
  - id: openwiki-source-f317ee207e1653d2033c81a4
    resource: repo://CONTRIBUTING.md
  - id: openwiki-source-578be1dc5f53b796e8783a2c
    resource: repo://docs/releasing.md
  - id: openwiki-source-05ccef8d4cf1698187f20464
    resource: repo://pyproject.toml
  - id: openwiki-source-23775c3de52f3ab95a13cb8b
    resource: repo://README.md
  - id: openwiki-source-bb09a76cd68531380aeea585
    resource: repo://scripts/check_profile_diff.py
  - id: openwiki-source-0b30272124125e3a0d4a790f
    resource: repo://scripts/check_statements.py
  - id: openwiki-source-998f86849be36c8415518127
    resource: repo://scripts/check.py
  - id: openwiki-source-b66897d2ee4544bdf65ef104
    resource: repo://scripts/docs/build.py
  - id: openwiki-source-d8d96870d1995489f51fca13
    resource: repo://scripts/release.py
  - id: openwiki-source-3fd6e1de292925c74942549e
    resource: repo://scripts/scan_private.py
  - id: openwiki-source-ee09e1ca5155eb150e2bec82
    resource: repo://src/hydro_fetch/equivalence/release_check.py
  - id: openwiki-source-2aee0d3ec729fdf1999ccc89
    resource: repo://THIRD_PARTY_NOTICES.md
generated: { by: "omp", at: "2027-01-01T05:25:58.978Z" }
---

# Development checks, documentation, and release

## Verification surfaces

`python3 scripts/check.py` runs every check of the repository, on a laptop and on GitHub. Name steps to run some of them. It needs only Python and `uv`; the libraries of a step come from `uv.lock`, and test reports are left in `build/reports/`. Set `UV_PYTHON` to run the tests on another Python.

| Step | What it runs |
| --- | --- |
| `style` | Ruff lint and format check, and a check that no workflow installs a library by name |
| `tests` | Default pytest collection; excludes the equivalence `corpus` and `locked` directories and the separate `documentation` suite |
| `corpus` | The corpus and locked tests in the locked equivalence environments, which have their own lock, not the project `uv.lock`; on `main` also the release check |
| `docs` | Documentation tests, a strict Sphinx build, public-text and link checks, and editorial review; see [Documentation build and review](documentation-build-and-review.md) |
| `scan` | The private-reference scan below |
| `package` | Builds the package files and tries them |
| `forms` | The product profile and value-statement checks against the accepted base |
| `history` | On `develop`, and for pull requests into it, the last release is part of the history |
| `statements` | The statements the repository makes about itself agree |

To run only the tests, use `uv run --locked --extra test pytest`. `--locked` refuses a mismatch between `pyproject.toml` and `uv.lock`; after an intentional dependency change, run `uv lock` and commit the result. Read the run record's `pass`, `fail` or `VOID` verdict, not just pytest's counts: an interrupted run can show no failed tests. A `hydro_fetch` import from outside the checkout makes the run `VOID`. Use `--purpose TEXT` to state the claim the run supports and `--junitxml=PATH` to include the same facts in the XML test suite.

The repository workflows divide verification and publication:

- `checks.yml` runs on branch pushes and pull requests, and `publish.yml` calls it. Its jobs run `check.py` steps, with the tests on Python 3.11 and 3.14. The `divergence-ledger` job runs `src/hydro_fetch/equivalence/ledger_check.py`. The job `checks-passed` fails if any other job failed, was cancelled or was skipped, and is the one check the branch rules ask for.
- `daily-scan.yml` scans every branch and tag once a day, because some pushes start no workflow.
- `publish.yml` publishes a version tag.
- `docs-links.yml` checks external links on a separate schedule; `reference-changes.yml` reports generated-reference changes on pull requests.

The separate equivalence, profile-gate and planning-reference-guard workflows were removed. `.github/settings.yaml` states that `main` and `develop` take changes only through pull requests with `checks-passed`; `scripts/check_settings.py` compares those rules with GitHub.

The product profile check, `scripts/check_profile_diff.py`, checks field classifications, rejects version decreases, and requires a minor or higher bump for added entries and a major bump for changed or removed entries. Without a base profile it checks field classifications only.

`pyproject.toml` declares Python >=3.11, setuptools >=77, runtime dependencies, and the `test` and `check` extras. Documentation tools are in the locked `docs` dependency group, selected with Python 3.13, not an installable extra. Project dependencies are locked in `uv.lock`; the root `environment.yaml` and `requirements.txt` were removed.

The pre-commit configuration has Ruff hooks, which exclude `_old_code_to_refactor/`, and a `divergence-ledger` hook; the `checks.yml` job is the gate. The lint selection covers errors, warnings, imports, naming, modern Python, bugbear, comprehensions and simplifications, with line length 120 and E501 ignored. None of this establishes scientific equivalence of legacy processing.

## Private-reference scan

`scripts/scan_private.py` runs `gitleaks`, at a version the script fixes, with the patterns of `.gitleaks.toml`. It reads files, file names, commit messages, and the names and messages of branches and tags. `check_planning_references.py` was removed in its favour. Private patterns come from `--private-list FILE` or the `PRIVATE_PATTERNS` variable. A finding is shown by rule and place, never by its text. Exit status is 0 when nothing is found, 1 for findings and 2 when no scan was made.

The `.githooks/pre-push` hook scans what is about to be pushed; switch it on with `git config core.hooksPath .githooks`. A clean result is not a confidentiality guarantee.

## Documentation systems

ReadTheDocs builds the published `docs/` site on Ubuntu 24.04 with Python 3.13. It attempts to fetch tags for version metadata, installs with `uv sync --locked --group docs`, runs `scripts/docs/build.py`, and copies the built Sphinx HTML to its output.

OpenWiki is a separate repository-memory publication under `openwiki/`, outside the Sphinx navigation. `.omp/mcp.json` configures the host to launch `openwiki mcp --host omp`; this is an MCP server configuration, not evidence of scheduled execution or successful generation. The documentation workflows do not update OpenWiki.

## Distribution and release ordering

The version comes from git tags through `setuptools-scm`. Pushing a tag matching `v*` starts `publish.yml`; `docs/releasing.md` gives the steps. A version ending in `rc` and a number is a trial: it goes to TestPyPI only and gets a GitHub pre-release.

Prepare the version on `develop`: align `CITATION.cff` and the newest `HISTORY.md` heading with the intended tag, refresh the completed-system flags from the maintainer's planning records, and list unfinished systems in the release history. The statement check compares the version, date, licence, trial message and identifiers across source and, when supplied, the distributions. A trial may cite the software-wide DOI but not a version DOI. Have the final pages read for a release, then merge `develop` into `main` before tagging.

1. `conditions` checks the tag, `main` ancestry, matching statements and documentation reading (reported rather than blocking a trial). In parallel, `checks` runs `checks.yml` and builds the package files once, and `equivalence` runs the locked release check with `--tag`.
2. `files` checks the stored files' checksums and text and that the test runs passed.
3. `testpypi` uploads missing files, and `install` waits for the index to list the expected files, then installs from TestPyPI with the newest and the locked libraries. At either index, an already-listed identical file is skipped; a different file under the same version stops the job.
4. For a release, `pypi` uploads the same files and `release` creates the GitHub release; for a trial, `trial-release` creates a pre-release instead.

The release check reruns the corpus and reads its report and JUnit evidence rather than using pytest's exit code as the release verdict. It stops on a wrong environment or missing or invalid evidence for released systems. With `--tag`, unreleased systems must be named in the tagged version's `HISTORY.md` section. Statements about them in the user guide block a release but are reported for trials; the README restriction blocks either kind of tag.

The upload jobs request `id-token: write` and use the PyPA publishing action. Trusted publishers on **both** package indexes and environment approvals are external prerequisites; the YAML alone cannot demonstrate that they exist.

After a release, the maintainer merges `main` back into `develop` and checks the software-wide and version-specific identifiers in PyPI, the Zenodo archive and the release page. The guide also calls for yanking `0.1.0` once `0.2.0` is published. If an external service caused a failed job, rerun the failed jobs against the stored distributions; once anything has been uploaded, a correction takes a new version.

Current package metadata declares AGPL-3.0-or-later. The README identifies four absorbed scripts under MIT and records that `v0.1.0` was published under MIT.

## Related pages

- [Quickstart](../quickstart.md)
- [System scope](../architecture/scope-and-data-flow.md)
- [Legacy HPC execution](../operations/legacy-hpc-execution.md)
- [Quality control and aggregates](../workflows/quality-control-and-aggregates.md)
- [Legacy equivalence tests](equivalence-testing.md)
- [Product profile and method options](../products/profile-and-method-options.md)
- [Documentation build and review](documentation-build-and-review.md)
