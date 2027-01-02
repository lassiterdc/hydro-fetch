---
type: operations
title: Workflow engine, resource limits, and step outcomes
description: Follows internal work specifications through raw-space planning, Snakemake execution and persisted step outcomes, and distinguishes the engine from supported package entrypoints.
tags: [orchestration, snakemake, slurm, scratch, operations]
verified:
  - by: openwiki/0.9.0
    at: 2027-01-02T05:57:08.904Z
sources:
  - id: openwiki-source-18e5e34cd35e574fb3b26052
    resource: repo://docs/cluster-image.md
  - id: openwiki-source-d564ae4c87d55c723425bd57
    resource: repo://docs/limits.md
  - id: openwiki-source-b571edc77610f1c5899ec8bc
    resource: repo://src/hydro_fetch/acquisition/command.py
  - id: openwiki-source-e9b6389bb02a516ff45acbcb
    resource: repo://src/hydro_fetch/orchestration/graph.py
  - id: openwiki-source-8d68b3790dd4504059828aed
    resource: repo://src/hydro_fetch/orchestration/machine.py
  - id: openwiki-source-01b1ce54b5080ee5e31bde4d
    resource: repo://src/hydro_fetch/orchestration/space.py
  - id: openwiki-source-756f798048e21e02e4859735
    resource: repo://src/hydro_fetch/orchestration/steps.py
  - id: openwiki-source-8850e7d76ddbbea3216be170
    resource: repo://src/hydro_fetch/orchestration/work.py
generated: { by: "omp", at: "2027-01-02T05:57:08.904Z" }
---

# Workflow engine, resource limits, and step outcomes

## From a work specification to steps

The internal engine starts with a `Work` specification, not a project request. A retrieval `Unit` states its source, callable, resource demands and either the source-reported size or an operator-supplied bound. A `Task` makes one product for one day; it reads retrieval units, preceding tasks' products or held products from a store. `Work` rejects unknown units and dependencies that do not name an earlier task. A held product has no generating rule: immediately before calling the step function, the runner checks that the product exists and its record still has the digest used to judge it.

`write_workflow(work, order)` emits a table of named steps and one Snakemake rule per used kind (`fetch`, `make`, `delete`). A make step's `after` edges name its fetches and predecessor makes. When raw files are not retained, each deletion waits for its fetch and all direct readers to end. Deletion can run after a reader failed; it does not require the reader's output to exist or its ending to be `done`.

## Keep raw data within a space budget

`find_order` accounts for bytes already occupied. With a limit and deletion enabled, it groups tasks that share downloads, first tries wanted task order and then a greedy alternative when needed. A refusal states a byte count that would fit the best order it found, not a proof that every smaller limit is impossible. With no limit or with `keep_raw`, the planner adds no deletion waits and reports all unit bytes plus the already occupied bytes as its peak.

A fetch's `waits` edges are capacity constraints, not data inputs. They point to earlier deletions needed to free enough space; the step runner will not fetch if any of those deletions did not finish `done`. By contrast, an unsuccessful `after` ending for a make step produces `not_possible` with the upstream cause. Both kinds of edges use ending files as scheduler inputs.

## Profiles and the cluster boundary

`write_profile` checks step demands against the selected machine mode, including rounded-up MB and per-source simultaneous request limits when configured. A local profile sets shared cores and memory. `batch_job` selects the Slurm executor, sets the job limit and account, partition and runtime defaults, and keeps deletions local. `1_job_many_srun_tasks` reserves one core and the main process's memory from the allocation before setting the engine's shared budget. `run_engine` starts Snakemake with the run folder's `Snakefile` and `profile`, suppresses ambient `SNAKEMAKE_*` settings, and places its own Python's directory first on `PATH`.

Internal profile generation does not provide a supported project-to-cluster launch. The [cluster image](../../docs/cluster-image.md) can run individual package commands in Apptainer; `run.image` can name that image on a machine, but the package does not yet distribute a project over cluster jobs. The query command saves a request; it neither retrieves files nor makes a product. The [legacy Slurm wrappers](legacy-hpc-execution.md) are a separate execution path.

The unreleased acquisition module (`python -m hydro_fetch.acquisition.command`) can look up sources, use a saved request and look-up results to plan missing days, and directly fetch or delete units from that plan. Its plan is not an orchestration `Work` specification, and its command handlers do not launch the workflow engine. This path ends at raw files, not canonical products.

## Read run outcomes, not just process exits

A step writes `endings/<step>.started` before invoking its work. An ordinary exception with retries remaining returns nonzero without a final ending. A success, an exhausted retry allowance or an upstream `not_possible` outcome writes `endings/<step>.json` atomically and exits zero so downstream rules can inspect the result. A halting error writes a failed ending and `halt.json`; new work checks for that marker before running.

`settle` builds one outcome per planned step, including those without a JSON ending. A step that started or was ready in an unhalted run is treated as failed from outside; otherwise it is `not_started`, with the halt or wait recorded as its cause. `exit_status` derives the run result from those outcomes: it takes the lowest failed status (configuration before retrieval before processing), or zero when none failed. A zero from an individual step that produced an ending is not evidence that its work succeeded.

See [Source files and the raw store](../workflows/source-files-and-raw-store.md) for the distinct acquisition and raw-store lifecycle.
