"""The comparison environments run the source without installing it, so no version is known."""

import importlib

import pytest


@pytest.fixture(autouse=True)
def _version_of_the_source_tree(monkeypatch: pytest.MonkeyPatch) -> None:
    """A record refuses an unknown version, and the values compared do not depend on it."""
    try:
        record = importlib.import_module("hydro_fetch.product.record")
    except ImportError:
        return  # the old environment cannot load the new code, so it writes no record
    if record.__version__ == "unknown":
        monkeypatch.setattr(record, "__version__", "0+comparison")
