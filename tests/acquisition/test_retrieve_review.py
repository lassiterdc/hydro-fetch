"""A kept reply is recorded only when its bytes are still the ones the plan names."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from hydro_fetch.acquisition.claim import claimed
from hydro_fetch.acquisition.records import history
from hydro_fetch.acquisition.source import FoundFile, KeptReply
from hydro_fetch.failures import RetrievalError

from .test_retrieve import DAY, Source, run

RELATIVE = "runs/one/replies/made_up/reply.json"
PLANNED = b'{"level": 1}'


def reply_unit() -> dict:
    digest = hashlib.sha256(PLANNED).hexdigest()
    reply = KeptReply(RELATIVE, len(PLANNED), digest, "2024-06-20T00:00:00Z")
    found = FoundFile("reply.json", "http://example.invalid", (DAY,), "all", None, length=len(PLANNED), reply=reply)
    return {"unit": "made_up-20240610", "dataset": "made_up", "files": [found.to_data()], "most_bytes": len(PLANNED)}


# ``None`` is a reply that a later look-up removed; the other is one it wrote again under the same name.
@pytest.mark.parametrize("now", [None, b'{"level": 22}'], ids=["removed", "replaced"])
def test_a_reply_that_is_not_the_planned_one_fails_the_retrieval_and_records_nothing(tmp_path: Path, now):
    path = tmp_path / "raw" / RELATIVE
    path.parent.mkdir(parents=True)
    if now is not None:
        path.write_bytes(now)

    with claimed(tmp_path / "raw", "one"), pytest.raises(RetrievalError, match="reply.json"):
        run(tmp_path, Source(tmp_path / "source"), reply_unit())

    assert history(tmp_path / "raw", "made_up") == []
