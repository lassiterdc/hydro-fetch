"""Hydro Fetch: Retrieve and process hydrologic datasets including MRMS radar rainfall and AORC precipitation data."""

from importlib.metadata import distributions


def _installed_version() -> str:
    """Return the version of the installed package, or `unknown` without an installation.

    A build leaves `hydro_fetch.egg-info` beside the source, which holds the number of that
    build. Every installation has a `WHEEL` file and that folder has none.
    """
    for distribution in distributions(name="hydro-fetch"):
        if distribution.read_text("WHEEL") is not None:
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
