# Hydro Fetch

Retrieve and process hydrologic datasets including MRMS radar rainfall and AORC precipitation data.

## Installation

```bash
pip install hydro-fetch
```

> **Note**: PyPI publishing requires one-time setup of [trusted publishers](https://docs.pypi.org/trusted-publishers/) on pypi.org and test.pypi.org.

## Quick start

```python
import hydro_fetch
```

## Documentation

Full documentation at [ReadTheDocs](https://hydro-fetch.readthedocs.io/).

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md) for setup and contribution guidelines.

### Running the tests

```bash
uv run --locked --extra test pytest
```

Each run ends with a record: the code it tested, the tests it ranged over, and one of three verdicts — `pass`, `fail` or `VOID`. `VOID` means the run loaded `hydro_fetch` from another file than this checkout. The verdict counts, not the numbers of pytest's own report, which show no failure for an interrupted run. `--junitxml=PATH` writes the same facts into the report's test suite, and `--purpose TEXT` states the claim the run is to support.

`--locked` refuses to run when `pyproject.toml` and `uv.lock` disagree. After a change to the dependencies, run `uv lock` and commit the result.

### Running the tests on the cluster

```bash
scripts/submit_tests [--purpose TEXT] [COMMIT]
```

This submits the whole suite of one commit as a Slurm job, the last commit of the checkout unless one is named. Set `HYDRO_FETCH_PROJECTS` to your copy of the private projects repository and `HYDRO_FETCH_MACHINE` to the name of a machine file in it that has a `slurm` entry. Work has to be committed first: with a changed or untracked file nothing is submitted.

The job reserves 8 cores and 16 GB and runs the tests in 8 processes with `pytest-xdist`. A commit whose lock file has no `pytest-xdist` is tested in one process. A test whose process crashes, or that runs longer than 15 minutes, counts as failed.

The job installs the libraries on the local disk of its node, because an environment on a shared disk makes the tests slow. If the installation fails, no test runs and `output.txt` says so.

The command prints the job and its run folder, below the `outputs_root` of the machine file. After the job the folder holds the output, `output.txt`, and, if tests ran, the record, `record.xml`. The command ends with 0 as soon as the job is queued, so read the verdict in the record. A job that is cancelled or killed leaves its folder; remove it by hand.

## Citing

Cite Hydro Fetch with the metadata in [CITATION.cff](CITATION.cff). The DOI of the software as a whole, across its versions, is [10.5281/zenodo.25849674](https://doi.org/10.5281/zenodo.25849674).

## License

Licensed under the [GNU Affero General Public License v3.0 or later](LICENSE)
(`AGPL-3.0-or-later`).
The legacy corpus under `_old_code_to_refactor/` is carried under the same
licence, except the four scripts absorbed from `multidriver-swg` at
`1fba5826d024cf10ffb5d31ebd268b2900c48651` under
`_old_code_to_refactor/from_multidriver_swg/`, which carry the MIT licence;
see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for the audit and
notices. Version 0.1.0 was published under the MIT licence.
