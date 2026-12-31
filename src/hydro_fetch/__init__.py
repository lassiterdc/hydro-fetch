"""Hydro Fetch: Retrieve and process hydrologic datasets including MRMS radar rainfall and AORC precipitation data."""

import json
from importlib.metadata import Distribution, distributions
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname


def _holds_this_module(distribution: Distribution) -> bool:
    """Say whether `distribution` is the installation this module was imported from."""
    here = Path(__file__).resolve()
    if Path(distribution.locate_file("hydro_fetch/__init__.py")).resolve() == here:
        return True
    # An editable installation leaves the source in place and records its folder.
    origin = json.loads(distribution.read_text("direct_url.json") or "{}")
    if not origin.get("dir_info", {}).get("editable"):
        return False
    project = Path(url2pathname(urlsplit(origin["url"]).path))
    return (project / "src/hydro_fetch/__init__.py").resolve() == here


def _installed_version() -> str:
    """Return the version of the installation of this code, or `unknown` without one.

    Another copy of the package may be installed beside the code that runs, and a build leaves
    `hydro_fetch.egg-info` beside the source, which holds the number of that build. Neither
    states the version of this code. Every installation has a `WHEEL` file and that folder has
    none.
    """
    for distribution in distributions(name="hydro-fetch"):
        if distribution.read_text("WHEEL") is not None and _holds_this_module(distribution):
            return distribution.version
    return "unknown"


__version__ = _installed_version()


def hello(name: str) -> str:
    """Return a greeting string.

    Args:
        name: The name to greet.

    Returns:
        A greeting string.
    """
    return f"Hello, {name}!"
