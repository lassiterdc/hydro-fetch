---
type: workflow
title: Resample canonical products in time and space
description: Explains how resolved requests drive temporal aggregation and how alignment samples a variable onto another time axis and grid without writing a product.
tags: [resampling, aggregation, alignment, time-series, grid]
verified:
  - by: openwiki/0.9.0
    at: 2027-01-02T05:57:08.904Z
sources:
  - id: openwiki-source-06b65fc9252bf5deb7a0dbed
    resource: repo://docs/python/change-time-step.md
  - id: openwiki-source-a576f0803fb85ccd624ace8e
    resource: repo://src/hydro_fetch/product/options.yaml
  - id: openwiki-source-589f33c7688a74b150f0519c
    resource: repo://src/hydro_fetch/product/series.py
  - id: openwiki-source-1f08c56893e5a48c1e726d56
    resource: repo://src/hydro_fetch/query/request.py
  - id: openwiki-source-6bfe2e150b9b14422ce6391c
    resource: repo://src/hydro_fetch/resampling/aggregate.py
  - id: openwiki-source-99b66e8e53a86c7864e2a4e7
    resource: repo://src/hydro_fetch/resampling/align.py
  - id: openwiki-source-9763d5a5a4e84a4f52ef8676
    resource: repo://src/hydro_fetch/resampling/calendar.py
  - id: openwiki-source-735744188cb39d7a6e3515a2
    resource: repo://src/hydro_fetch/resampling/reducers.py
  - id: openwiki-source-4dca6eb3a6887f8d56a0502c
    resource: repo://src/hydro_fetch/resampling/share.py
generated: { by: "omp", at: "2027-01-02T05:57:08.904Z" }
---

# Resample canonical products in time and space

## Choose the API

[`aggregate`](../../docs/python/change-time-step.md) applies the ordered steps from a resolved request to existing canonical products and emits a new canonical artifact. `align` takes one `Sampled` variable and a target `Axis` (time stamps, position, time step and optional grid), returning another `Sampled` with values, measured shares, and steps in execution order. It writes nothing; values are normally lazy, except for the legacy `average_one_area` method. Neither API estimates or applies bias corrections.

## Aggregate a request entry

Read the saved request and pass `request.steps(label)`, the covered first and last day, `request.requested_extent(...)`, and `request.lost_days(label)` alongside the parent paths and a `RunContext`. Supply parents in time order: joining refuses repeated or backward times and incompatible grids or variables. Later steps' input margins determine the days earlier steps must produce. Each step must belong to resampling, accept the current quantity kind and instant/period form, and return the result kind, time form, and step declared in the registry.

Aggregation works on each parent variable that declares a quantity kind. It emits `{variable}_time_share` and `{variable}_area_share` where present, and records parent identities, applied steps, and requested versus held extent. Parent values are read lazily in time blocks with one file open at a time. A result no larger than one quarter of the supplied memory budget is computed before writing; larger results stay chunked for emission.

## Preserve the meaning of the quantity and its support

| Temporal operation | Meaning |
| --- | --- |
| `sum` | Integrate a period rate over measured time, or add measured amounts. Refuses levels. |
| `mean` | Time-weight period rates or levels, convert an amount to a rate over measured time, or average equally weighted instantaneous level readings. |
| `max`, `min` | Return an extreme rate over periods or an extreme level; amounts are refused. Partial coverage can miss the true extreme. |
| `instantaneous` | Take a level reading exactly at the new period start. It remains an instant, not a period average. |

An instantaneous rate must first acquire a period. `instant_rate_period=from_stamp` holds the rate for one input step after its stamp; `to_stamp` holds it for one step before its stamp and needs a following day of source support. A new border may split a source period only if its time share is full, and prior operations may require full area share as well. The measured fraction is recorded independently of the output value. No measurement, or a share below `smallest_share`, yields a missing value; ordinary `sum` never scales up to the full period.

## Request whole UTC months or years

A request touching part of a `P1M` or `P1Y` period expands read support to the full UTC calendar period, including any closing files required by the source. For example, a July 15 request can yield the July value stamped at July 1 while retaining the requested extent. The calendar kernel rejects bounds that do not span complete calendar periods. Ordinarily the request waits for the necessary published files. An accepted lost day is not waited for; periods beginning on it count as unmeasured even if data later arrive, until the declaration is removed. For a parent with multiple datasets, aggregation drops a day only if it is listed for every contributing dataset of that parent. Store reuse compares loss declarations for the relevant periods.

## Align for comparison

A changed grid needs a `spatial_method` step and compatible coordinate systems. `average` weights by overlapping area, `nearest` uses the cell under the target center, and `bilinear` interpolates around that center subject to its margin. For a target period spanning multiple source values, give a `temporal_reducer` whose step length matches the target and whose settings include `smallest_share`. When using no reducer, pass `smallest_share` directly: `within_period` holds a rate or apportions an amount by duration; it refuses to hold a period level over shorter periods. `align` rejects steps from the wrong decisions and refuses an instant-producing result on a period target. It regrids before shortening periods and after lengthening them, so fewer time slices are regridded.

## Reproduce earlier values deliberately

Four compatibility options reproduce older behaviors without a minimum-share threshold. `sum_scaled_up` multiplies a measured mean by the whole length, using the old every-fourth-year leap rule. `fill_forward` and `fill_backward` carry instantaneous rates minute by minute across gaps, with forward fill also carrying past missing readings. `average_one_area` runs eagerly and writes zero for cells the old reprojection treated as no data. These are explicit registry options, not defaults for modern coverage handling. `align` rejects `sum_scaled_up` as its reducer because it has no `smallest_share`.

## Related pages

- [Project requests and store verdicts](project-requests-and-store-verdicts.md): resolving steps, support, and available artifacts.
- [Product profile and method options](../products/profile-and-method-options.md): physical facts and method declarations.
- [Artifact identity and provenance](../products/artifact-identity-and-provenance.md): extent, parents, and identity of emitted products.
- [Temporal normalization and bias correction](temporal-normalization-and-bias-correction.md): legacy workflows beyond alignment.
