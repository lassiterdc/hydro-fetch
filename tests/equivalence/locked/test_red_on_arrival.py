"""Tests of the new-code tables, the waiting mark, the environment VOID and the run report."""

from __future__ import annotations

import contextlib
import json
import os
import platform
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

import pytest

from hydro_fetch.equivalence import corpus_record as cr
from hydro_fetch.equivalence import environment, reference_values
from hydro_fetch.equivalence import extraction_store as es
from hydro_fetch.equivalence import failure_report as fr
from hydro_fetch.equivalence import red_on_arrival as red

from .._support import LEGACY, make_repo

ROOT = Path(__file__).resolve().parents[3]
CONFTEST = Path(__file__).resolve().parents[1] / "corpus" / "conftest.py"
KEY_A = f"{LEGACY}/a.py:1-1"
KEY_B = f"{LEGACY}/b.py:1-1"
KEY_C = f"{LEGACY}/c.py:1-1"
KEY_D = f"{LEGACY}/d.py:1-1"


def _write_systems(root: Path, names: tuple[str, ...] = ("fitness",)) -> None:
    text = "".join(f'[[system]]\nname = "{name}"\nsentence = "For the test."\n\n' for name in names)
    path = root / "tests/equivalence/register/systems.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _write_register(root: Path, rows: Mapping[str, str | None]) -> None:
    manifest = cr.read_manifest(root)
    base = root / "tests/equivalence/register"
    for path, system in rows.items():
        parts = [f'legacy_file = "{path}"\n']
        for first, last in manifest["files"][path]["items"]:
            system_line = f'system = "{system}"\n' if system else ""
            parts.append(
                f'[[item]]\nlines = [{first}, {last}]\ndigest = "x"\nverdict = "scope-in"\n'
                f'reason = "test"\n{system_line}'
            )
        target = base / f"{path}.toml"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("\n".join(parts), encoding="utf-8")


def _base_repo(
    tmp_path: Path,
    files: Mapping[str, str | bytes] | None = None,
    *,
    rows: Mapping[str, str | None] | None = None,
    systems: tuple[str, ...] = ("fitness",),
) -> tuple[Path, dict[str, str]]:
    root = tmp_path / "repo"
    source: Mapping[str, str | bytes] = {f"{LEGACY}/a.py": "y = x + 1\n"} if files is None else files
    contents: dict[str, str | bytes] = {str(path): text for path, text in source.items()}
    make_repo(root, contents)
    cr.write_manifest(root)
    _write_systems(root, systems)
    chosen: Mapping[str, str | None] = dict.fromkeys(contents, "fitness") if rows is None else rows
    _write_register(root, chosen)
    keys: dict[str, str] = {}
    manifest = cr.read_manifest(root)
    all_keys: list[str] = []
    for path in contents:
        for first, last in manifest["files"][path]["items"]:
            key = f"{path}:{first}-{last}"
            keys[path] = key
            all_keys.append(key)
    es.write(root, all_keys)
    return root, keys


def _table(root: Path, source: str, system: str = "fitness") -> None:
    path = root / "tests/equivalence/new_code" / f"{system}.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")


def _write_corpus(root: Path, name: str, source: str) -> None:
    folder = root / "tests/equivalence/corpus"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "conftest.py").write_text(CONFTEST.read_text(encoding="utf-8"), encoding="utf-8")
    (folder / f"{name}.py").write_text(source, encoding="utf-8")


