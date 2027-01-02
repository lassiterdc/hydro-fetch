# What Hydro Fetch cannot do yet
<!-- passage: what-is-missing
system: product
relies: [file:src/hydro_fetch/product/options.yaml]
-->

These limits describe the released package. The development checkout may have work that has not been released.

## Make a product from a download
<!-- passage: no-download
system: product
relies: [file:src/hydro_fetch/product/options.yaml, dataset:mrms_v12, dataset:mrms_pass2_1hr, dataset:mrms_reanalysis,
  dataset:aorc, dataset:tide_gage_level_6min, dataset:tide_gage_level_1hr, dataset:tide_gage_prediction_6min,
  option:duplicate_records.refuse, file:src/hydro_fetch/normalization/normalize.py,
  file:src/hydro_fetch/normalization/sources/__init__.py,
  file:src/hydro_fetch/normalization/sources/mrms_reanalysis.note.yaml]
-->

The development checkout lists datasets and method options in its registry, `options.yaml`. It
supports three datasets of MRMS rainfall (`mrms_v12`, `mrms_pass2_1hr` and `mrms_reanalysis`, the
reanalysis of 2001 to 2011), the AORC rainfall analysis (`aorc`) and three datasets of NOAA tide
stations (`tide_gage_level_6min`, `tide_gage_level_1hr`, `tide_gage_prediction_6min`). A project
that names a dataset the registry does not support is refused. The checkout can download the
files of these datasets and make products from the downloads except for `mrms_reanalysis`.
When making a product from a download in the checkout, the default option `refuse` keeps one of
two records for the same time if their values and coordinates agree, ignoring the source file name.
Otherwise it refuses the product.

## Make a product with a command
<!-- passage: no-command
system: query
relies: [script:src/hydro_fetch/query/command.py]
-->

The command of `hydro_fetch.query.command` saves a [request](projects.md#the-command). No command
that is released makes a product from a source.

## Run on a cluster
<!-- passage: no-cluster-run
system: product
relies: [file:src/hydro_fetch/orchestration/steps.py]
-->

You can run a command in the [cluster image](cluster-image.md), which carries the libraries. The
package has no supported way to spread the work of your project over the jobs of a cluster.

## Correct rainfall
<!-- passage: no-correction
system: product
relies: [file:src/hydro_fetch/product/options.yaml]
-->

The registry lists no method that corrects one product by another.

## What this means for a first example
<!-- passage: first-example
system: documentation-and-examples
relies: [file:src/hydro_fetch/product/emit.py]
-->

The [pages for Python](index.md#from-python) start from a product that already exists. The package
ships no sample product; the pages offer products with made-up values for download. If you already
have prepared values for a dataset you have [added to the registry](extending.md#add-a-dataset),
`hydro_fetch.product.emit.emit` writes them as a product. Supply their origin and a run context
naming the code and settings used.
