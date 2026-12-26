---
type: testing workflow
title: Legacy equivalence tests and failure attribution
description: Explains how direct imports and lifts supply legacy reference values, how comparison evidence is checked, and how disagreements are attributed.
tags: [equivalence, testing, legacy, migration]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-26T05:45:29.862Z
sources:
  - id: openwiki-source-a9f7ffa53f7068fa5590b65e
    resource: repo://.github/workflows/equivalence.yml
  - id: openwiki-source-4c00fb0b7b4c9c6fb9cbc027
    resource: repo://src/hydro_fetch/equivalence/capability_census.py
  - id: openwiki-source-28ba354aa244fee7ded9f75b
    resource: repo://src/hydro_fetch/equivalence/decorator.py
  - id: openwiki-source-74e9e0e5375664d807afd1d7
    resource: repo://src/hydro_fetch/equivalence/failure_report.py
  - id: openwiki-source-7d9e350eb93cb45b8656185a
    resource: repo://src/hydro_fetch/equivalence/lift_runner.py
generated: { by: "omp", at: "2026-12-26T05:45:29.862Z" }
---

# Legacy equivalence tests and failure attribution

An equivalence test compares a replacement with one cited legacy item. The test body supplies an `OldSide`, a callable for the new side, and a reshape function; the decorator applies the supplied comparator to the reshaped values. A pass establishes agreement for that citation and those inputs, not for the entire historical workflow.

## Establish the old result

- **Direct import:** `old_side` calls the supplied function with loaded inputs. Use this when the legacy code can be imported and called directly.
- **Lift:** `run_lift` obtains declared names and a result extractor, then runs the stored supporting ranges followed by the target range in one namespace. Before executing any range, it checks for missing names and unused declarations. A lift executes trusted legacy code in process; the name check is not isolation.
- **Adapted lift:** The runner accepts an adapted copy only when its stored diff matches the difference from the original stored text. Selecting adapted mode requires at least one adapted copy among the selected ranges. Star imports are refused in the text that will execute, so the adapted text must resolve them explicitly.

Both old-side paths return the result, a loader, and a digest of the declaration's parsed source. The comparison wrapper copies the old result and reloads the inputs for the new side. Built inputs call their factories again; disk inputs are checked against their declared digest before each load. Factories and loaders must actually return fresh values to avoid sharing mutable state.

## Check the citation and competing versions

`Evidence` records the line range and digest, extraction method, operation class, rejected capability arms, optional stored reference, and known limits. The allowed limits are `hand-typed-value`, `chosen-span`, `oracle-from-lift`, and `hand-declared-capability`. In particular, a value captured from the lift is not an independent check of the lift.

At decoration time, the cited item and the declared alternative keys must be present in the manifest. At execution time, the citation is recut and digest-checked; the test skips if any named alternative lacks a `discard` or `scope-out` verdict. The separate capability census reports items with neither a capability claim nor a verdict, and declared capabilities that claim no existing item. With no declarations, it returns `Void` rather than claiming coverage.

## Interpret a failure

Before comparing outputs, the wrapper refuses stored references whose declaration digest no longer matches. For a characterized stored reference, the classifier gives a mismatch after environment movement `ENVIRONMENT-DRIFT`, and one in the same environment `ORACLE-UNSTABLE`. A same-environment independent reference that disagrees then yields `LIFT-WRONG`. Those outcomes take precedence over agreement with the new result.

If the reference checks do not decide the case, agreement passes; missing new code or an unexplained mismatch yields `NEW-WRONG`. A mismatch against behavior already ruled wrong yields `OLD-WRONG` if the replacement does not owe that behavior, or `OLD-WRONG-PRESERVED` if it still does. Evidence, old-side, or comparator failures can instead void the comparison.

## CI boundary

The checked-in equivalence workflow runs `python -m pytest tests/equivalence -q` with `PYTHONPATH=src` on Python 3.11–3.13. This checkout has register and extraction data at that location but no equivalence test modules. The workflow definition is not evidence of passing coverage.

See [Legacy corpus records](legacy-corpus-records.md) for manifest and register ownership, and [Verification and release](verification-and-release.md) for the other build and validation paths.
