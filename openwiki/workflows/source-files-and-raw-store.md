---
type: workflow
title: Fetch, record, and open source files
description: How a source look-up becomes a bounded retrieval plan, a numbered raw-store record, and an input to downstream processing.
tags: [acquisition, raw-store, provenance, transfer, spatial-subsetting]
verified:
  - by: openwiki/0.9.0
    at: 2027-01-02T05:57:08.904Z
sources:
  - id: openwiki-source-fb74be8ef3d312ff1555014b
    resource: repo://src/hydro_fetch/acquisition/claim_check.py
  - id: openwiki-source-8ca896cb7b285ef22063cce7
    resource: repo://src/hydro_fetch/acquisition/claim.py
  - id: openwiki-source-b571edc77610f1c5899ec8bc
    resource: repo://src/hydro_fetch/acquisition/command.py
  - id: openwiki-source-6f3c3d24b9af0b446f8b20c5
    resource: repo://src/hydro_fetch/acquisition/input.py
  - id: openwiki-source-ac4d7d7df9c694c7227809be
    resource: repo://src/hydro_fetch/acquisition/look_up.py
  - id: openwiki-source-4f645bb65a7e91ec332f1d9c
    resource: repo://src/hydro_fetch/acquisition/plan.py
  - id: openwiki-source-f2391ed19aa5b23d95612bc6
    resource: repo://src/hydro_fetch/acquisition/records.py
  - id: openwiki-source-7c167119a736143128d77508
    resource: repo://src/hydro_fetch/acquisition/retrieve.py
  - id: openwiki-source-96e4b352bd735e47bde575a2
    resource: repo://src/hydro_fetch/acquisition/source.py
  - id: openwiki-source-64eebaff0987414de4ff480d
    resource: repo://src/hydro_fetch/acquisition/transfer.py
  - id: openwiki-source-71bd46582d49a73174bf788b
    resource: repo://src/hydro_fetch/query/verdict.py
generated: { by: "omp", at: "2027-01-02T05:57:08.904Z" }
---

# Fetch, record, and open source files

Acquisition stops at retrievable source bytes and their record. A successful `fetch` does not normalize those bytes or publish a canonical product; the raw retrieval and the derived product are separate inputs to `open_input`. For archive-specific choices, see [MRMS and AORC precipitation](precipitation-acquisition.md) and [Coastal water levels](coastal-water-levels.md).

## Look up source coverage and plan missing days

`python -m hydro_fetch.acquisition.command` exposes `look-up`, `plan`, `fetch`, and `delete`. `adapter_for` first checks that the dataset is supported by the registry, then finds its class among the `ADAPTERS` exported by modules under `hydro_fetch.acquisition.sources`. Two adapters for one dataset are a configuration error. The adapter determines which source files answer a request and how they are grouped into retrieval units.

`look-up` writes `{dataset}[-{station}].coverage.json` for day states and `{dataset}[-{station}].found.json` for file and call facts. It asks for an extra day when a quantity has a next-day closing file, and never asks beyond the adapter's last day. An in-range day is published only if the source answered, has data for it, and the UTC day end plus the adapter's waiting time has passed. An in-range day without an answer is `unanswered`; days beyond the last day are `not_published`.

An adapter that keeps response bodies does the look-up under the run's raw-store claim, staging replies in `runs/{run}/replies`. A later look-up clears the replies for that dataset and station before asking again. A look-up without kept replies needs a claim only if it must record a withdrawal; an unaccepted withdrawal prevents new coverage and found outputs.

`plan` uses the [derived-store verdict](project-requests-and-store-verdicts.md) to select each entry's published days still lacking. It expands those days through `Request.reads`, uses the matching dataset/station look-up and the adapter's `needed` and `unit_of` methods, and emits a deterministic plan. Each file belongs to one unit per dataset. Each unit's `most_bytes` is the sum of listed lengths or, when length is unknown, explicit file upper bounds. A needed file with neither is a planning error.

## Retrieve and stage a whole unit

`fetch` joins the run's open claim. If the unit is already recorded under that claim, it returns that record. Otherwise it clears the unit's incoming staging, checks each kept reply's length and digest, and reuses any matching raw-store files. If a kept reply is missing or changed, repeat the look-up and replan: retrieval fails instead of silently substituting a new response. Only the remaining files are transferred, with the sizes of kept replies and reused files subtracted from the unit's transfer allowance. If transfers are incomplete, no retrieval record is published for the unit.


