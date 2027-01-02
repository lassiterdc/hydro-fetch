"""Settings of Sphinx. `scripts/docs/build.py` builds a copy of the pages with them."""

import os
import tomllib
from pathlib import Path

_project = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8"))[
    "project"
]

project = "Hydro Fetch"
author = ", ".join(person["name"] for person in _project["authors"])
extensions = ["myst_parser"]
root_doc = "index"

# What the build is of. Without them the site is the development copy.
_version = os.environ.get("HYDRO_FETCH_DOCS_VERSION", "dev")
_commit = os.environ.get("HYDRO_FETCH_DOCS_COMMIT", "unknown")

# A link without a target is a warning, and the build makes every warning an error.
nitpicky = True
myst_heading_anchors = 6
myst_html_meta = {"description": _project["description"]}

html_theme = "pydata_sphinx_theme"
html_title = project
html_show_sourcelink = False
templates_path = ["_templates"]
html_context = {"version_shown": _version, "commit_shown": _commit[:12], "development_copy": _version == "dev"}
html_theme_options = {
    "github_url": "https://github.com/lassiterdc/hydro-fetch",
    # The menu of versions reads one list at the root of the host, so an old release shows new ones.
    "switcher": {"json_url": "/versions.json", "version_match": _version},
    "check_switcher": False,
    "navbar_end": ["version-switcher", "theme-switcher", "navbar-icon-links"],
    "footer_start": ["copyright", "sphinx-version", "version-facts"],
}
if _version == "dev":
    html_theme_options["announcement"] = (
        'This is the development copy. It can describe what no release has yet. <a href="/">Go to the start</a>.'
    )
