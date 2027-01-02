---
type: architecture
title: Artifact identity, emission, and provenance
description: How hydro-fetch records the sources and methods behind an artifact, publishes the artifact and its RO-Crate sidecar, and reads that evidence when deriving another product.
tags: [products, identity, provenance, netcdf, zarr]
verified:
  - by: openwiki/0.9.0
    at: 2027-01-02T05:57:08.904Z
sources:
  - id: openwiki-source-06b65fc9252bf5deb7a0dbed
    resource: repo://docs/python/change-time-step.md
  - id: openwiki-source-4130c9bb72da7b02b40cae06
    resource: repo://docs/python/compare-products.md
  - id: openwiki-source-f2391ed19aa5b23d95612bc6
    resource: repo://src/hydro_fetch/acquisition/records.py
  - id: openwiki-source-93e6971d9eb68b6074840b4d
    resource: repo://src/hydro_fetch/delivery/deliver.py
  - id: openwiki-source-914226a9eab443e01dbd49e9
    resource: repo://src/hydro_fetch/delivery/swmm_series.py
  - id: openwiki-source-b9a05eb481a222ca50b605b8
    resource: repo://src/hydro_fetch/product/container.py
  - id: openwiki-source-2e674159b17d0309113e2e99
    resource: repo://src/hydro_fetch/product/emit.py
  - id: openwiki-source-edf675fb10e2eb597bbdb302
    resource: repo://src/hydro_fetch/product/identity.py
  - id: openwiki-source-a6b5cc2545cb6b78e46c4070
    resource: repo://src/hydro_fetch/product/names.py
  - id: openwiki-source-87a038027795c9171eee9772
    resource: repo://src/hydro_fetch/product/profile.yaml
  - id: openwiki-source-fe714e1e1e30b9a2ddd7621b
    resource: repo://src/hydro_fetch/product/projection.py
  - id: openwiki-source-f13f479d658495e262f36742
    resource: repo://src/hydro_fetch/product/record.py
  - id: openwiki-source-1206da53e0533eb1e7ce8301
    resource: repo://src/hydro_fetch/product/relation.py
  - id: openwiki-source-6b07817d7ac51b780b83a166
    resource: repo://src/hydro_fetch/product/schema.py
  - id: openwiki-source-589f33c7688a74b150f0519c
    resource: repo://src/hydro_fetch/product/series.py
  - id: openwiki-source-fa4cdf706c5f17032c3da373
    resource: repo://src/hydro_fetch/product/transform.py
  - id: openwiki-source-6bfe2e150b9b14422ce6391c
    resource: repo://src/hydro_fetch/resampling/aggregate.py
generated: { by: "omp", at: "2027-01-02T05:57:08.904Z" }
---

# Artifact identity, emission, and provenance

## From data to identity

[`emit`](../../src/hydro_fetch/product/emit.py) takes an `Artifact` (an xarray dataset, output path, class, format, declared variables and extents), an origin, and a `RunContext` with code and configuration identities. A `FromRequest` origin supplies a source entry and one or more retrieval events; a `FromParents` origin supplies artifact paths and input roles. Either can supply ordered method steps. The emitter checks the named variables against the dataset and requires supported registry entries for new product steps and the retrieved source. Requested and held extents are recorded separately.

[`identity.py`](../../src/hydro_fetch/product/identity.py) represents lineage as `source_list` and `step_list`. A source key comes from dataset, version, and how the data arose; a step key comes from decision, option, settings, and input keys grouped by role. Final coverage and a step's `produces` list are not part of its key. A final mark identifies variables the entry directly produced and any axis ranges where its coverage is partial.

For a step with no explicit inputs, `derive` connects the first step to the parents' final entries by role, and subsequent steps to the previous step. The last step producing an output variable receives its final mark; untouched variables inherit clipped parent coverage. The result keeps only final entries and their ancestors, ordering sources by key and steps after their dependencies with ties broken by key. The keyed merge refuses coverage it cannot express with one set of independent axis ranges for all the variables of an entry. `reconstruct_identity` reads the two in-band lists and checks the keys without consulting a sidecar. `history` works on that identity, returning the entries behind a variable and requested extent or reporting uncovered extent instead.

An acquisition retrieval record is not a product provenance record. The [raw store](../workflows/source-files-and-raw-store.md) keeps a numbered history separate from the downloaded bytes, with per-file source addresses, marks, lengths, digests and root-relative paths. Product emission takes a `Retrieval` in `FromRequest` or reads parent artifacts in `FromParents`; it does not read the raw-store journal as an artifact sidecar.

