"""A notice for an unconfirmed script is refused however the notice is headed."""

from __future__ import annotations

from pathlib import Path

import pytest

from .test_notices import MIT_LICENSE, NOTICES, SCRIPTS, _default_rows, _make, audit_problems

UNCONFIRMED = SCRIPTS[0]


@pytest.mark.parametrize(
    "heading",
    [
        f"### MIT notice for `{UNCONFIRMED}`",
        f"### `{UNCONFIRMED}` (MIT)",
        f"### `from_multidriver_swg/{UNCONFIRMED}`",
        f"**{UNCONFIRMED}**",
    ],
)
def test_a_differently_headed_notice_for_an_unconfirmed_script_is_refused(tmp_path: Path, heading: str):
    rows = _default_rows()
    rows[0]["result"] = "not confirmed"
    root = _make(tmp_path, rows=rows, notices=list(SCRIPTS[1:]))
    path = root / NOTICES
    path.write_text(f"{path.read_text(encoding='utf-8')}\n{heading}\n\n{MIT_LICENSE}", encoding="utf-8")

    assert audit_problems(root) != []
