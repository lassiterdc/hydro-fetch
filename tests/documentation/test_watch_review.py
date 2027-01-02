"""Reviewer checks: how a refused request and a failed page in a real run are judged."""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "docs"))

import build  # noqa: E402
import watch_sources  # noqa: E402

from hydro_fetch.acquisition import transfer  # noqa: E402


class Answers(transfer.WebSource):
    """The web, where every request gets one status and no content, without pausing."""

    def __init__(self, status: int) -> None:
        super().__init__()
        self.status = status

    def _open(self, method, address, headers=None):
        class Response:
            status = self.status
            headers: dict[str, str] = {}

            def drain_conn(self) -> None:
                pass

            def release_conn(self) -> None:
                pass

        return Response(), address

    def head(self, address, **kwargs):
        return super().head(address, sleep=lambda _: None)


@pytest.mark.parametrize(("status", "state"), [(429, "outage"), (503, "outage"), (404, "broken")])
def test_the_status_of_a_source_decides_between_outage_and_broken(status, state):
    found = watch_sources.look("mrms_reanalysis", Answers(status), today=date(2027, 1, 1))
    assert found.state == state, found.detail


@pytest.mark.parametrize(
    ("looks", "status"),
    [(["sound", "sound"], 1), (["sound", "outage"], 0), (["outage", "broken"], 1)],
)
def test_a_failed_page_is_an_outage_only_when_the_look_finds_one_and_nothing_broken(
    tmp_path, monkeypatch, looks, status
):
    def fail(*_, **__):
        raise build.BuildError("a step failed")

    states = dict(zip(("first", "second"), looks, strict=True))
    monkeypatch.setattr(build, "run_steps", fail)
    monkeypatch.setattr(watch_sources, "supported", lambda: list(states))
    monkeypatch.setattr(watch_sources, "look", lambda name: watch_sources.Look(name, states[name], "made up"))
    (tmp_path / "made_up.whl").write_bytes(b"")
    assert watch_sources.run_real(tmp_path, None) == status