PLUGIN = """\
import os
from contextlib import contextmanager
from pathlib import Path

from hydro_fetch.equivalence import environment
from hydro_fetch.equivalence import reference_values
from hydro_fetch.equivalence import red_on_arrival as red


@contextmanager
def _healthy(name=None):
    yield


@contextmanager
def _broken(name=None):
    from hydro_fetch.equivalence import failure_report
    raise failure_report.VoidError(
        failure_report.void(
            "the calculation settings did not read back: xarray.use_flox: expected True, found False"
        )
    )
    yield


if os.environ.get("HYDRO_EQUIVALENCE_TEST_ENV", "ok") == "mismatch":
    environment.compare = lambda *args, **kwargs: [
        environment.Mismatch("package numpy", "2.5.5", "9.9.9")
    ]
else:
    environment.compare = lambda *args, **kwargs: []

if os.environ.get("HYDRO_EQUIVALENCE_TEST_STORED", "ok") == "void":
    folder = Path(os.environ["HYDRO_EQUIVALENCE_TEST_ROOT"]) / "tests" / "equivalence" / "environment"
    environment.LOCK_PATHS = {"test": folder / "lock.txt", "old": folder / "old-lock.txt"}
    environment.SETTINGS_PATH = folder / "settings.toml"

_settings = _broken if os.environ.get("HYDRO_EQUIVALENCE_TEST_SETTINGS", "ok") == "broken" else _healthy
red.calculation_settings = _settings
reference_values._calculation_settings = _settings
"""


def _run_pytest(root: Path, target: str, *, mode: str = "ok", settings: str = "ok") -> subprocess.CompletedProcess[str]:
    (root / "_eq_plugin.py").write_text(PLUGIN, encoding="utf-8")
    env = dict(os.environ)
    entries = [str(root), str(ROOT / "src")]
    for entry in env.get("PYTHONPATH", "").split(os.pathsep):
        if entry:
            entries.append(str(Path(entry).resolve()))
    env["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(entries))
    env["HYDRO_EQUIVALENCE_TEST_ENV"] = mode
    env["HYDRO_EQUIVALENCE_TEST_SETTINGS"] = settings
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            target,
            "-p",
            "_eq_plugin",
            "-p",
            "no:cacheprovider",
            "-q",
            "-rx",
        ],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


FAKE_CORPUS = """\
from hydro_fetch.equivalence import failure_report as failure_report


class _Evidence:
    def __init__(self, key):
        self.key = key


def _make(key, body):
    evidence = _Evidence(key)

    def test():
        assert evidence.key == key
        return body()

    return test


def _pass():
    return None


def _missing():
    raise failure_report.NotRegisteredError(
        failure_report.Blame("NEW-WRONG", "no table entry registers new code", party="new code")
    )


def _skip():
    import pytest

    pytest.skip("skipped on purpose")


def _correct():
    failure_report.record_correction("_old_code_to_refactor/d.py:1-1", "y", "default")


test_a = _make("_old_code_to_refactor/a.py:1-1", _pass)
test_b = _make("_old_code_to_refactor/b.py:1-1", _missing)
test_c = _make("_old_code_to_refactor/c.py:1-1", _missing)
"""


def test_a_table_loads_entries_and_their_retrofit_flag(tmp_path):
    root, keys = _base_repo(tmp_path, {f"{LEGACY}/a.py": "y = x + 1\n", f"{LEGACY}/b.py": "y = x + 2\n"})
    _table(
        root,
        "from hydro_fetch.equivalence.red_on_arrival import entry\n\n"
        f'@entry("{KEY_A}")\n'
        "def one(inputs):\n"
        '    return {"y": inputs["x"] + 1}\n\n'
        f'@entry("{KEY_B}", retrofit=True)\n'
        "def two(inputs):\n"
        '    return {"y": inputs["x"] + 2}\n',
    )
    table = red.read_table(root, "fitness")
    assert table.system == "fitness"
    assert table.path == root / "tests/equivalence/new_code/fitness.py"
    assert set(table.entries) == {(KEY_A, ()), (KEY_B, ())}
    assert KEY_A in table and table.get(KEY_C) is None
    assert table.entries[(KEY_A, ())].function({"x": 1}) == {"y": 2}
    assert table.entries[(KEY_A, ())].retrofit is False
    assert table.entries[(KEY_B, ())].retrofit is True
    assert keys[f"{LEGACY}/a.py"] == KEY_A


def test_a_missing_table_file_is_an_empty_table(tmp_path):
    root, _ = _base_repo(tmp_path)
    table = red.read_table(root, "fitness")
    assert dict(table.entries) == {}