Use `S3Source`, `WebSource`, or `LocalSource` to obtain `Listed` entries with a name, address, and source mark and length when available. S3 lists an unsigned bucket by prefix and follows continuation tokens. A web listing is not a generic directory parser: `WebSource.list` asks the caller's `read_page` to turn each response into entries and an optional next address. The local source walks the tree and marks files with modification time and size.

Use `fetch_files` with a staging directory under `runs/{run}/incoming/` for new raw-store downloads. It writes a `.part` file, computes length and SHA-256, and renames a completed file to its staging name. Only transient failures are retried; a changed source mark, refused request, or unrecognized reply is not. `TransferFailed` reports all lacking files after the batch is attempted. Completed files stay in staging even when the batch fails; staging does not publish a retrieval record.

Set `most_bytes` to cap the bytes in staging for a batch. Existing files and in-progress parts count against the same allowance, including with parallel transfers. When a write would exceed it, that file is reported as lacking with a `TooLarge` reason; removing a failed part returns its allowance.

A caller can skip fetching via `records.held`: it returns an existing file only if the current record in that archive has the same non-null mark and the bytes still match the recorded length and digest. The caller supplies coverage and a store-relative path when constructing each `RetrievedFile`.

## Hold the raw-store claim and publish

`claim_store` creates `claims/{number}.json` by hard-linking a fully written temporary file. A second independent start is refused while the highest claim is open, even for the same run name. Workers that are part of that run can use `join_claim`. The claim has no automatic expiry: `give_back` writes its end marker, and `state_ended` explicitly ends the specified claim number without ending a later claim. Use `claimed` for scoped release. On a shared filesystem, run `python -m hydro_fetch.acquisition.claim_check run DIR --rank 0 --starts N` on one host and the equivalent with `--rank 1` on the other, using the same fresh directory. Then run `python -m hydro_fetch.acquisition.claim_check summary DIR` and read the printed verdict; both `supported` and `not supported` exit with zero.

`publish_unit` checks the open claim and compares staged file facts to the archive history before placing the bytes and appending `records/{archive}/{number}.json`. `keep=True` places them under `files/{digest[:2]}/{digest}-{name}`; otherwise they go under `runs/{run}/files/{digest}-{name}`. Retrieval records capture the run, claim, job, previous retrieval of the unit, and source and coverage facts for every file. Numbered entries are allocated without overwrite: if another job wins the number, the publisher rereads and recomputes the comparison; a second retrieval of the same unit under the same claim is refused. Readers walk consecutive numbers until the first missing entry.

`delete` also joins the run's open claim. It removes the unit's incoming folder and run-local bytes referenced by its newest record and planned replies, without removing any records. It refuses a unit whose newest record says the files were kept.

## Approve a change to the historical source

The archive's latest entry for each name determines its state: a content digest or `withdrawn`. A changed digest, withdrawal, or return after withdrawal is separate from a transfer failure. If a transition is not accepted, the record API writes `changes/{digest}.json` and raises `SourceChanged` with the digest and path. Review the list, then explicitly pass its digest as `accepted` under a later claim. A matching list must name the same archive, file, previous entry number, and before/after states. `withdraw` appends a withdrawal rather than rewriting the earlier retrieval.

`judge_raw` is a [request coverage check](project-requests-and-store-verdicts.md), not a retrieval or disk-integrity check. It compares requested source facts and marks against the records supplied in write order. For each archive and file, the latest entry wins: a withdrawal or run-only retrieval removes the file from the kept set. A period is held only if the kept set supplies all needed source files with matching marks.

## Open a recorded input and cut it to a rectangle

An `InputDescription` names a logical store, either an archive and retrieval record numbers or a relative product path, requested days, and an optional rectangle. `open_input` resolves the store through the caller's mapping. For a retrieval it passes the reader `InputFile` values whose coverage intersects the requested days, in first-seen order, and checks presence and length before calling the reader. A repeated file name with the same digest is read once; conflicting digests are refused. The returned `Input.facts` is the list of retrieval records. For a product, the reader gets the local path and `Input.facts` holds the JSON sidecar; see [Artifact identity and provenance](../products/artifact-identity-and-provenance.md). The caller supplies a reader that opens data without loading its values and closes a successful result.

With no rectangle, the reader's data passes through without a grid check. With a rectangle, specify west, south, east, north in the grid's own CRS. The reader must supply the CRS and regular, one-dimensional `float64` spatial coordinates recognized by rioxarray. `cut` reconstructs the first centre and step as fractions and compares the requested bounds to cell edges rounded to the nearest double. An exact edge does not include the cell beyond it; a request entirely outside or sharing only an outer edge raises `OutsideGrid`. The box passed to rioxarray lies a quarter cell inside the outer edges of the chosen cells and does not auto-expand.
