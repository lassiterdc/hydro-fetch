"""The scan for clock reads must also see a clock read through another name."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.query.test_span import _clock_reads


@pytest.mark.parametrize(
    "source",
    [
        "import time as _time\n\nstamp = _time.time()\n",
        "from time import time as clock\n\nstamp = clock()\n",
        "from time import strftime\n\nstamp = strftime('%Y%m%d')\n",
        "import time\n\nstamp = time.strftime('%Y%m%d')\n",
        "from datetime import date\nfrom pydantic import Field\n\nday = Field(default_factory=date.today)\n",
    ],
    ids=["module-alias", "function-alias", "bare-strftime", "time-strftime", "default-factory"],
)
def test_the_clock_scan_fails_on_a_clock_read_through_another_form(tmp_path: Path, source: str):
    (tmp_path / "clocky.py").write_text(source, encoding="utf-8")
    assert "clocky.py" in _clock_reads(tmp_path)
