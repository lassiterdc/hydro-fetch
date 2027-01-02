# Open a product
<!-- passage: open-a-product
system: product
relies: [function:hydro_fetch.product.projection.open_file]
-->

A product is a netCDF file or a Zarr store that holds values and the record of how they were made.
The record is also in a file beside it, whose name ends in `.provenance.json`. `open_file`, shown
below, reads the file beside the product when there is one, and else the record inside, so a product
without that file can still be read. The examples read a product of water levels named `sewells_point.nc`,
which this page offers for download. Its values are made up, and it is recorded as a series of the dataset
`tide_gage_level_1hr`.

`hydro_fetch.product.projection.open_file` gives both:

```python
from hydro_fetch.product.projection import open_file

with open_file("sewells_point.nc") as opened:
    print(opened.sort)
    print(list(opened.values.data_vars))
```

`sort` is `product`, or `result` for a file that states what a check or a description found about
products; no option of the package makes one yet. `values` is an xarray dataset, which is read when
you use it, so work with it inside the `with` block.

## What the record says
<!-- passage: what-the-record-says
system: product
relies: [function:hydro_fetch.product.projection.open_file, file:src/hydro_fetch/product/record.py]
-->

The record is an [RO-Crate](https://www.researchobject.org/ro-crate/) document, a list of entries
under `@graph`. The entry `./` describes the product. Its values are written as JSON text:

```python
import json

with open_file("sewells_point.nc") as opened:
    graph = opened.record["@graph"]
about = next(entry for entry in graph if entry["@id"] == "./")
for key in ("product_class", "units", "timestep", "timezone"):
    print(key, json.loads(about[key]))
```

`product_class` says what shape the values have: `time_series`, one series for each point or
feature, `area_series`, one series for each area, or `grid`, values on a grid of cells. [Record](../reference/record.md) lists every field.

## How it was made
<!-- passage: how-it-was-made
system: product
relies: [function:hydro_fetch.product.identity.reconstruct_identity]
-->

`hydro_fetch.product.identity.reconstruct_identity` reads the sources and the method steps of a
product:

```python
from hydro_fetch.product.identity import reconstruct_identity

identity = reconstruct_identity("sewells_point.nc")
for source in identity.sources:
    print(source.dataset, source.version, source.arose)
for step in identity.steps:
    print(f"{step.decision}.{step.option}", dict(step.settings))
print("steps:", len(identity.steps))
```

`version` is the version of the dataset, and `arose` says how its data came about, such as `observed`
or `analysis`. A step is one choice made while the product was worked on: `decision` names what had
to be chosen, and `option` the way taken, with its settings. This product came straight from one
source, so it has no steps.

## What making it again needs
<!-- passage: what-making-it-again-needs
system: product
relies: [function:hydro_fetch.product.identity.reconstruct_identity, file:src/hydro_fetch/product/record.py,
  file:src/hydro_fetch/product/options.py, file:src/hydro_fetch/product/emit.py]
-->

The record of a product retrieved from a source names each source file, with the address and
checksum:

```python
for entry in graph:
    if entry["@id"].startswith("#retrieval-"):
        print(entry["url"], entry["sha256"][:12])
```

To make the product again you need these files, the datasets and the steps above with their
settings, and the version of the values. The entry `./` states that under `value_versions`: one label
for each option used and one for the code all products share, in the form
`{"options": [{"decision": …, "option": …, "labels": […]}], "shared": {"labels": […]}}`. A label
changes when the values that the code gives change. When a product is written, an installed version
of a library covered by the shared label that is not listed for it in `options.yaml` makes the label
for that work `null`.

A product made from other products can also carry their labels. It has no `#retrieval-` entries.
Its `source_files` field groups source checksums by dataset, days and area, and its `#input-`
entries name the products it was made from, sometimes as a group. The source file names, addresses
and checksums are in the records of the products made from downloads and in the raw store, the
folder that holds files as they were downloaded.

The record is not itself a request, and no command rebuilds the product from its record alone.
Next, [compare two products](compare-products.md).
