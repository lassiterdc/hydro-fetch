"""Settings of Sphinx. `scripts/docs/build.py` builds a copy of the pages with them."""

import tomllib
from pathlib import Path

_project = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8"))[
    "project"
]

project = "Hydro Fetch"
author = ", ".join(person["name"] for person in _project["authors"])
extensions = ["myst_parser"]
root_doc = "index"

# A link without a target is a warning, and the build makes every warning an error.
nitpicky = True
myst_heading_anchors = 6
myst_html_meta = {"description": _project["description"]}

html_theme = "pydata_sphinx_theme"
html_title = project
html_show_sourcelink = False
html_theme_options = {
    "github_url": "https://github.com/lassiterdc/hydro-fetch",
}
