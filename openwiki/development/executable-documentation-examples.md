---
type: development workflow
title: Executable documentation examples and source checks
description: Explains how documentation examples run from a built wheel, what readers see or download, and how stored fixtures, manual runs and live-source monitoring differ.
tags: [documentation, examples, testing, release]
verified:
  - by: openwiki/0.9.0
    at: 2027-01-02T05:57:08.904Z
sources:
  - id: openwiki-source-38d28eb7465747f8a7a32498
    resource: repo://.github/workflows/examples.yml
  - id: openwiki-source-f2608d0d515da097485b6ec5
    resource: repo://.github/workflows/publish.yml
  - id: openwiki-source-f37f769292e6093e7ca1b078
    resource: repo://docs/by_hand.yaml
  - id: openwiki-source-2b5b155327623fa909564f49
    resource: repo://docs/contributing/pages.md
  - id: openwiki-source-b66897d2ee4544bdf65ef104
    resource: repo://scripts/docs/build.py
  - id: openwiki-source-d3c238554a59797053c7b1cf
    resource: repo://scripts/docs/check_env/sitecustomize.py
  - id: openwiki-source-149d10466bc7c741b79d1cf4
    resource: repo://scripts/docs/ready.py
  - id: openwiki-source-fd63ba3491f3fdaa96cf965b
    resource: repo://scripts/docs/run_pages.py
  - id: openwiki-source-266e50b0e61526f5c4834a32
    resource: repo://scripts/docs/stored.py
  - id: openwiki-source-866cefdfea5a505ee2bdadd5
    resource: repo://scripts/docs/watch_sources.py
generated: { by: "omp", at: "2027-01-02T05:57:08.904Z" }
---

# Executable documentation examples and source checks

## From blocks to a wheel-based run

`docs/pages.yaml` lists each page's starting files with `start`. An `example: true` page must contain an executable or manual step; checkout commands alone do not qualify. `scripts/docs/steps.py` assigns each block one of three treatments:

| Block | Treatment |
| --- | --- |
| Python or ordinary Bash | Run in page order. Bash runs with error and pipeline failure checking. |
| Checkout Bash, such as a `git`, `uv` or checkout-only script invocation | Do not run the example. Check Bash syntax, tracked file references and recognized script options. |
| Bash marked `by-hand: NAME, needs: cluster` | Do not run in the page kernel. Require a successful record from the manual-run process. |

`build.py --files DIR` takes one wheel. When pages have executable steps, `run_pages.py` installs that wheel with lock-constrained dependencies in a fresh Python 3.13 environment, not from the checkout's import path. Each page gets its own temporary working directory and kernel. `start_files.py` copies or generates the inputs before the first cell. The runner snapshots those inputs before a step can modify them. It also observes calls from the wheel and refuses calls missing from `docs/calls.yaml`; a failed cell is reported with its page location.

## What the site shows

The builder inserts ordinary steps' stdout, text results and supported pictures into the temporary site copy. It does not show stderr. `output: hidden` still runs the cell but suppresses its inserted output. A `value: NAME` mark uses a value read after the last step of its passage; a `file: PATH` mark displays a file from `docs/examples/`. The downloadable notebook contains runnable blocks as code, without captured outputs, and the page links to the original starting files. README and contributor examples outside the site can run without their results being published.

Manual steps can show the recorded date, version and output, not output from the current build. `docs/by_hand.yaml` holds the successful outcome and the state it was run against, including the step, example files, lock, dependencies and image evidence for the cluster page. A required record must exist; an expired record is reported on development builds and blocks a version that includes the affected page.

## Stored trials, required release evidence, and monitoring

A development build can substitute `scripts/docs/stored/` for the adapter's real sources. The example environment's `sitecustomize.py` sets that substitution when configured, including for Python commands launched from Bash. Pages observed reaching a source in that mode are labeled as trials; pages not reaching a source have origin `none`. `stored.py check` reconciles the fixture directory with `files.yaml` and checks byte lengths and digests; `stored.py compare` re-fetches listed objects and reports changed bytes and whether their form still matches. Neither is a build of the release pages.

A versioned build runs selected steps without the stored-source substitution. The publication gate `ready.py` checks the persisted site and example record against the requested commit, version, wheel and lock. It requires release mode, all selected steps passed including at least one automatic step, no stored-source results, and no expired manual evidence. A build with `--without-steps` can check rendering but cannot supply that release record.

The separate `examples` workflow is not part of `checks-passed`. It probes the latest available source data, tries live page runs for the current checkout and the newest release with documentation, and compares stored files with their upstream copies. A relevant pull request can trigger the checkout page job; schedules and manual dispatch cover the other checks. The watcher reports an outage as a warning and a broken form or example as a failure. After a page-run error it probes the sources and classifies the page error as an outage only when it finds an outage and no broken source. This classification describes monitoring policy, not whether a particular run or outage has been observed.

## Related pages

- [Documentation build and review](documentation-build-and-review.md): page selection, editorial sign-off and rendering.
- [Verification and release](verification-and-release.md): required checks and stored publication artifacts.
- [Source files and raw store](../workflows/source-files-and-raw-store.md): production acquisition and retrieval records.