def test_registered_reads_the_table_and_refuses_an_unknown_system_file(tmp_path):
    root, _ = _base_repo(tmp_path, {f"{LEGACY}/a.py": "y = x + 1\n", f"{LEGACY}/b.py": "y = x + 2\n"})
    _table(
        root,
        "from hydro_fetch.equivalence.red_on_arrival import entry\n\n"
        f'@entry("{KEY_A}")\n'
        "def one(inputs):\n"
        '    return {"y": inputs["x"] + 1}\n',
    )
    assert red.registered(root, KEY_A) is True
    assert red.registered(root, KEY_B) is False
    _table(root, "", system="typo")
    with pytest.raises(red.TableError, match="not a registered system"):
        red.check_tables(root, {"fitness"})


def test_check_tables_refuses_a_table_in_a_subfolder(tmp_path):
    root, _ = _base_repo(tmp_path)
    _table(root, "", system="sub/fitness")
    with pytest.raises(red.TableError, match="subfolder"):
        red.check_tables(root, {"fitness"})


def test_a_broken_double_unknown_or_foreign_table_is_an_error(tmp_path):
    root, _ = _base_repo(tmp_path, {f"{LEGACY}/a.py": "y = x + 1\n", f"{LEGACY}/b.py": "y = x + 2\n"})
    _table(root, 'raise RuntimeError("table exploded")\n')
    with pytest.raises(red.TableError, match="does not import"):
        red.read_table(root, "fitness")

    _table(root, "def broken(:\n")
    with pytest.raises(red.TableError, match="does not import"):
        red.read_table(root, "fitness")

    _table(
        root,
        f'from hydro_fetch.equivalence.red_on_arrival import entry\n\n@entry("{KEY_A}")\ndef one(inputs):\n    return {{}}\n\n@entry("{KEY_A}")\ndef two(inputs):\n    return {{}}\n',
    )
    with pytest.raises(red.TableError, match="double entry"):
        red.read_table(root, "fitness")

    _table(
        root,
        f'from hydro_fetch.equivalence.red_on_arrival import entry\n\n@entry("{LEGACY}/missing.py:1-1")\ndef one(inputs):\n    return {{}}\n',
    )
    with pytest.raises(red.TableError, match="not an item of the manifest"):
        red.read_table(root, "fitness")

    foreign, _ = _base_repo(
        tmp_path / "foreign",
        {f"{LEGACY}/a.py": "y = x + 1\n", f"{LEGACY}/b.py": "y = x + 2\n"},
        systems=("fitness", "delivery"),
        rows={f"{LEGACY}/a.py": "fitness", f"{LEGACY}/b.py": "delivery"},
    )
    _table(
        foreign,
        f'from hydro_fetch.equivalence.red_on_arrival import entry\n\n@entry("{KEY_B}")\ndef one(inputs):\n    return {{}}\n',
    )
    with pytest.raises(red.TableError, match="belongs to system 'delivery', not 'fitness'"):
        red.read_table(foreign, "fitness")

    unregistered, _ = _base_repo(
        tmp_path / "unregistered",
        {f"{LEGACY}/a.py": "y = x + 1\n", f"{LEGACY}/b.py": "y = x + 2\n"},
        rows={f"{LEGACY}/a.py": "fitness"},
    )
    _table(
        unregistered,
        f'from hydro_fetch.equivalence.red_on_arrival import entry\n\n@entry("{KEY_B}")\ndef one(inputs):\n    return {{}}\n',
    )
    with pytest.raises(red.TableError, match="has no register row"):
        red.read_table(unregistered, "fitness")

    no_system, _ = _base_repo(
        tmp_path / "no-system",
        {f"{LEGACY}/a.py": "y = x + 1\n", f"{LEGACY}/b.py": "y = x + 2\n"},
        rows={f"{LEGACY}/a.py": "fitness", f"{LEGACY}/b.py": None},
    )
    _table(
        no_system,
        f'from hydro_fetch.equivalence.red_on_arrival import entry\n\n@entry("{KEY_B}")\ndef one(inputs):\n    return {{}}\n',
    )
    with pytest.raises(red.TableError, match="belongs to no system"):
        red.read_table(no_system, "fitness")


