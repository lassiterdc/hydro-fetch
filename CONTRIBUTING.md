# Contributing
<!-- passage: contributing
system: packaging-and-release
relies: nothing
because: a title with no text
-->

## The checks
<!-- passage: the-checks
system: packaging-and-release
relies: [file:scripts/check.py]
-->

You need Python 3.11 or newer and [`uv`](https://docs.astral.sh/uv/).

```bash
python3 scripts/check.py               # every check
python3 scripts/check.py style tests   # some of them
```

The steps are `style`, `tests`, `corpus`, `docs`, `scan`, `package`, `forms`, `history` and `statements`. GitHub runs the same command on every push and pull request.

## Writing the documentation
<!-- passage: writing-the-documentation
system: documentation-and-examples
relies: [file:docs/pages.yaml]
-->

[Write a page](docs/contributing/pages.md) gives the form of a page of the guide, and [the documentation editor](docs/contributing/editor.md) says who accepts it.

## Running the tests
<!-- passage: run-the-tests
system: test-result-legibility
relies: [file:tests/conftest.py, file:pyproject.toml]
-->

```bash
uv run --locked --extra test pytest
```

Each run ends with a record: the code it tested, the tests it ranged over, and one of three verdicts — `pass`, `fail` or `VOID`. `VOID` means the run loaded `hydro_fetch` from another file than this checkout. The verdict counts, not the numbers of pytest's own report, which show no failure for an interrupted run. `--junitxml=PATH` writes the same facts into the report's test suite, and `--purpose TEXT` states the claim the run is to support.

`--locked` refuses to run when `pyproject.toml` and `uv.lock` disagree. After a change to the dependencies, run `uv lock` and commit the result.

## Running the tests on the cluster
<!-- passage: tests-on-the-cluster
system: test-result-legibility
needs: [estate]
relies: [file:scripts/submit_tests, machine-file:slurm, machine-file:outputs_root]
-->

```bash
scripts/submit_tests [--purpose TEXT] [COMMIT]
```

This submits the whole suite of one commit as a Slurm job, the last commit of the checkout unless one is named. Set `HYDRO_FETCH_PROJECTS` to your copy of the private projects repository and `HYDRO_FETCH_MACHINE` to the name of a machine file in it that has a `slurm` entry. Work has to be committed first: with a changed or untracked file nothing is submitted.

The job reserves 8 cores and 16 GB and runs the tests in 8 processes with `pytest-xdist`. A commit whose lock file has no `pytest-xdist` is tested in one process. A test whose process crashes, or that runs longer than 15 minutes, counts as failed.

The job installs the libraries on the local disk of its node, because an environment on a shared disk makes the tests slow. If the installation fails, no test runs and `output.txt` says so.

The command prints the job and its run folder, below the `outputs_root` of the machine file. After the job the folder holds the output, `output.txt`, and, if tests ran, the record, `record.xml`. The command ends with 0 as soon as the job is queued, so read the verdict in the record. A job that is cancelled or killed leaves its folder; remove it by hand.

## The hook
<!-- passage: the-hook
system: packaging-and-release
relies: [file:.githooks/pre-push, script:scripts/scan_private.py]
-->

A hook scans what you are about to push for references into private records, and refuses the push if it finds one. What has been pushed to a public repository stays public, so switch the hook on once in your copy:

```bash
git config core.hooksPath .githooks
```

## Landing a change
<!-- passage: landing-a-change
system: packaging-and-release
relies: [file:.github/workflows/checks.yml, file:.github/settings.yaml]
-->

A change reaches `develop` or `main` through a pull request whose check `checks-passed` has passed on the newest state of the target branch. Push your branch, then run these four commands (use `--base main` for a release):

```bash
git push -u origin HEAD

gh pr create --base develop --fill
git fetch origin && git merge origin/develop && git push   # brings the branch up to date with its target
gh pr checks --watch                 # waits for the checks; run it again if none are listed yet
gh pr merge --merge
```
