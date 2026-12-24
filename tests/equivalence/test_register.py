from __future__ import annotations

from pathlib import Path

import pytest

from hydro_fetch.equivalence import register
from hydro_fetch.equivalence.range_cutter import CorpusError

ROOT = Path(__file__).resolve().parents[2]


def test_refuses_bad_files(tmp_path):
    for content in ("[", 'legacy_file = "a"\nextra = 1\n', 'legacy_file = "other"\n'):
        path = tmp_path / "a.toml"
        path.write_text(content)
        with pytest.raises(CorpusError):
            register.read_file(path, "a")


def test_committed_lists_load():
    assert len(register.systems(ROOT)) == 16
    assert register.absorbed(ROOT)
