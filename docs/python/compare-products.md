# Compare two products
<!-- passage: compare-two-products
system: product
relies: [function:hydro_fetch.product.container.payload_digest]
-->

The examples read two products of water levels with made-up values, `first.nc` and `second.nc`, which this
page offers for download.

`hydro_fetch.product.container.payload_digest` gives one checksum of what a product holds: the name,
dimensions, type, shape, attributes and stored values of each variable, coordinates among them. The
record, the chunks and the compression are left out. Equal checksums mean that two products hold the
same values. Unequal ones can come from a type or an attribute alone:

```python
from hydro_fetch.product.container import payload_digest

print(payload_digest("first.nc") == payload_digest("second.nc"))
```

## How they differ
<!-- passage: how-they-differ
system: product
relies: [function:hydro_fetch.product.projection.open_file,
  function:hydro_fetch.product.identity.reconstruct_identity]
-->

Unequal checksums do not say what differs. Compare the values with xarray, and what the two were made
from with their identities:

```python
from hydro_fetch.product.identity import reconstruct_identity
from hydro_fetch.product.projection import open_file

with open_file("first.nc") as first, open_file("second.nc") as second:
    difference = second.values["water"] - first.values["water"]
    largest = float(abs(difference).max())
    print(largest)
print(reconstruct_identity("first.nc") == reconstruct_identity("second.nc"))
```

The largest difference is <!-- value: largest --> m, and both were made in the same way from the same source: two
identities are equal when their sources and steps are, and the values play no part in that. The
subtraction keeps only the times and places that both products hold, so compare the coordinates too
when they may differ. Next, [change the time step](change-time-step.md) of a product.
