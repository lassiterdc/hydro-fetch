"""The comparison environments run the source without installing it, so no version is known."""

import pytest

from hydro_fetch.product import record


@pytest.fixture(autouse=True)
def _version_of_the_source_tree(monkeypatch: pytest.MonkeyPatch) -> None:
    """A record refuses an unknown version, and the values compared do not depend on it."""
    if record.__version__ == "unknown":
        monkeypatch.setattr(record, "__version__", "0+comparison")
