# Installation
<!-- passage: installation
system: documentation-and-examples
relies: nothing
because: a title with no text
-->

## Install a release
<!-- passage: install-a-release
system: packaging-and-release
relies: [file:pyproject.toml, file:.github/workflows/publish.yml]
-->

You need Python 3.11 or newer.

```bash
pip install hydro-fetch
```

A release on PyPI can be older than these pages. `hydro_fetch.__version__` says which one you have.
These pages describe version 0.2.0 and later. The release `0.1.0` has none of what they describe: it
holds one sample function. Next, read [what the package cannot do yet](limits.md), then
[open a product](python/open-a-product.md).

## Set up a checkout for development
<!-- passage: set-up-a-checkout
system: packaging-and-release
relies: [file:pyproject.toml]
-->

With [uv](https://docs.astral.sh/uv/), which installs the locked libraries:

```bash
git clone https://github.com/lassiterdc/hydro-fetch.git
cd hydro-fetch
uv sync --locked --extra test
```

## Build the documentation
<!-- passage: build-the-documentation
system: documentation-and-examples
relies: [script:scripts/docs/build.py, file:pyproject.toml]
-->

The libraries of the site are not part of the package. In a checkout, build the site and check it:

```bash
uv run --locked --group docs --python 3.13 python scripts/docs/build.py
```

The finished site is in `build/docs/site/`.