## Physical declarations and writes

The output class and profile determine which physical and extension fields can carry forward. An explicit output fact updates the field; an applicable, carryable unstated fact carries only if all parents record the same value, including coverage of every output variable for a per-variable physical declaration. The schema rejects missing required or contradictory facts, omits unstated optional fields, and writes `"not applicable"` for inapplicable physical fields. It rejects variables with no valid value, non-boolean variables stored as integers without a missing-data marker, and numeric markers that decode to zero.

The format writer embeds the deterministic fields as scalar `hf_<field>` coordinates and the RO-Crate 1.2 graph as `hf_record` in a netCDF file or a Zarr directory. `<artifact>.provenance.json` holds the same graph plus the current run's supplied volatile facts. Retrieval facts (URI, retrieval time, byte length, and supplied digest) are part of the graph, not sidecar-only run fields.

With a plain path, `emit` refuses an existing target. The writer stages both outputs under the held name's `new/` directory, then publishes the sidecar before the artifact. A first write interrupted between renames can leave the sidecar alone; the next name hold recovers by removing it. A caller can explicitly hold a name for replacement. That path moves the old pair into `replacing/` before publishing the new pair; recovery restores the old pair if publication did not finish, or moves it into numbered `aside/` storage if it did.

## Delivery writer boundary

[`deliver`](../../src/hydro_fetch/delivery/deliver.py) opens a canonical container, records applicable stamp changes, gap treatments, units, clock and name transformations as method steps, and calls `emit` with the input artifact as its parent. The selected profile writer shares the staged publication path above, but not the container's metadata channel: SWMM writes record fields to comment headers, while CSV, JSON and shapefile use the sidecar for the provenance record. The [delivery forms](../integrations/model-product-delivery.md) are consumer outputs; the container reader used for parent evidence does not dispatch to their readers.

Temporal resampling is another caller of the canonical writer: [`aggregate`](../../docs/python/change-time-step.md) takes parent paths and resolved method steps, constructs a new artifact with its actual and requested extents, and calls `emit` with `FromParents`. Unlike model delivery, it changes the product's sampling before publication.

## Reusing parent evidence

`read_parent` calculates the parent's logical payload digest, then prefers the sidecar and falls back to `hf_record` only when no sidecar is present. A malformed record is an error, not a trigger for fallback; the reader also rejects an incompatible major version of the hydro-fetch profile. The logical digest covers stored variable values, dimensions, shapes, dtypes, and variable attributes, but excludes provenance fields, file-level attributes, chunking, and compression.

Product identity describes lineage, not stored values. Compare `payload_digest` for the stored variables and their metadata, `reconstruct_identity` for the lineage, and `lasting_digest(sidecar)` for the canonical record without volatile facts. The last comparison stays stable when a run later stamps its end time into the sidecar. A parent with a record is linked using both the payload digest and the nonvolatile record, so a change to either can make it a different input even when its product identity stays the same.

To locate a payload difference, compare the values as well as the coordinates: xarray subtraction in the [comparison example](../../docs/python/compare-products.md) keeps only shared times and places. The method relation used for store matching is a different question. `declare_relation` reads profile field rules and registered setting relations, and takes the strongest spatial and temporal window dependence among the supported product steps; it does not compare payload values.

The child graph folds in the parents' graphs without their volatile run facts. A parent without a record still appears as a digested input, but breaks `chain_complete`; an already incomplete parent propagates that status. A record must have at least one input, and a retrieval-only record is complete by construction. Chain completeness reports continuity of recorded provenance, not coverage of any particular variable or extent.

## Results are not product inputs

`emit` also writes a `Result`, but only from `FromProducts` and in a container. Its separate record form describes inputs by role, with file names, payload digests, available product identities and nonvolatile records; the result records methods, periods, omitted periods and limits rather than acquiring a product identity. At least one method option must give a result. `open_file` distinguishes results from products; `read_parent` refuses a result before judging its version, and `reconstruct_identity` refuses a marked result.

## Join pieces before emission

`join_in_time` works on datasets, not file paths. It requires matching measured variables, units and coordinates off the time and designated label axes, plus strictly increasing times across pieces in the supplied order. Designated label axes are unioned, introducing missing values where a piece lacks a label. The join drops piece provenance coordinates, conflicting attributes and inherited storage encoding: retaining the first piece's packed dtype or scaling could change later values when the join is written. Emitting the joined data is a separate operation.

Related: [Scope and data flow](../architecture/scope-and-data-flow.md) and [Product profile and method options](profile-and-method-options.md).