def test_entry_refuses_a_missing_item_or_non_boolean_retrofit():
    with pytest.raises(red.TableError, match="name a legacy item"):
        red.entry("")
    with pytest.raises(red.TableError, match="retrofit"):
        red.entry("a:1-1", retrofit=cast(Any, "yes"))
    with pytest.raises(red.TableError, match="lines"):
        red.entry("a:1-1", lines=((5, 2),))


def _parts_repo(tmp_path: Path) -> tuple[Path, str]:
    files = {f"{LEGACY}/a.py": "".join(f"y{i} = {i}\n" for i in range(1, 7))}
    root = make_repo(tmp_path / "parts", files)
    key = f"{LEGACY}/a.py:1-6"
    cr.write_manifest(root)
    manifest = cr.read_manifest(root)
    assert key in {f"{p}:{a}-{b}" for p, info in manifest["files"].items() for a, b in info["items"]}
    _write_systems(root, ("fitness", "normalization", "delivery"))
    row = (
        '[[item]]\nlines = [1, 6]\ndigest = "x"\nverdict = "scope-in"\nreason = "test"\n'
        'system = "normalization"\n'
        'parts = [{lines = [2, 3], system = "delivery", holds = "d"}]\n'
    )
    target = root / "tests/equivalence/register" / f"{LEGACY}/a.py.toml"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f'legacy_file = "{LEGACY}/a.py"\n{row}', encoding="utf-8")
    es.write(root, [key])
    return root, key


def test_a_table_entry_matches_a_comparison_of_the_same_lines(tmp_path):
    root, key = _parts_repo(tmp_path)
    _table(
        root,
        "from hydro_fetch.equivalence.red_on_arrival import entry\n\n"
        f'@entry("{key}", lines=((2, 3),))\n'
        "def delivery(inputs):\n"
        '    return {"d": 1}\n',
        system="delivery",
    )
    _table(
        root,
        "from hydro_fetch.equivalence.red_on_arrival import entry\n\n"
        f'@entry("{key}", lines=((2, 3),))\n'
        "def wrong(inputs):\n"
        '    return {"n": 2}\n',
        system="normalization",
    )
    with pytest.raises(red.TableError, match="belongs to system 'delivery', not 'normalization'"):
        red.read_table(root, "normalization")

    _table(
        root,
        "from hydro_fetch.equivalence.red_on_arrival import entry\n\n"
        f'@entry("{key}")\n'
        "def normalization(inputs):\n"
        '    return {"n": 2}\n',
        system="normalization",
    )
    delivery_table = red.read_table(root, "delivery")
    assert delivery_table.get(key, ((2, 3),)) is not None
    assert delivery_table.get(key) is None
    normalization_table = red.read_table(root, "normalization")
    assert normalization_table.get(key) is not None
    assert normalization_table.get(key, ((2, 3),)) is None
    assert red.registered(root, key, lines=((2, 3),)) is True
    assert red.registered(root, key, lines=((4, 4),)) is False
    assert red.new_side(key, root=root, lines=((2, 3),))({"x": 0}) == {"d": 1}
    with pytest.raises(fr.NotRegisteredError):
        red.new_side(key, root=root, lines=((4, 4),))({"x": 0})


def test_an_entry_for_lines_of_another_system_is_refused(tmp_path):
    root, key = _parts_repo(tmp_path)
    _table(
        root,
        "from hydro_fetch.equivalence.red_on_arrival import entry\n\n"
        f'@entry("{key}", lines=((4, 5),))\n'
        "def wrong(inputs):\n"
        "    return {}\n",
        system="delivery",
    )
    with pytest.raises(red.TableError, match="belongs to system 'normalization', not 'delivery'"):
        red.read_table(root, "delivery")
    _table(
        root,
        "from hydro_fetch.equivalence.red_on_arrival import entry\n\n"
        f'@entry("{key}", lines=((2, 4),))\n'
        "def spanning_lines(inputs):\n"
        "    return {}\n",
        system="delivery",
    )
    with pytest.raises(red.TableError, match="do not belong to one system"):
        red.read_table(root, "delivery")


