---
type: development
title: Documentation build, reference generation, and review
description: Traces the published Sphinx site from written passages and source-derived reference entries through validation, editorial review, and release reading.
tags: [documentation, sphinx, reference, review, release]
verified:
  - by: openwiki/0.9.0
    at: 2027-01-02T05:57:08.904Z
sources:
  - id: openwiki-source-b7aa8518c713a86013b034d8
    resource: repo://.github/workflows/docs-links.yml
  - id: openwiki-source-295bc4bb78f6989a5a20c861
    resource: repo://.github/workflows/publish-docs.yml
  - id: openwiki-source-f2608d0d515da097485b6ec5
    resource: repo://.github/workflows/publish.yml
  - id: openwiki-source-2b5b155327623fa909564f49
    resource: repo://docs/contributing/pages.md
  - id: openwiki-source-06fb81687a1032d4e89aad54
    resource: repo://docs/pages.yaml
  - id: openwiki-source-998f86849be36c8415518127
    resource: repo://scripts/check.py
  - id: openwiki-source-b66897d2ee4544bdf65ef104
    resource: repo://scripts/docs/build.py
  - id: openwiki-source-5e3cc79199ad66a5f738948c
    resource: repo://scripts/docs/reading.py
  - id: openwiki-source-2ba270979d341a32a05d53d7
    resource: repo://scripts/docs/reference.py
  - id: openwiki-source-5d8b4cf1ff64866a256149c1
    resource: repo://scripts/docs/release_pages.py
  - id: openwiki-source-9ee358b1ab3687eca28ced97
    resource: repo://scripts/docs/review.py
generated: { by: "omp", at: "2027-01-02T05:57:08.904Z" }
---

# Documentation build, reference generation, and review

The published guide lives in `docs/`, not `openwiki/`. `docs/pages.yaml` gives the reading order and menu titles; the build refuses unlisted, missing, or duplicate pages. The `made: true` row reserves `reference/index.md` for the generator rather than a checked-in page.

## From source to site

1. `scripts/docs/build.py` selects the written passages, then copies them and the assets to a temporary tree without editorial passage marks. The development site shows all passages. A versioned site retains passages only when their system and all their `needs` are complete; a page without a retained passage drops out of the menu, and the limits page lists unfinished systems.
2. `scripts/docs/reference.py` assembles entries from project-file models, the dataset and method registry, delivery forms, the curated public functions and classes, and declared commands. Function entries come from Griffe signatures and docstrings; command entries come from the argument parsers and declared exit statuses. The generator links documented, fully qualified package names in prose and refuses an inline package name it cannot resolve. Links for supported third-party Python names use stored inventories.
3. The build checks manual-run records and, unless steps are disabled, runs the chosen executable examples before rendering. Development example runs use stored source responses; versioned runs use real sources. See [Executable documentation examples](executable-documentation-examples.md) for the execution contract.
4. Sphinx builds the copy with MyST, nitpicky references, and warnings treated as errors. The builder clears the old output first and installs the new site only after the rendered-site checks pass. It writes `contents.json` for navigation, `files.json` for served-file sizes and digests, and `record.json` for the build inputs and example evidence beside `build/docs/site`. Release CI checks the stored evidence against the tag, commit and wheel; host publication takes stored sites rather than rebuilding them. The scheduled `docs-links` check is separate and not required.

`python3 scripts/check.py docs` selects the locked Python 3.13 docs group. It invokes documentation tests, a wheel-backed site build with examples, public-text classification, language checks, repeated-sentence detection, and editorial review. It reports reference changes when it can resolve a comparison base or none is needed, and on non-tag runs it reports separately whether the release page selection would build without steps. The driver collects failures across independent commands. The `tests/documentation` directory has no test files in this checkout; the behavior described here is grounded in the implementations, not test results.

## What an editor signs off on

Written headings carry hidden passage marks. The mark names a system and what makes its text wrong if it changes: a `function:`, `option:`, `form:`, project-file field, script, or other file, for example. A passage with no dependency says `relies: nothing` and gives a reason. `review.py show` lists the work that waits; `docs/reviews.yaml` records three different decisions:

- **`confirm PAGE#PASSAGE THING`** checks one passage/dependency pair. The stored passage fingerprint is separate from the dependency's text, allowed values, default, value version, code, and call information. A changed part invalidates that pair.
- **`decide FUNCTION`** classifies a change farther down the call graph. `same` requires evidence; `different` reopens each affected pair. Confirming a pair does not itself accept a changed fingerprint for an already tracked downstream function.
- **`agree PAGE`** signs off on the whole written page. A page edit invalidates that agreement even if the individual dependency checks are still satisfied. The commands that write review records refuse self-review and do not write on GitHub Actions.

The review check also requires a passage for each supported dataset, option, and declared command. `docs/statements.yaml` records editorial obligations; missing passages are reported for unfinished systems and fail the check for completed ones.

## Release reading is a separate check

`reading.py pages --output DIR` prepares an independent reader's copy in an empty directory; pass `--tag` to read the version's selection. It includes the written and generated reference pages, menus, assets, and the root README and CONTRIBUTING pages when present. The digest covers relative file paths and bytes, excluding passage marks in the prose. `reading.py check` requires a matching digest in `docs/readings.yaml` and an answer to every question on matching records. An edited reader-visible page invalidates the record; recording the reading alone does not. The publish workflow invokes the check with the tag and blocks both a release and a trial on reading problems. The reading is not proof that examples ran or that HTML rendered.

## Related pages

- [Executable documentation examples](executable-documentation-examples.md): example execution, fixtures and recorded results.
- [Verification and release](verification-and-release.md): package, test, and publishing gates.
- [Profile and method options](../products/profile-and-method-options.md): registry and form contracts that feed the reference.
- [Project requests and store verdicts](../workflows/project-requests-and-store-verdicts.md): the user-facing planning boundary.
