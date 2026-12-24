from __future__ import annotations

import json

from hydro_fetch.equivalence import corpus_record as cr
from hydro_fetch.equivalence import extraction_store as es

from ._support import LEGACY, make_repo

NAMES = [f"{LEGACY}/hpc/p.py:1-1", f"{LEGACY}/local/p.py:1-1"]


def _store(tmp_path):
    root = make_repo(tmp_path, {f"{LEGACY}/hpc/p.py": "x = 1\n", f"{LEGACY}/local/p.py": "y = 1\n"})
    es.write(root, NAMES)
    assert es.stored_keys(root) == NAMES
    assert isinstance(es.check(root), cr.Clean)
    return root, root / es.STORE / LEGACY / "hpc" / "p.py"


def test_the_check_names_which_one_moved(tmp_path):
    root, folder = _store(tmp_path)
    source, text, record = root / LEGACY / "hpc/p.py", folder / "1-1.txt", folder / "record.json"
    saved = record.read_text()
    for path, content, word in [
        (source, "x = 2\n", "source moved"),
        (text, "x = 2\n", "stored text moved"),
        (record, json.dumps({"1-1": dict.fromkeys(("cut", "text"), "lines-inclusive:1:0")}), "record moved"),
        (record, json.dumps({"1-1": dict.fromkeys(("cut", "text"), "lines-inclusive:0:0")}), "older rule"),
    ]:
        before = path.read_text()
        path.write_text(content)
        assert word in es.check(root).findings[0]
        path.write_text(before)
    record.write_text(saved)
    text.unlink()
    assert "missing" in es.check(root).findings[0]


def test_stray_and_adapted_files(tmp_path):
    root, folder = _store(tmp_path)
    (folder / "stray").write_text("")
    (folder / "1-1.adapted.txt").write_text("x = 3\n")
    found = " | ".join(es.check(root).findings)
    assert "nobody recorded" in found and ".diff file is missing" in found
    (folder / "stray").unlink()
    (folder / "1-1.diff").write_text("d")
    assert isinstance(es.check(root), cr.Clean)
    es.write(root, NAMES[1:])
    assert es.stored_keys(root) == NAMES[1:]
    assert "is gone" in es.check(root).findings[0]
