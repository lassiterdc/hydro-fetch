# Hydro Fetch
<!-- passage: what-it-is
system: product
needs: [delivery]
relies: [function:hydro_fetch.product.identity.reconstruct_identity,
  function:hydro_fetch.product.container.payload_digest, function:hydro_fetch.delivery.deliver.deliver]
-->

Hydro Fetch is a Python package that records, compares and delivers rainfall and water-level products for hydrologic models. No download of it ends in a product yet: it works on a product that you already have.

## Installation
<!-- passage: install
system: packaging-and-release
relies: [file:.github/workflows/publish.yml]
-->

<!-- output: hidden -->
```bash
pip install hydro-fetch
```

## Documentation
<!-- passage: documentation
system: documentation-and-examples
relies: [file:docs/host.yaml]
-->

The pages are at [hydro-fetch-docs.daniel-lassiter.workers.dev](https://hydro-fetch-docs.daniel-lassiter.workers.dev/): start with
[installation](https://hydro-fetch-docs.daniel-lassiter.workers.dev/en/latest/installation/) and with
[what the package cannot do yet](https://hydro-fetch-docs.daniel-lassiter.workers.dev/en/latest/limits/). The file
`CONTRIBUTING.md` of [the repository](https://github.com/lassiterdc/hydro-fetch) says how to work on
the code.

## Citing
<!-- passage: citing
system: packaging-and-release
relies: [file:CITATION.cff]
-->

Cite Hydro Fetch with the metadata in `CITATION.cff`. The DOI of the software as a whole, across its versions, is [10.5281/zenodo.25849674](https://doi.org/10.5281/zenodo.25849674).

## License
<!-- passage: license
system: packaging-and-release
relies: [file:LICENSE, file:THIRD_PARTY_NOTICES.md]
-->

Licensed under the GNU Affero General Public License v3.0 or later
(`AGPL-3.0-or-later`); the text is in `LICENSE`.
The legacy corpus under `_old_code_to_refactor/`, old scripts of the repository that are not part of
the package you install, is carried under the same
licence, except the four scripts absorbed from `multidriver-swg` at
`1fba5826d024cf10ffb5d31ebd268b2900c48651` under
`_old_code_to_refactor/from_multidriver_swg/`, which carry the MIT licence;
see `THIRD_PARTY_NOTICES.md` for the audit and
notices. Version 0.1.0 was published under the MIT licence.
