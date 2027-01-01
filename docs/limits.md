# What Hydro Fetch cannot do yet
<!-- passage: what-is-missing
system: documentation-and-examples
relies: [file:src/hydro_fetch/product/options.yaml]
-->

Each heading below is something you may want to do and cannot do yet.

## Download data from a source
<!-- passage: no-download
system: product
relies: [file:src/hydro_fetch/product/options.yaml]
-->

The registry of the package is its list of datasets and method options, the file `options.yaml`. It
lists no dataset, so a project that names one is refused. No download of a named source of rainfall
or water levels is ready to use.

## Make a product with a command
<!-- passage: no-command
system: query
relies: [script:src/hydro_fetch/query/command.py]
-->

The command of `hydro_fetch.query.command` saves a [request](projects.md#the-command). No command
retrieves data or makes a product.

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
Writing one takes code of your own, which retrieves the values of a dataset you have
[added to the registry](extending.md#add-a-dataset) and hands them to `hydro_fetch.product.emit.emit`.
