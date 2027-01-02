# What Hydro Fetch cannot do yet
<!-- passage: what-is-missing
system: product
relies: [file:src/hydro_fetch/product/options.yaml]
-->

Each heading below is something you may want to do and cannot do yet.

## Make a product from a download
<!-- passage: no-download
system: product
relies: [file:src/hydro_fetch/product/options.yaml, dataset:mrms_v12, dataset:mrms_pass2_1hr, dataset:mrms_reanalysis,
  dataset:aorc, dataset:tide_gage_level_6min, dataset:tide_gage_level_1hr, dataset:tide_gage_prediction_6min]
-->

The registry of the package is its list of datasets and method options, the file `options.yaml`. It
supports three datasets of MRMS rainfall (`mrms_v12`, `mrms_pass2_1hr` and `mrms_reanalysis`, the
reanalysis of 2001 to 2011), the AORC rainfall analysis (`aorc`) and three datasets of NOAA tide
stations (`tide_gage_level_6min`, `tide_gage_level_1hr`, `tide_gage_prediction_6min`). A project
that names a dataset the registry does not support is refused. The package can download the files of
these datasets, but that part is not released, no page explains it yet, and it ends in files and not
in a product.

## Make a product with a command
<!-- passage: no-command
system: query
relies: [script:src/hydro_fetch/query/command.py]
-->

The command of `hydro_fetch.query.command` saves a [request](projects.md#the-command). No command
makes a product from a source.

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

A first example cannot start from a source. The [pages for Python](index.md#from-python) start from a
product that already exists. The package ships no sample product, and no page shows how to make one.
The pages offer products with made-up values for download, so that you can follow their examples.
Writing one takes code of your own, which retrieves the values of a dataset you have
[added to the registry](extending.md#add-a-dataset) and hands them to `hydro_fetch.product.emit.emit`.
