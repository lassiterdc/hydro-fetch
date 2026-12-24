from __future__ import annotations

import pytest

from hydro_fetch.equivalence.range_cutter import CorpusError, cut_range

from ._support import make_repo


def test_cut_keeps_terminators_and_bytes(tmp_path):
    root = make_repo(tmp_path, {"a.txt": "one\r\ntwo é\nlast".encode()})
    assert cut_range(root, "a.txt", 1, 2) == "one\r\ntwo é\n".encode()
    assert cut_range(root, "a.txt", 3, 3) == b"last"


def test_cut_refusals(tmp_path):
    root = make_repo(tmp_path, {"a.txt": "a\n", "b.txt": "a\x0cb\n"})
    (root / "untracked.txt").write_text("x\n")
    for path, first, last in [("untracked.txt", 1, 1), ("a.txt", 1, 2), ("b.txt", 1, 1)]:
        with pytest.raises(CorpusError):
            cut_range(root, path, first, last)
