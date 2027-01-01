---
type: workflow
title: Fetch, record, and open source files
description: How to stage transfers, publish numbered raw-store records, approve source changes, and reopen an input by day and grid rectangle.
tags: [acquisition, raw-store, provenance, transfer, spatial-subsetting]
verified:
  - by: openwiki/0.9.0
    at: 2027-01-01T05:25:58.978Z
sources:
  - id: openwiki-source-fb74be8ef3d312ff1555014b
    resource: repo://src/hydro_fetch/acquisition/claim_check.py
  - id: openwiki-source-8ca896cb7b285ef22063cce7
    resource: repo://src/hydro_fetch/acquisition/claim.py
  - id: openwiki-source-6f3c3d24b9af0b446f8b20c5
    resource: repo://src/hydro_fetch/acquisition/input.py
  - id: openwiki-source-f2391ed19aa5b23d95612bc6
    resource: repo://src/hydro_fetch/acquisition/records.py
  - id: openwiki-source-64eebaff0987414de4ff480d
    resource: repo://src/hydro_fetch/acquisition/transfer.py
  - id: openwiki-source-71bd46582d49a73174bf788b
    resource: repo://src/hydro_fetch/query/verdict.py
generated: { by: "omp", at: "2027-01-01T05:25:58.978Z" }
---

# Fetch, record, and open source files

The installable `hydro_fetch.acquisition` modules are building blocks. The caller chooses a source and the files that make up a retrieval unit, supplies day and area coverage, and chooses a reader for the file format. For archive-specific download scripts, see [Acquiring MRMS and AORC precipitation](precipitation-acquisition.md).

## List and stage the bytes

Use `S3Source`, `WebSource`, or `LocalSource` to obtain `Listed` entries with a name, address, and source mark and length when available. S3 lists an unsigned bucket by prefix and follows continuation tokens. A web listing is not a generic directory parser: `WebSource.list` asks the caller's `read_page` to turn each response into entries and an optional next address. The local source walks the tree and marks files with modification time and size.

Use `fetch_files` with a staging directory under `runs/{run}/incoming/` for new raw-store downloads. It writes a `.part` file, computes length and SHA-256, and renames a completed file to its staging name. Only transient failures are retried; a changed source mark, refused request, or unrecognized reply is not. `TransferFailed` reports all lacking files after the batch is attempted. Completed files stay in staging even when the batch fails; staging does not publish a retrieval record.

Set `most_bytes` to cap the bytes in staging for a batch. Existing files and in-progress parts count against the same allowance, including with parallel transfers. When a write would exceed it, that file is reported as lacking with a `TooLarge` reason; removing a failed part returns its allowance.

A caller can skip fetching via `records.held`: it returns an existing file only if the current record in that archive has the same non-null mark and the bytes still match the recorded length and digest. The caller supplies coverage and a store-relative path when constructing each `RetrievedFile`.

## Hold the raw-store claim and publish

`claim_store` creates `claims/{number}.json` by hard-linking a fully written temporary file. A second independent start is refused while the highest claim is open, even for the same run name. Workers that are part of that run can use `join_claim`. The claim has no automatic expiry: `give_back` writes its end marker, and `state_ended` explicitly ends the specified claim number without ending a later claim. Use `claimed` for scoped release. On a shared filesystem, run `python -m hydro_fetch.acquisition.claim_check run DIR --rank 0 --starts N` on one host and the equivalent with `--rank 1` on the other, using the same fresh directory. Then run `python -m hydro_fetch.acquisition.claim_check summary DIR` and read the printed verdict; both `supported` and `not supported` exit with zero.

`publish_unit` checks the open claim and compares staged file facts to the archive history before placing the bytes and appending `records/{archive}/{number}.json`. `keep=True` places them under `files/{digest[:2]}/{digest}-{name}`; otherwise they go under `runs/{run}/files/{digest}-{name}`. Retrieval records capture the run, claim, job, previous retrieval of the unit, and source and coverage facts for every file. Numbered entries are allocated without overwrite: if another job wins the number, the publisher rereads and recomputes the comparison; a second retrieval of the same unit under the same claim is refused. Readers walk consecutive numbers until the first missing entry.

## Approve a change to the historical source

The archive's latest entry for each name determines its state: a content digest or `withdrawn`. A changed digest, withdrawal, or return after withdrawal is separate from a transfer failure. If a transition is not accepted, the record API writes `changes/{digest}.json` and raises `SourceChanged` with the digest and path. Review the list, then explicitly pass its digest as `accepted` under a later claim. A matching list must name the same archive, file, previous entry number, and before/after states. `withdraw` appends a withdrawal rather than rewriting the earlier retrieval.

`judge_raw` is a [request coverage check](project-requests-and-store-verdicts.md), not a retrieval or disk-integrity check. It compares requested source facts and marks against the records supplied in write order. For each archive and file, the latest entry wins: a withdrawal or run-only retrieval removes the file from the kept set. A period is held only if the kept set supplies all needed source files with matching marks.

## Open a recorded input and cut it to a rectangle

An `InputDescription` names a logical store, either an archive and record number or a relative product path, requested days, and an optional rectangle. `open_input` resolves the store through the caller's mapping. For a retrieval it passes the reader `InputFile` values for files whose coverage intersects the requested days, in record order; it rejects a missing or wrong-length selected file before calling the reader. The returned `Input.facts` is the retrieval record. For a product, the reader gets the local path and `Input.facts` holds the JSON sidecar; see [Artifact identity and provenance](../products/artifact-identity-and-provenance.md). The caller supplies a reader that opens data without loading its values and closes a successful result.

With no rectangle, the reader's data passes through without a grid check. With a rectangle, specify west, south, east, north in the grid's own CRS. The reader must supply the CRS and regular, one-dimensional `float64` spatial coordinates recognized by rioxarray. `cut` reconstructs the first centre and step as fractions and compares the requested bounds to cell edges rounded to the nearest double. An exact edge does not include the cell beyond it; a request entirely outside or sharing only an outer edge raises `OutsideGrid`. The box passed to rioxarray lies a quarter cell inside the outer edges of the chosen cells and does not auto-expand.
