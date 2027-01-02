---
type: testing workflow
title: Legacy equivalence tests and failure attribution
description: Explains how cited legacy lifts, locked reference values, comparison licences and defect rulings determine equivalence-test outcomes.
tags: [equivalence, testing, legacy, migration]
verified:
  - by: openwiki/0.9.0
    at: 2027-01-02T05:57:08.904Z
sources:
  - id: openwiki-source-cd9ba4e69e55e460553a85cc
    resource: repo://.github/workflows/checks.yml
  - id: openwiki-source-05ccef8d4cf1698187f20464
    resource: repo://pyproject.toml
  - id: openwiki-source-998f86849be36c8415518127
    resource: repo://scripts/check.py
  - id: openwiki-source-22a2d9e5cb4407eaf429002f
    resource: repo://scripts/list_test_outcomes.py
  - id: openwiki-source-4c00fb0b7b4c9c6fb9cbc027
    resource: repo://src/hydro_fetch/equivalence/capability_census.py
  - id: openwiki-source-28ba354aa244fee7ded9f75b
    resource: repo://src/hydro_fetch/equivalence/decorator.py
  - id: openwiki-source-c98917fa93410ffb80f91c6d
    resource: repo://src/hydro_fetch/equivalence/divergence_ledger.toml
  - id: openwiki-source-2511457a38d3d5d988e25411
    resource: repo://src/hydro_fetch/equivalence/environment.py
  - id: openwiki-source-74e9e0e5375664d807afd1d7
    resource: repo://src/hydro_fetch/equivalence/failure_report.py
  - id: openwiki-source-52ea2c0442050c20663d0dbb
    resource: repo://src/hydro_fetch/equivalence/ledger_check.py
  - id: openwiki-source-7d9e350eb93cb45b8656185a
    resource: repo://src/hydro_fetch/equivalence/lift_runner.py
  - id: openwiki-source-1abb400f748ec4b01f16e91a
    resource: repo://src/hydro_fetch/equivalence/reference_values.py
  - id: openwiki-source-ee09e1ca5155eb150e2bec82
    resource: repo://src/hydro_fetch/equivalence/release_check.py
generated: { by: "omp", at: "2027-01-02T05:57:08.904Z" }
---

# Legacy equivalence tests and failure attribution

An equivalence test compares a replacement with one cited legacy item. A lift declaration prepares and runs the old text; the decorated test picks named outputs from the resulting namespace. The new callable returns named outputs from a fresh build of the same case. Agreement is evidence for that citation and those inputs, not for the entire historical workflow.

## Establish the old result

- **Lift:** `run_lift` obtains declared names and a result extractor, then runs the stored supporting ranges followed by the target range in one namespace. Before executing any range, it checks for missing names and unused declarations. A lift executes trusted legacy code in process; the name check is not isolation.
- **Adapted lift:** The runner accepts an adapted copy only when its stored unified diff matches the difference from the original. Declaring adapted mode requires at least one adapted copy among the selected ranges. A star import in executable text requires its module to be supplied as a stand-in. Stand-ins apply during execution and output picking and are restored before the new side runs.

The lift returns the outputs, a case builder and five digests: texts, preparation, picker, case and environment. The wrapper deep-copies the old outputs and rebuilds inputs in a separate temporary directory. Each build receives a fresh copy of the plain case values.

## Check the citation and competing versions

`Evidence` records the line range and digest, extraction method, operation class, rejected capability arms, optional stored reference, and known limits. The allowed limits are `hand-typed-value`, `chosen-span`, `oracle-from-lift`, and `hand-declared-capability`. In particular, a value captured from the lift is not an independent check of the lift.

At decoration time, the cited item and the declared alternative keys must be present in the manifest. At execution time, the citation is recut and digest-checked; the test skips if any named alternative lacks a `discard` or `scope-out` verdict. The separate capability census reports items with neither a capability claim nor a verdict, and declared capabilities that claim no existing item. With no declarations, it returns `Void` rather than claiming coverage.

## Interpret a failure

Only a usable `today` reference can make the live old result `ORACLE-UNSTABLE`; missing, stale or damaged references do not stop the live comparison. A failed hand-worked check yields `LIFT-WRONG`. Both checks happen before the wrapper invokes the new implementation.

The wrapper resolves each output's licence before comparison; an undeclared licence defaults to exact comparison. An output that is missing or differs without a ruling yields `NEW-WRONG`. A `kept` defect requires exact agreement and otherwise yields `OLD-WRONG-PRESERVED`; a `corrected` defect must satisfy the declared right value, and an accepted difference is recorded as `OLD-WRONG` without failing the test. Evidence, old-side, or comparator failures can instead void the comparison.

## Read a method-pair departure

`@replaces` declarations identify the current method and the old extraction or compatibility method. `method_pairs.json` lists those pairs; `divergence_ledger.toml` records individual departures, their assumptions, reasons, measured consequences and code digests. CI checks pair coverage and the recorded digests independently of the corpus. A ledger row explains a difference; it does not grant a comparison tolerance or stand in for a defect ruling.

- **Acquisition:** `aorc-year-files` records that the adapter selects the metadata, coordinates and rainfall chunks the request needs rather than synchronizing the whole year. `older-mrms-reanalysis-unzip` records that acquisition leaves the archive packed; the comparison unpacks it to compare names and bytes. The reported matches are for those cases, not for every part of the old workflows.
- **Resampling:** `total-scaled-up` compares `total` with `sum_scaled_up`. The ledger's incomplete-day case gives 18 mm rather than scaling to 24 mm. A different row records a relative tolerance for summation-order differences on comparable totals; that is not permission to scale up missing data.

## Run and interpret the corpus checks

`checks.yml` runs `python3 scripts/check.py tests` on Python 3.11 and 3.14. Default pytest discovery excludes `corpus` and `locked` (and the separate `documentation` suite). The CI `corpus` job uses `python3 scripts/check.py corpus`: it runs corpus tests in the locked test environment, the time-zone test in the old environment, then the locked tests in the test environment. The `divergence-ledger` job checks the ledger independently.

For a focused run, use `uv run --locked python -m hydro_fetch.equivalence.environment run -- -m pytest PATH`; `run --old` selects the old environment. The launcher builds a missing environment or rebuilds one when its lock changes. Its identity records the lock digest, Python version, machine type, and process-settings digest.

The corpus driver writes JUnit XML and lists sorted individual outcomes, including skip reasons, with an outcome digest for comparing machines. Read the reason rather than counting a skip as agreement. An unavailable or stale stored reference cannot by itself establish an unstable oracle, a missing dependency can void a comparison, and an accepted correction is an attributed difference rather than proof of exact legacy agreement.

Test paths present only in Git history can explain how cases were designed, but are not runnable paths in this checkout and do not provide a test result.

On `main`, the corpus step also invokes `release_check`. That check reruns the corpus and uses the run report, JUnit outcomes, register and stored evidence rather than relying on pytest's exit status. Inventory gaps and unresolved evidence block systems marked complete; corresponding evidence for unfinished systems is reported. The release decision is therefore separate from the outcome of any one test.

With `--tag`, `release_check` also checks that `HISTORY.md` names unreleased systems and checks user-documentation boundaries. A trial reports bad site passage marks without blocking on them; README restrictions still apply because the package ships it whole.

See [Legacy corpus records](legacy-corpus-records.md) for manifest and register ownership, and [Verification and release](verification-and-release.md) for the other build and validation paths.