def test_find_and_new_side_read_the_table(tmp_path):
    root, _ = _base_repo(tmp_path, {f"{LEGACY}/a.py": "y = x + 1\n", f"{LEGACY}/b.py": "y = x + 2\n"})
    _table(
        root,
        "from hydro_fetch.equivalence.red_on_arrival import entry\n\n"
        f'@entry("{KEY_A}")\n'
        "def one(inputs):\n"
        '    return {"y": inputs["x"] + 1}\n',
    )
    found = red.find(root, KEY_A)
    assert found is not None and found.item == KEY_A
    assert red.find(root, KEY_B) is None
    assert red.new_side(KEY_A, root=root)({"x": 2}) == {"y": 3}
    with pytest.raises(fr.NotRegisteredError):
        red.new_side(KEY_B, root=root)({"x": 2})
    with pytest.raises(red.TableError, match="no register row names its system"):
        red.find(root, f"{LEGACY}/missing.py:1-1")


def test_item_of_reads_the_evidence_key_from_a_wrapped_test():
    class Evidence:
        def __init__(self, key):
            self.key = key

    def make():
        evidence = Evidence(KEY_A)

        def test():
            return evidence.key

        return test

    assert red.item_of(make()) == KEY_A
    assert red.item_of(None) is None
    assert red.item_of(lambda: None) is None


def test_the_waiting_mark_is_strict_xfail_for_not_registered_only():
    mark = red.waiting_mark(KEY_A)
    assert mark.name == "xfail"
    assert mark.kwargs["strict"] is True
    assert mark.kwargs["raises"] is fr.NotRegisteredError
    assert KEY_A in mark.kwargs["reason"]
    assert KEY_A in red.waiting_reason(KEY_A)


def test_environment_void_names_every_difference():
    cause = red.environment_void(
        [
            environment.Mismatch("package numpy", "2.5.5", "9.9.9"),
            environment.Mismatch("python version", "3.13.5", "3.11.15"),
        ]
    )
    assert "package numpy: expected 2.5.5, found 9.9.9" in cause
    assert "python version: expected 3.13.5, found 3.11.15" in cause


def test_calculation_settings_gives_void_when_they_do_not_read_back(monkeypatch):
    entered = []

    @contextlib.contextmanager
    def healthy(name):
        entered.append(name)
        yield

    monkeypatch.setattr(reference_values, "_calculation_settings", healthy)
    with red.calculation_settings("test"):
        entered.append("body")
    assert entered == ["test", "body"]

    def failing(_name):
        raise reference_values.ReferenceValueError("xarray.use_flox: expected True, found False")

    monkeypatch.setattr(reference_values, "_calculation_settings", failing)
    with (
        pytest.raises(fr.VoidError, match="calculation settings did not read back"),
        red.calculation_settings("test"),
    ):
        pass


def test_the_run_report_counts_each_field_and_round_trips(tmp_path):
    report = red.RunReport.empty(["fitness", "product"])
    for outcome in ("passed", "waiting", "retrofit", "skipped", "VOID", "failed"):
        report.record("fitness", outcome)
    report.record_correction("fitness")
    report.record_correction("fitness")
    report.record_environment_void([environment.Mismatch("package numpy", "2.5.5", "9.9.9")])
    path = red.report_path(tmp_path)
    assert path == tmp_path / ".equivalence" / "report.json"
    report.write(path)

    back = red.RunReport.read(path)
    assert back.to_dict() == report.to_dict()
    assert back.systems["fitness"] == {
        "passed": 1,
        "waiting": 1,
        "retrofit": 1,
        "skipped": 1,
        "VOID": 1,
        "failed": 1,
        "accepted_corrections": 2,
    }
    assert back.systems["product"] == dict.fromkeys(red.COUNT_FIELDS, 0)
    assert back.environment == {"mismatches": ["package numpy: expected 2.5.5, found 9.9.9"], "VOID": 1}
    with pytest.raises(ValueError, match="unknown outcome"):
        report.record("fitness", "unknown")
    with pytest.raises(ValueError, match="cannot be read"):
        red.RunReport.read(tmp_path / "absent.json")


