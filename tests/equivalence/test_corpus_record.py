from __future__ import annotations

import pytest

from hydro_fetch.equivalence import corpus_record as cr
from hydro_fetch.equivalence.range_cutter import CorpusError

from ._support import LEGACY, make_repo, write

SOURCE = """\
# header

# %%
import os
s = '''
# %% not a marker
'''
# %%
# only a comment
# about f
@property
def f():
    # %% inside
    return 1
x = 2
"""


def test_items_cover_every_line_once_by_each_clause():
    assert cr.python_ranges(SOURCE) == [(1, 7), (8, 14), (15, 15)]


def test_items_piece_without_code_joins_the_one_before():
    assert cr.python_ranges("a = 1\n# %%\n# nothing\n# %%\nb = 2\n") == [(1, 3), (4, 5)]


def test_items_text_binary_and_unparseable_files(tmp_path):
    root = make_repo(
        tmp_path, {f"{LEGACY}/a.sh": "echo 1\necho 2\n", f"{LEGACY}/b.py": "def (:\n", f"{LEGACY}/c.png": b"\0\n\0"}
    )
    assert cr.build_manifest(root)["unparseable"] == 1
    found = [(entry.path, entry.first, entry.last) for entry in cr.items(root)]
    assert found == [(f"{LEGACY}/a.sh", 1, 2), (f"{LEGACY}/b.py", 1, 1), (f"{LEGACY}/c.png", 1, 2)]


def test_manifest_refuses_an_empty_list_and_names_the_pattern(tmp_path):
    with pytest.raises(CorpusError, match=LEGACY):
        cr.build_manifest(make_repo(tmp_path, {"a.py": "x = 1\n"}))


def test_manifest_names_changed_added_and_old_rule(tmp_path):
    root = make_repo(tmp_path, {f"{LEGACY}/a.py": "x = 1\n"})
    cr.write_manifest(root)
    assert isinstance(cr.check_manifest(root), cr.Clean)
    write(root, {f"{LEGACY}/a.py": "x = 2\n", f"{LEGACY}/b.py": "y = 1\n"})
    found = cr.check_manifest(root).findings
    assert [line.split(":")[0] for line in found] == [f"{LEGACY}/a.py", f"{LEGACY}/b.py"]
    cr.write_manifest(root)
    manifest = cr.read_manifest(root)
    manifest["rule"]["version"] = 0
    cr.write_json(root / cr.MANIFEST, manifest)
    assert "rule" in cr.check_manifest(root).findings[0]


def test_runner_voids_a_check_whose_dependency_is_not_clean(tmp_path):
    def bad(root):
        raise CorpusError("broken")

    checks = [
        cr.Check("first", None, bad),
        cr.Check("second", "first", lambda r: cr.Clean()),
        cr.Check("third", "second", lambda r: cr.Clean()),
        cr.Check("free", None, lambda r: cr.NotMeasured("x"), may_be_unmeasured=True),
    ]
    results = cr.run_checks(tmp_path, checks)
    assert [type(results[name]) for name in ("first", "second", "third", "free")] == [
        cr.Findings,
        cr.Void,
        cr.Void,
        cr.NotMeasured,
    ]
    assert "first" in results["second"].cause
