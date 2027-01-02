# Hydro Fetch
<!-- passage: start
system: documentation-and-examples
relies: [file:CITATION.cff, file:LICENSE, function:hydro_fetch.product.projection.open_file,
  function:hydro_fetch.delivery.deliver.deliver, file:src/hydro_fetch/product/options.yaml]
-->

Hydro Fetch is a Python package for rainfall and water-level data for hydrologic models. It keeps with
each product a record of what it was made from, and delivers a product in the form that a model reads.
No download of rainfall or water levels
ends in a product yet; [what it cannot do](limits.md) says what else is missing.

<!-- The entrances stand in this order: Python, the command line, the cluster. Only the first is open. -->

To cite all versions of the software at once, use the DOI [10.5281/zenodo.25849674](https://doi.org/10.5281/zenodo.25849674). The
page that it leads to lists the identifier of each single version.

Hydro Fetch is free software under `AGPL-3.0-or-later`, the GNU Affero General Public License.

## From Python
<!-- passage: from-python
system: product
relies: [function:hydro_fetch.product.projection.open_file, function:hydro_fetch.product.container.payload_digest,
  function:hydro_fetch.delivery.deliver.deliver]
-->

Start with a product that you already have; [what this means](limits.md#what-this-means-for-a-first-example)
says how one comes to be.

- [Open a product](python/open-a-product.md) and read how it was made.
- [Compare two products](python/compare-products.md).
- [Change the time step](python/change-time-step.md) of a product.
- [Reduce gridded products](python/reduce-to-features.md) to gauges and areas.
- [Deliver a product](python/deliver.md) to a model.

Read [Installation](installation.md) first, then the pages above in their order.
[The folder for projects](projects.md) describes the files that say what you want, and
[Extending Hydro Fetch](extending.md) how to add to the package.