def test_one_entry_leaves_the_other_items_waiting(tmp_path):
    root, _ = _base_repo(
        tmp_path,
        {f"{LEGACY}/a.py": "y = x + 1\n", f"{LEGACY}/b.py": "y = x + 1\n", f"{LEGACY}/c.py": "y = x + 1\n"},
    )
    _table(
        root,
        "from hydro_fetch.equivalence.red_on_arrival import entry\n\n"
        f'@entry("{KEY_A}")\n'
        "def one(inputs):\n"
        '    return {"y": inputs["x"] + 1}\n',
    )
    _write_corpus(root, "sample", FAKE_CORPUS)
    done = _run_pytest(root, "tests/equivalence/corpus/sample.py")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "1 passed" in done.stdout
    assert "2 xfailed" in done.stdout
    assert KEY_B in done.stdout and KEY_C in done.stdout

    report = red.RunReport.read(red.report_path(root))
    assert report.environment == {"mismatches": [], "VOID": 0}
    assert report.systems["fitness"] == {
        "passed": 1,
        "waiting": 2,
        "retrofit": 0,
        "skipped": 0,
        "VOID": 0,
        "failed": 0,
        "accepted_corrections": 0,
    }


@pytest.mark.parametrize(
    ("source", "match"),
    [
        ('raise RuntimeError("table exploded")\n', "does not import"),
        (
            f"from hydro_fetch.equivalence.red_on_arrival import entry\n\n"
            f'@entry("{KEY_A}")\ndef one(inputs):\n    return {{}}\n\n'
            f'@entry("{KEY_A}")\ndef two(inputs):\n    return {{}}\n',
            "double entry",
        ),
    ],
)
def test_a_broken_table_fails_and_never_waits(tmp_path, source, match):
    root, _ = _base_repo(tmp_path)
    _table(root, source)
    _write_corpus(root, "sample", FAKE_CORPUS.replace(KEY_B, KEY_A).replace(KEY_C, KEY_A))
    done = _run_pytest(root, "tests/equivalence/corpus/sample.py")
    assert done.returncode != 0
    assert "xfailed" not in done.stdout
    assert "failed" in done.stdout
    assert match in done.stdout or match in done.stderr

    report = red.RunReport.read(red.report_path(root))
    assert report.systems["fitness"]["waiting"] == 0
    assert report.systems["fitness"]["failed"] == 1


def test_the_report_counts_retrofit_skipped_and_accepted_corrections(tmp_path):
    files = {f"{LEGACY}/{name}.py": "y = x + 1\n" for name in ("a", "b", "c", "d")}
    root, _ = _base_repo(tmp_path, files)
    _table(
        root,
        "from hydro_fetch.equivalence.red_on_arrival import entry\n\n"
        f'@entry("{KEY_A}")\ndef one(inputs):\n    return {{}}\n\n'
        f'@entry("{KEY_B}", retrofit=True)\ndef two(inputs):\n    return {{}}\n\n'
        f'@entry("{KEY_C}")\ndef three(inputs):\n    return {{}}\n\n'
        f'@entry("{KEY_D}")\ndef four(inputs):\n    return {{}}\n',
    )
    source = FAKE_CORPUS.replace(
        'test_b = _make("_old_code_to_refactor/b.py:1-1", _missing)\n'
        'test_c = _make("_old_code_to_refactor/c.py:1-1", _missing)\n',
        'test_b = _make("_old_code_to_refactor/b.py:1-1", _pass)\n'
        'test_c = _make("_old_code_to_refactor/c.py:1-1", _skip)\n'
        'test_d = _make("_old_code_to_refactor/d.py:1-1", _correct)\n',
    )
    _write_corpus(root, "sample", source)
    done = _run_pytest(root, "tests/equivalence/corpus/sample.py")
    assert done.returncode == 0, done.stdout + done.stderr
    report = red.RunReport.read(red.report_path(root))
    assert report.systems["fitness"] == {
        "passed": 2,
        "waiting": 0,
        "retrofit": 1,
        "skipped": 1,
        "VOID": 0,
        "failed": 0,
        "accepted_corrections": 1,
    }


