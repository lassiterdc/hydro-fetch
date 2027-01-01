"""Settings shared by the documentation tests."""

import pytest


@pytest.fixture(autouse=True)
def away_from_github(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let each test write, also on GitHub, where the commands that write refuse to run."""
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
