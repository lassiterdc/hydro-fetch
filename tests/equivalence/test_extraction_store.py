from __future__ import annotations

import json

from hydro_fetch.equivalence import corpus_record as cr
from hydro_fetch.equivalence import extraction_store as es

from ._support import LEGACY, make_repo, write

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


def test_write_keeps_a_scope_in_row_and_a_supporting_range(tmp_path):
    from hydro_fetch.equivalence.range_cutter import RULE, cut_range, label

    a = f"{LEGACY}/a.py"
    b = f"{LEGACY}/b.py"
    c = f"{LEGACY}/c.py"
    kept = f"{a}:1-1"
    supporting = f"{b}:1-1"
    dropped = f"{c}:1-1"
    root = make_repo(tmp_path, {a: "x = 1\n", b: "y = 2\n", c: "w = 3\n"})
    cr.write_manifest(root)
    write(
        root,
        {
            "tests/equivalence/register/systems.toml": '[[system]]\nname = "fitness"\n',
            f"tests/equivalence/register/{a}.toml": (
                f'legacy_file = "{a}"\n[[item]]\nlines = [1, 1]\n'
                f'digest = "{label(RULE, cut_range(root, a, 1, 1))}"\n'
                'verdict = "scope-in"\nreason = "adds"\nobvious = "it is a value"\nsystem = "fitness"\n'
            ),
            f"tests/equivalence/register/{b}.toml": (
                f'legacy_file = "{b}"\n[[item]]\nlines = [1, 1]\n'
                f'digest = "{label(RULE, cut_range(root, b, 1, 1))}"\n'
                f'verdict = "discard"\nreason = "identical"\nsame_as = "{kept}"\nobvious = "same code"\n'
            ),
        },
    )
    corpus = root / cr.RECORDS / "corpus" / "fitness.py"
    corpus.parent.mkdir(parents=True, exist_ok=True)
    corpus.write_text(
        "from hydro_fetch.equivalence.capability_census import RejectedArms\n"
        "from hydro_fetch.equivalence.decorator import Evidence, equivalence\n"
        "from hydro_fetch.equivalence.lift_runner import Case, lift\n"
        f'KEY = "{kept}"\n'
        f'SUPPORTING = ("{supporting}",)\n'
        "def values():\n    return {'x': 1}\n"
        "def build(values, folder):\n    return {'x': values['x']}\n"
        "def pick(namespace):\n    return {'y': 1}\n"
        f'@lift("{kept}", supporting=SUPPORTING, cases={{"default": Case(values, build)}})\n'
        "def prepare(loaded):\n    return {'x': loaded['x']}, {}\n"
        f'@equivalence(Evidence(path="{a}", start_line=1, end_line=1, segment_digest="'
        f'{label(RULE, cut_range(root, a, 1, 1))}", extraction_method="lifted", operation_class="elementwise", '
        f'rejected_arms=RejectedArms("add", ("{supporting}",)), reference_value=None, known_limits=()), '
        "declaration=prepare, new=lambda inputs: {'y': 1})\n"
        "def test_kept(namespace):\n    return pick(namespace)\n",
        encoding="utf-8",
    )
    es.write(root, [kept, dropped])
    assert es.stored_keys(root) == sorted([kept, supporting, dropped])
    es.write(root, [])
    assert es.stored_keys(root) == sorted([kept, supporting])