FAKE_ONE = """\
class _Evidence:
    def __init__(self, key):
        self.key = key


def _make(key, body):
    evidence = _Evidence(key)

    def test():
        assert evidence.key == key
        return body()

    return test


def _boom():
    raise AssertionError("body ran")


test_a = _make("_old_code_to_refactor/a.py:1-1", _boom)
"""


def test_a_wrong_environment_gives_one_void_item(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _write_systems(root)
    _write_corpus(
        root,
        "sample",
        "def test_one():\n    raise AssertionError('should not run')\n\n"
        "def test_two():\n    raise AssertionError('should not run')\n",
    )
    done = _run_pytest(root, "tests/equivalence/corpus/sample.py", mode="mismatch")
    assert done.returncode != 0
    assert "1 failed" in done.stdout
    assert "VOID" in done.stdout
    assert "package numpy: expected 2.5.5, found 9.9.9" in done.stdout
    assert "should not run" not in done.stdout

    report = red.RunReport.read(red.report_path(root))
    assert report.environment == {"mismatches": ["package numpy: expected 2.5.5, found 9.9.9"], "VOID": 1}
    assert report.systems["fitness"] == dict.fromkeys(red.COUNT_FIELDS, 0)


def test_stored_values_from_another_lock_give_one_void_item(tmp_path, monkeypatch):
    root, keys = _base_repo(tmp_path)
    folder = root / "tests/equivalence/environment"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "lock.txt").write_text("# python: 3.13.5\n# machine: x86_64\nnumpy==2.0.0\n", encoding="utf-8")
    (folder / "old-lock.txt").write_text("# python: 3.11.15\n# machine: x86_64\nnumpy==1.0.0\n", encoding="utf-8")
    (folder / "settings.toml").write_text(
        (ROOT / "tests/equivalence/environment/settings.toml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    record = reference_values.record_path(root, keys[f"{LEGACY}/a.py"], "default", "today")
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(
        json.dumps(
            {
                "archive": None,
                "digests": dict.fromkeys(reference_values.DIGEST_FIELDS, "0" * 64),
                "error": "RuntimeError: boom",
                "identity": {
                    "lock_digest": "0" * 64,
                    "python_version": platform.python_version(),
                    "machine": platform.machine(),
                    "settings_digest": "0" * 64,
                },
                "source": keys[f"{LEGACY}/a.py"],
            }
        ),
        encoding="utf-8",
    )
    _write_corpus(
        root,
        "sample",
        "def test_one():\n    raise AssertionError('should not run')\n",
    )
    monkeypatch.setenv("HYDRO_EQUIVALENCE_TEST_STORED", "void")
    monkeypatch.setenv("HYDRO_EQUIVALENCE_TEST_ROOT", str(root))
    done = _run_pytest(root, "tests/equivalence/corpus/sample.py")
    assert done.returncode != 0
    assert "1 failed" in done.stdout
    assert "VOID" in done.stdout
    assert "lock digest on the today side (1 records)" in done.stdout
    assert "should not run" not in done.stdout

    report = red.RunReport.read(red.report_path(root))
    assert report.environment["VOID"] == 1
    assert report.systems["fitness"] == dict.fromkeys(red.COUNT_FIELDS, 0)


def test_a_setting_that_does_not_read_back_gives_void(tmp_path):
    root, _ = _base_repo(tmp_path)
    _table(
        root,
        "from hydro_fetch.equivalence.red_on_arrival import entry\n\n"
        f'@entry("{KEY_A}")\ndef one(inputs):\n    return {{}}\n',
    )
    _write_corpus(root, "sample", FAKE_ONE)
    done = _run_pytest(root, "tests/equivalence/corpus/sample.py", settings="broken")
    assert done.returncode != 0
    assert "1 error" in done.stdout
    assert "VOID" in done.stdout
    assert "calculation settings did not read back" in done.stdout
    assert "body ran" not in done.stdout

    report = red.RunReport.read(red.report_path(root))
    assert report.systems["fitness"]["VOID"] == 1
    assert report.systems["fitness"]["passed"] == 0


def _real_corpus(root: Path) -> None:
    (root / "tests/equivalence/rulings.toml").write_text("", encoding="utf-8")
    _write_corpus(root, "fitness", REAL_CORPUS)


REAL_CORPUS = """\
from pathlib import Path

from hydro_fetch.equivalence import lift_runner as lr
from hydro_fetch.equivalence import red_on_arrival as red
from hydro_fetch.equivalence.capability_census import RejectedArms
from hydro_fetch.equivalence.decorator import Evidence, equivalence
from hydro_fetch.equivalence.range_cutter import RULE, cut_range, label

ROOT = Path(__file__).resolve().parents[3]
A = "_old_code_to_refactor/a.py:1-1"
B = "_old_code_to_refactor/b.py:1-1"
C = "_old_code_to_refactor/c.py:1-1"
D = "_old_code_to_refactor/d.py:1-1"


def _evidence(key):
    path = key.rpartition(":")[0]
    return Evidence(
        path=path,
        start_line=1,
        end_line=1,
        segment_digest=label(RULE, cut_range(ROOT, path, 1, 1)),
        extraction_method="lifted",
        operation_class="elementwise",
        rejected_arms=RejectedArms("add"),
        reference_value=None,
        known_limits=(),
    )


def _values():
    return {"n": 1}


def _build(values, folder):
    return {"x": values["n"]}


def prepare(built):
    return {"x": built["x"]}, {}


def broken_prepare(built):
    raise RuntimeError("the old side broke")


def _declare(key):
    return lr.lift(key, cases={"default": lr.Case(_values, _build)})(prepare)


def _declare_broken(key):
    return lr.lift(key, cases={"default": lr.Case(_values, _build)})(broken_prepare)


DECL_A = _declare(A)
DECL_B = _declare(B)
DECL_C = _declare(C)
DECL_D = _declare_broken(D)


@equivalence(_evidence(A), declaration=DECL_A, new=red.new_side(A, root=ROOT), root=ROOT)
def test_right(namespace):
    return {"y": namespace["y"]}


@equivalence(_evidence(B), declaration=DECL_B, new=red.new_side(B, root=ROOT), root=ROOT)
def test_wrong(namespace):
    return {"y": namespace["y"]}


@equivalence(_evidence(C), declaration=DECL_C, new=red.new_side(C, root=ROOT), root=ROOT)
def test_missing(namespace):
    return {"y": namespace["y"]}


@equivalence(_evidence(D), declaration=DECL_D, new=red.new_side(D, root=ROOT), root=ROOT)
def test_old_side_fails(namespace):
    return {"y": namespace["y"]}
"""


def test_registered_values_run_and_only_a_missing_entry_waits(tmp_path):
    files = {f"{LEGACY}/{name}.py": "y = x + 1\n" for name in ("a", "b", "c", "d")}
    root, _ = _base_repo(tmp_path, files)
    _table(
        root,
        "from hydro_fetch.equivalence.red_on_arrival import entry\n\n"
        f'@entry("{KEY_A}")\n'
        "def right(inputs):\n"
        '    return {"y": inputs["x"] + 1}\n\n'
        f'@entry("{KEY_B}")\n'
        "def wrong(inputs):\n"
        '    return {"y": inputs["x"] + 5}\n',
    )
    _real_corpus(root)
    done = _run_pytest(root, "tests/equivalence/corpus/fitness.py")
    assert done.returncode != 0
    assert "1 passed" in done.stdout
    assert "1 xfailed" in done.stdout
    assert "2 failed" in done.stdout
    assert KEY_C in done.stdout
    assert "NEW-WRONG" in done.stdout
    assert "VOID" in done.stdout

    report = red.RunReport.read(red.report_path(root))
    assert report.systems["fitness"] == {
        "passed": 1,
        "waiting": 1,
        "retrofit": 0,
        "skipped": 0,
        "VOID": 1,
        "failed": 1,
        "accepted_corrections": 0,
    }
