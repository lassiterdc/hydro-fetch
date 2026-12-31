---
type: testing workflow
title: Legacy equivalence tests and failure attribution
description: Explains how cited legacy lifts, locked reference values, comparison licences and defect rulings determine equivalence-test outcomes.
tags: [equivalence, testing, legacy, migration]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-30T05:28:50.428Z
sources:
  - id: openwiki-source-a9f7ffa53f7068fa5590b65e
    resource: repo://.github/workflows/equivalence.yml
  - id: openwiki-source-05ccef8d4cf1698187f20464
    resource: repo://pyproject.toml
  - id: openwiki-source-4c00fb0b7b4c9c6fb9cbc027
    resource: repo://src/hydro_fetch/equivalence/capability_census.py
  - id: openwiki-source-28ba354aa244fee7ded9f75b
    resource: repo://src/hydro_fetch/equivalence/decorator.py
  - id: openwiki-source-74e9e0e5375664d807afd1d7
    resource: repo://src/hydro_fetch/equivalence/failure_report.py
  - id: openwiki-source-7d9e350eb93cb45b8656185a
    resource: repo://src/hydro_fetch/equivalence/lift_runner.py
  - id: openwiki-source-1abb400f748ec4b01f16e91a
    resource: repo://src/hydro_fetch/equivalence/reference_values.py
generated: { by: "omp", at: "2026-12-30T05:28:50.428Z" }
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

## CI boundary

The push and pull-request matrix uses `uv run --frozen --extra test` on Python 3.11–3.13. Default pytest collection excludes `corpus` and `locked`. A separate Python 3.13 job runs the corpus using `PYTHONPATH=src python -m hydro_fetch.equivalence.environment run -- -m pytest tests/equivalence/corpus -q`; a push to `main` additionally runs the release check through the environment wrapper.

The Git tree contains corpus modules and locked tests, but those files are absent from the current working tree. The workflow shows configured checks, not passing coverage.

See [Legacy corpus records](legacy-corpus-records.md) for manifest and register ownership, and [Verification and release](verification-and-release.md) for the other build and validation paths.
