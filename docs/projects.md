# The folder for projects
<!-- passage: the-folder-for-projects
system: estate
relies: [project-file:stores_file, store-list:stores, machine-file:stores, machine-file:outputs_root,
  script:src/hydro_fetch/query/project.py]
-->

The folder for projects, called the estate, is a folder of your own, apart from the package. It holds
your projects and says where each machine keeps its data. A store is a folder that holds source files
as they were retrieved, or finished products. A domain is a folder name of your choice that groups
projects. Each file of the estate has one purpose:

| File | What it is for | Its keys |
| --- | --- | --- |
| `{domain}/{project}/fetch.yaml` | The project file: which products are wanted, where and when. | [Project file](reference/project-file.md) |
| The store list, beside it | The names of the stores and their classes. `stores_file` names it. | [Store list](reference/store-list.md) |
| `machines/{name}.yaml` | The machine file: where one machine keeps each store and its runs. | [Machine file](reference/machine-file.md) |
| A file of points or polygons | The location of a project, which `location` names, or the features of an entry, which its `features` names. | |
| A file of periods | Named periods for wanted results. | |

## Projects and requests
<!-- passage: projects-and-requests
system: query
relies: [project-file:products, script:src/hydro_fetch/query/command.py]
-->

A project says which products are wanted, for which place and days, and how they are made. The
command reads it with the [listings](#the-coverage-listing) of its sources, which say on which days
each source has data, and saves a request: one complete statement of what will be retrieved and made.
This command downloads nothing.

### A worked example
<!-- passage: worked-example
system: query
needs: [product, estate]
relies: [
  project-file:location.points, project-file:location.buffer, project-file:location.polygon,
  project-file:extent, project-file:time.first, project-file:time.last, project-file:products.*.datasets,
  project-file:products.*.input, project-file:products.*.steps, project-file:lost_days,
  project-file:excluded_periods, project-file:raw_store, project-file:retain_raw, project-file:stores_file,
  store-list:stores, machine-file:stores, machine-file:outputs_root]
-->

The example uses the dataset `mrms_v12` and its quantity `rainfall_rate`, which the registry of the
package lists. This page offers the files of the example for download.

A project is found as `{estate}/{domain}/{project}/fetch.yaml`, here `estate/norfolk/storms/`:

<!-- file: estate/norfolk/storms/fetch.yaml -->

Each entry under `products` has a label, here `rain`. Its `quantity` is one that its datasets list,
and its `class` a [product class](extending.md#add-a-product-class), such as `grid`, `time_series` or
`area_series`. A product
starts from `datasets`, or from another entry named by `input`, and `steps` lists its method choices
in order. `time` may leave out either day, and the listings then decide it; to leave out `first`, each
listing must reach back to its dataset's first day. `lost_days` are days you accept as having no
values. `extent` says what area is retrieved: `rectangle` around the location, its `shape`, or
`full_domain`, everything the dataset covers. Left out, points give the rectangle, and a polygon its
shape when it touches less than 70% of the cells of its rectangle, else the rectangle.
`excluded_periods` leaves periods out of the results; each names a `dataset` or a `product` label,
not both, with a `first` and a `last` day. The paths in `location`, `features` and `stores_file` are
relative to the project folder. `python -m hydro_fetch.query.config` prints the JSON Schema of every key.

The location is a file of points with a required buffer, or a polygon with an optional one:

<!-- file: estate/norfolk/storms/gages.geojson -->

The store list beside it names each store and its class, `raw-retrieval` or `derived`:

<!-- file: estate/norfolk/storms/stores.yaml -->

The machine file, `estate/machines/desk.yaml`, says where each store is, and under `outputs_root`
where runs write. It holds full paths, so the example makes it and the two stores in the folder that
you are in:

```bash
mkdir -p data/mrms_raw data/mrms_products estate/machines
cat > estate/machines/desk.yaml <<EOF
description: a desktop workstation
outputs_root: $PWD/data/runs
stores:
  mrms_raw: $PWD/data/mrms_raw
  mrms_products: $PWD/data/mrms_products
EOF
```

An entry that [reduces a grid to gauges or areas](python/reduce-to-features.md) also states
`features`: the `file` of points or polygons, the `name_column` that holds their names and who gave
them, `named_by`. The class is `time_series` when the file holds points and `area_series` when it
holds areas; another class, a file with both and a faulty file are refused before anything is
retrieved.

### The coverage listing
<!-- passage: coverage-listing
system: query
relies: [script:src/hydro_fetch/query/span.py]
-->

A listing states what a source said about one dataset, or one station of it, over a run of days. It
is a JSON file:

<!-- file: listing.json -->

`days` holds a state for every day from `first` to `last`: `published`, `not_published` or
`unanswered`. An unanswered day, or a day outside the run, is unknown. `station` is added for a
listing of one station. `files` lists the source files with their days, the `area` each covers and a
`mark`, any text that changes when the file does. The files of two stations need different areas,
such as `station 8638610`: a product made from other products keeps one checksum for the files that
share dataset, days and area. `looked_up_at` carries a time zone. You write the listing from what the source says it has; no page of this site shows how to obtain one yet.

Each dataset and station of the project needs exactly one listing. A listing nothing asks for is
left out. A span with an unknown day is refused, and the message names the days to look up.

### The command
<!-- passage: the-command
system: query
needs: [estate]
relies: [script:src/hydro_fetch/query/command.py, script:src/hydro_fetch/query/request.py]
-->

```bash
python -m hydro_fetch.query.command norfolk storms --coverage listing.json \
    --output request.json --estate estate --machine desk --check-stores
```

`--estate` and `--machine` default to the environment variables `HYDRO_FETCH_PROJECTS` and
`HYDRO_FETCH_MACHINE`. The machine `desk` is read from `machines/desk.yaml` of the estate.
`--coverage` takes one or more files. The request is saved to `--output` and printed, here with the
verdicts that `--check-stores` adds.

The first line gives the label, quantity, class and time step of an entry. `fill` is the share of the
cells of the rectangle that the location with its buffer touches. The `rule` line says how the buffer
was drawn; around points, each point gets its own circle. The two digests are checksums of what the
products and what the results are made from. Each `store` block after them is a
[verdict](#read-a-verdict).

| Status | Meaning |
| --- | --- |
| 0 | The request is saved. A store that cannot supply a product is an answer, not a failure. |
| 1 | An input of yours can remedy it: a wrong argument, file, listing or project, or a set that does not fit. |
| 3 | The data makes the request impossible, such as a region outside a grid. |

A run refused before the request is saved leaves no file. A store that cannot be read, and a set
that does not fit the records of another store, are found after it, so the request is there.

A saved request holds no path. `hydro_fetch.query.request.read_request` reads it and checks its
digests, and `for_days(first, last)` narrows it to some of its days without a new look-up. To take a
request further, [change the time step](python/change-time-step.md) of the products it names or
[reduce a grid to gauges or areas](python/reduce-to-features.md).

### Read a verdict
<!-- passage: read-a-verdict
system: query
needs: [product]
relies: [file:src/hydro_fetch/query/verdict.py, project-file:comparisons, project-file:retain_raw, project-file:lost_days]
-->

With `--check-stores` there is one verdict for each store and product entry, judged from the
records in the store. No values are opened.

| Line | Meaning |
| --- | --- |
| `days held` | Days the store supplies, followed by the files that hold them. |
| `days missing` | Days the store cannot supply, with each reason below the line. |
| `days not published` | Days the source has no file for. No store is expected to hold them. |
| `days accepted as lost` | Days your `lost_days` accept, so nothing waits for them. |
| `pieces of work` | The missing days, in the runs that would be made together. |
| `differs in <field>` | How the closest stored product differs from the request, and what to do. |

A raw store holds source files and no products, so the command cannot say which days it has:
it reports them all as missing, because raw files are not kept (`retain_raw: false`) or because
it does not read the raw records.

A set is an entry of the `comparisons` key that holds products, its `variants`, against one other, its
`baseline`. It has a `name`, `periods`, `measures` and `matching`, the way the products are brought
together; [Project file](reference/project-file.md) lists their keys. A set may name a product of
another store, which `--check-stores` checks by the records of that store: a set that does not fit is
refused with status 1, and an absent product is printed as
`set product absent: <product> of store <name>`.

### Wanted results
<!-- passage: wanted-results
system: query
needs: [product]
relies: [
  project-file:wanted_results.products, project-file:wanted_results.periods,
  project-file:wanted_results.smallest_share, project-file:wanted_results.options,
  project-file:wanted_results.options.limits, project-file:wanted_results.alignment,
  project-file:periods.name, project-file:periods.start, project-file:periods.end,
  rule:step_choice_fits_the_registry, rule:wanted_result_fits_its_products]
-->

`wanted_results` states checks, descriptions and comparisons of the products. Each item of the list is
a group: the options that share the same products and periods. Added to the project above:

<!-- example: wanted_results -->
```yaml
wanted_results:
  - products: {of: rain}
    periods: whole_span
    smallest_share: 0.9
    options:
      - option: wet_days
        settings: {threshold: 2.5}
        limits: {upper: 2}
```

An option gives a name, its role, to each input it takes; `wet_days` has one role, `of`. `products`
maps each role to the label of a product entry, or to a list of labels. `periods` is `whole_span`,
`each_year`, `each_month`, `month_of_year`, `{table: file.yaml}` for named periods, or a list of these.
A table file lists them, in UTC:

```yaml
periods:
  - {name: storm, start: 2024-06-10T06:00:00, end: 2024-06-11T18:00:00}
```

`smallest_share`, from 0 to 1, is the share of values a result must rest on. Only with `limits`, a
`lower` bound, an `upper` bound or both, does a result pass or fail. No code of the package computes a
result yet, so nothing applies these two. `alignment` says how the products of a comparison are
brought together: `to` names the entry that gives the grid and time step, and `method` and `reducer`
each have a `name` and `settings`. The name of `method` is an option of the decision `spatial_method`,
and that of `reducer` one of `temporal_reducer`;
[Change the time step](python/change-time-step.md#another-grid-and-time-axis) says what they do.

The options, their settings and the kinds of the products are checked when the project is read. The
package has no option `wet_days`: it stands for one that you add, and until then a project that states
it is refused.

To run the package on a cluster, read about the [cluster image](cluster-image.md).
