---
type: workflow
title: Project requests, coverage, and store verdicts
description: How Hydro Fetch validates estate configuration and caller-supplied coverage, saves a portable request, and checks raw and derived stores without running work.
tags: [query, project, coverage, request, reuse, stores]
verified:
  - by: openwiki/0.9.0
    at: 2027-01-01T05:25:58.978Z
sources:
  - id: openwiki-source-d564ae4c87d55c723425bd57
    resource: repo://docs/limits.md
  - id: openwiki-source-a8c6f663ae8078607af0ab5e
    resource: repo://docs/projects.md
  - id: openwiki-source-b92a2461d82d039ceaea9c18
    resource: repo://src/hydro_fetch/failures.py
  - id: openwiki-source-a576f0803fb85ccd624ace8e
    resource: repo://src/hydro_fetch/product/options.yaml
  - id: openwiki-source-c8c163641d8259a23babb8e2
    resource: repo://src/hydro_fetch/query/command.py
  - id: openwiki-source-1559bd8710363900cb91a6b3
    resource: repo://src/hydro_fetch/query/project.py
  - id: openwiki-source-1f08c56893e5a48c1e726d56
    resource: repo://src/hydro_fetch/query/request.py
  - id: openwiki-source-78c323fde687dd6f0eac6c9b
    resource: repo://src/hydro_fetch/query/results.py
  - id: openwiki-source-9b6f15cd798abd8529225723
    resource: repo://src/hydro_fetch/query/span.py
  - id: openwiki-source-71bd46582d49a73174bf788b
    resource: repo://src/hydro_fetch/query/verdict.py
generated: { by: "omp", at: "2027-01-01T05:25:58.978Z" }
---

# Project requests, coverage, and store verdicts

## Estate input versus portable request

An estate is a user-owned directory. `{domain}/{project}/fetch.yaml` describes the products, location, time, and ordered method choices. Project-relative files provide locations, named periods, and the store list, which classifies named stores as `raw-retrieval` or `derived`. `machines/{name}.yaml` gives those stores local roots and declares the run output root. Pass `--estate` and `--machine` or set `HYDRO_FETCH_PROJECTS` and `HYDRO_FETCH_MACHINE`. The command reads and validates the machine configuration even when it does not check store contents.

```bash
python -m hydro_fetch.query.command norfolk storms --estate estate --machine desk \
    --coverage listing.json --output request.json --check-stores
```

This command plans against the [product registry](../products/profile-and-method-options.md); it does not download data, run methods, write products, calculate results, or deliver files. The stock registry has no datasets; the [worked estate example](../../docs/projects.md#a-worked-example) assumes a locally added entry, not a packaged MRMS downloader.

## Coverage and request resolution

Supply one JSON coverage listing per required dataset and station. A listing records a timezone-aware lookup time, inclusive day bounds, and exactly one `published`, `not_published`, or `unanswered` state for each day in those bounds. It can name files with the days and area they cover and an optional mark identifying the listed version. Coverage describes what the source reported, not what exists in a local store; a day outside the listing or unanswered is unknown.

Resolution follows the product inputs and steps, resolves the requested region, and determines the days that can be made from the coverage. Omitting the first day requires listings that reach the registered first day. A needed unknown day within the resolved span is a configuration refusal naming the days to look up. An explicitly unpublished day is not the same as an accepted loss: an accepted loss is not awaited. A `next_day` closing file can be needed to complete a day without extending the requested product span.

`resolve_request` produces a document with `products`, `results`, `contents`, and `handling`. The products and results have independent digests; contents are addressed by digest. The result part holds wanted results, comparison sets and deliveries, not computed output. Handling retains logical store names and classes and the raw-retention policy, not machine roots. `Request.save` writes canonical bytes to a temporary sibling and then replaces the destination. `read_request` rechecks the product and result digests, the content digests, and that named coverage and feature content is present. `for_days(first, last)` can narrow the saved span without looking up sources again.

## What a store verdict means

`--check-stores` runs after the request is saved and printed. It checks each store against each product entry, using its readers' days and region, including margins, where the entry is needed as an input. A verdict separates held days and their files, missing days and reasons, unpublished days, accepted losses, and runs of missing days that would be made together. It does not schedule those runs.

- **Derived store:** `judge` compares finished products using their provenance sidecars, not their measured values. It checks the whole requested window first. If no artifact fits, it may check periods individually, but not for a temporally dependent method. It can show how a closest candidate differs.
- **Raw store:** the CLI passes no retrieval records to `judge_raw`. If `retain_raw` is false, the verdict says raw files are not kept; otherwise it says the CLI cannot establish what the raw store holds. A caller that supplies acquisition records can use `judge_raw` to determine which required files are recorded with their current marks. This is not a derived-product verdict; see [Source files and the raw store](source-files-and-raw-store.md).
- **Comparison sets:** sets using only project entries are checked during resolution. With store checks enabled, sets naming an external store product are checked afterward against its records. An absent product is reported without refusal; an incompatible set is a configuration error.

## Failure and execution boundary

Status `0` means the request was saved and the checks selected by the caller completed; a store missing a product is an answer, not a command error. Status `1` means changing an input can remedy the refusal, such as an invalid listing or incompatible comparison set. Status `3` means the data prevent processing, such as a location outside a grid or an unreadable finished-product record. Failures before saving do not write a new request; a post-save store refusal leaves the request available. Store checks are optional and no command takes the saved request through execution. For the separate execution machinery, see [Workflow engine](../operations/workflow-engine.md).
