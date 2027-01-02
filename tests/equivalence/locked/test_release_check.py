"""Tests of the release check: inventory, evidence, planning fields and tagged checks."""

from __future__ import annotations

import os
import platform
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from hydro_fetch.equivalence import corpus_record as cr
from hydro_fetch.equivalence import environment as env
from hydro_fetch.equivalence import extraction_store as es
from hydro_fetch.equivalence import lift_runner as lr
from hydro_fetch.equivalence import red_on_arrival as red
from hydro_fetch.equivalence import reference_values as rv
from hydro_fetch.equivalence import register
from hydro_fetch.equivalence import release_check as rc
from hydro_fetch.equivalence.range_cutter import RULE, cut_range, label

from .._support import LEGACY, make_repo, write

ROOT = Path(__file__).resolve().parents[3]
SOURCE = "y = x + 1\n"
ADAPTED = "y = x + 1\nz = x + 2\n"
FAILED = 'raise RuntimeError("old fails")\n'
A = f"{LEGACY}/fitness_item.py"
B = f"{LEGACY}/normalization_item.py"


def _lock_text(python: str) -> str:
    return f"# python: {python}\n# machine: {platform.machine()}\nnumpy==2.0.0\n"


def _fake_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "environment"
    folder.mkdir(exist_ok=True)
    test_lock = folder / "lock.txt"
    old_lock = folder / "old-lock.txt"
    test_lock.write_text(_lock_text(platform.python_version()), encoding="utf-8")
    old_lock.write_text(_lock_text(platform.python_version()), encoding="utf-8")
    settings = folder / "settings.toml"
    settings.write_text(env.SETTINGS_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(env, "LOCK_PATHS", {"test": test_lock, "old": old_lock})
    monkeypatch.setattr(env, "SETTINGS_PATH", settings)
    monkeypatch.setattr(env, "compare", lambda *args, **kwargs: [])
    monkeypatch.setenv(env.ENVIRONMENT_VARIABLE, "test")


def _systems(complete: dict[str, bool]) -> str:
    blocks = []
    for name, value in complete.items():
        flag = "true" if value else "false"
        blocks.append(f'[[system]]\nname = "{name}"\nsentence = "For the test."\ncomplete = {flag}\n')
    return "\n".join(blocks)


def _row(system: str, key: str) -> str:
    path, _, span = key.rpartition(":")
    first, last = (int(part) for part in span.split("-"))
    return (
        f'legacy_file = "{path}"\n\n'
        "[[item]]\n"
        f"lines = [{first}, {last}]\n"
        'digest = "digest"\n'
        'verdict = "scope-in"\n'
        'reason = "adds"\n'
        f'system = "{system}"\n'
        'gate = {date = "2026-01-01", quote = "agreed"}\n'
    )


def _module_text(
    key: str,
    path: str,
    first: int,
    last: int,
    digest: str,
    *,
    adapted: bool,
    cases: tuple[str, ...],
    case_arg: str | None,
) -> str:
    definitions = ", ".join(f'"{name}": Case(values=values, build=build)' for name in cases)
    chosen = "" if case_arg is None else f"    case={case_arg!r},\n"
    return "\n".join(
        [
            "from hydro_fetch.equivalence.capability_census import RejectedArms",
            "from hydro_fetch.equivalence.decorator import Evidence, equivalence",
            "from hydro_fetch.equivalence.lift_runner import Case, lift",
            "",
            "",
            "def values():",
            '    return {"x": 1.0}',
            "",
            "",
            "def build(values, folder):",
            '    return {"x": values["x"]}',
            "",
            "",
            f'@lift("{key}", adapted={adapted!r}, cases={{{definitions}}})',
            "def prepare(loaded):",
            '    return {"x": loaded["x"]}, {}',
            "",
            "",
            "def picker(namespace):",
            '    outputs = {"y": float(namespace["y"])}',
            '    if "z" in namespace:',
            '        outputs["z"] = float(namespace["z"])',
            "    return outputs",
            "",
            "",
            "test_item = equivalence(",
            f'    Evidence(path="{path}", start_line={first}, end_line={last}, segment_digest="{digest}",',
            '             extraction_method="lifted", operation_class="elementwise",',
            '             rejected_arms=RejectedArms("add"),',
            "             reference_value=None, known_limits=()),",
            "    declaration=prepare,",
            '    new=lambda inputs: {"y": float(inputs["x"]) + 1.0},',
            f"{chosen})(picker)",
            "",
        ]
    )


def _repository(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    complete: dict[str, bool],
    items: list[dict[str, Any]],
) -> tuple[Path, dict[str, str]]:
    _fake_environment(tmp_path, monkeypatch)
    root = make_repo(tmp_path / "repo", {item["path"]: item["source"] for item in items})
    files = {
        "tests/equivalence/register/systems.toml": _systems(complete),
        "tests/equivalence/rulings.toml": "",
    }
    keys: dict[str, str] = {}
    for item in items:
        source = item["source"]
        last = len(source.splitlines())
        key = f"{item['path']}:1-{last}"
        keys[item["path"]] = key
        files[f"tests/equivalence/register/{item['path']}.toml"] = _row(item["system"], key)
    write(root, files)
    if items:
        cr.write_manifest(root)
        es.write(root, list(keys.values()))
        for item in items:
            key = keys[item["path"]]
            if item.get("adapted_text") is not None:
                old_text = es.text_path(root, cr.parse_key(key)).read_text(encoding="utf-8")
                new_text = str(item["adapted_text"])
                es.text_path(root, cr.parse_key(key), ".adapted.txt").write_text(new_text, encoding="utf-8")
                es.text_path(root, cr.parse_key(key), ".diff").write_text(
                    lr.adapted_diff(old_text, new_text), encoding="utf-8"
                )
            _write_module(root, item, key)
        for item in items:
            if item.get("capture", True):
                _capture(root, item, keys[item["path"]])
    return root, keys


def _write_module(root: Path, item: dict[str, Any], key: str) -> None:
    path = item["path"]
    first, last = 1, len(item["source"].splitlines())
    digest = label(RULE, cut_range(root, path, first, last))
    text = _module_text(
        key,
        path,
        first,
        last,
        digest,
        adapted=item.get("adapted_text") is not None,
        cases=tuple(item.get("cases", ("default",))),
        case_arg=item.get("case_arg"),
    )
    target = root / cr.RECORDS / "corpus" / f"{item['system']}.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def _capture(root: Path, item: dict[str, Any], key: str) -> None:
    module = rv.load_module_file(root / cr.RECORDS / "corpus" / f"{item['system']}.py", prefix="_rc_capture")
    declaration = module.prepare
    picker = module.picker
    cases = item.get("cases", ("default",))
    previous = os.environ.get(env.ENVIRONMENT_VARIABLE)
    try:
        for side in rv.SIDES:
            os.environ[env.ENVIRONMENT_VARIABLE] = "old" if side == "old" else "test"
            for case in cases:
                if side == "old":
                    rv.capture_old(root, declaration, picker, case=case)
                else:
                    rv.capture_today(root, declaration, picker, case=case)
    finally:
        if previous is None:
            os.environ.pop(env.ENVIRONMENT_VARIABLE, None)
        else:
            os.environ[env.ENVIRONMENT_VARIABLE] = previous


def _report(systems: list[str], counts: dict[str, dict[str, int]] | None = None) -> red.RunReport:
    report = red.RunReport.empty(systems)
    for system, outcomes in (counts or {}).items():
        for outcome, number in outcomes.items():
            for _ in range(number):
                report.record(system, outcome)
    return report


def _decision(root: Path, report: red.RunReport, **options: Any) -> rc.Decision:
    return rc.decide(root, report, **options)


def test_a_clean_released_system_passes(tmp_path, monkeypatch):
    root, _ = _repository(
        tmp_path,
        monkeypatch,
        {"fitness": True, "normalization": False},
        [{"system": "fitness", "path": A, "source": SOURCE}],
    )
    decision = _decision(root, _report(["fitness", "normalization"], {"fitness": {"passed": 1}}))
    assert decision.passes, decision.stops
    assert any(line.startswith("fitness (released)") for line in decision.reports)


def test_problems_in_an_unreleased_system_are_printed_and_do_not_stop(tmp_path, monkeypatch):
    root, _ = _repository(
        tmp_path,
        monkeypatch,
        {"fitness": True, "normalization": False},
        [
            {"system": "fitness", "path": A, "source": SOURCE},
            {"system": "normalization", "path": B, "source": SOURCE, "capture": False},
        ],
    )
    report = _report(["fitness", "normalization"], {"fitness": {"passed": 1}, "normalization": {"waiting": 1}})
    decision = _decision(root, report)
    assert decision.passes, decision.stops
    assert any(line.startswith("normalization (not released)") and "waiting=1" in line for line in decision.reports)
    assert any("stored value" in line and line.startswith("normalization:") for line in decision.reports)


@pytest.mark.parametrize("outcome", ["waiting", "skipped", "failed", "VOID"])
def test_a_not_green_outcome_stops_a_released_system(tmp_path, monkeypatch, outcome):
    root, _ = _repository(
        tmp_path,
        monkeypatch,
        {"fitness": True},
        [{"system": "fitness", "path": A, "source": SOURCE}],
    )
    decision = _decision(root, _report(["fitness"], {"fitness": {outcome: 1}}))
    assert not decision.passes
    assert any(outcome in stop for stop in decision.stops), decision.stops


def test_a_missing_test_stops_a_released_system(tmp_path, monkeypatch):
    root, _ = _repository(
        tmp_path,
        monkeypatch,
        {"fitness": True},
        [{"system": "fitness", "path": A, "source": SOURCE}],
    )
    decision = _decision(root, _report(["fitness"]))
    assert not decision.passes
    assert any("did not run" in stop for stop in decision.stops), decision.stops


def test_a_missing_case_test_stops_a_released_system(tmp_path, monkeypatch):
    root, _ = _repository(
        tmp_path,
        monkeypatch,
        {"fitness": True},
        [{"system": "fitness", "path": A, "source": SOURCE, "cases": ("a", "b")}],
    )
    decision = _decision(root, _report(["fitness"], {"fitness": {"passed": 1}}))
    assert not decision.passes
    assert any("case b" in stop for stop in decision.stops), decision.stops


def test_a_missing_stored_value_stops_a_released_system(tmp_path, monkeypatch):
    root, _ = _repository(
        tmp_path,
        monkeypatch,
        {"fitness": True},
        [{"system": "fitness", "path": A, "source": SOURCE, "capture": False}],
    )
    decision = _decision(root, _report(["fitness"], {"fitness": {"passed": 1}}))
    assert not decision.passes
    assert any("stored value" in stop and "missing" in stop for stop in decision.stops), decision.stops


def test_a_damaged_stored_value_stops_a_released_system(tmp_path, monkeypatch):
    root, keys = _repository(
        tmp_path,
        monkeypatch,
        {"fitness": True},
        [{"system": "fitness", "path": A, "source": SOURCE}],
    )
    archive = rv.archive_path(root, keys[A], "default", "today")
    archive.write_bytes(b"damaged")
    decision = _decision(root, _report(["fitness"], {"fitness": {"passed": 1}}))
    assert not decision.passes
    assert any("stored value" in stop and "damaged" in stop for stop in decision.stops), decision.stops


def test_an_outdated_stored_value_stops_a_released_system(tmp_path, monkeypatch):
    root, _ = _repository(
        tmp_path,
        monkeypatch,
        {"fitness": True},
        [{"system": "fitness", "path": A, "source": SOURCE}],
    )
    module = root / cr.RECORDS / "corpus" / "fitness.py"
    module.write_text(
        module.read_text(encoding="utf-8").replace(
            'outputs = {"y": float(namespace["y"])}', 'outputs = {"y": float(namespace["y"]) + 0.0}'
        ),
        encoding="utf-8",
    )
    decision = _decision(root, _report(["fitness"], {"fitness": {"passed": 1}}))
    assert not decision.passes
    assert any("outdated" in stop for stop in decision.stops), decision.stops


def test_a_difference_without_a_ruling_stops_and_a_renewal_ruling_allows_it(tmp_path, monkeypatch):
    root, keys = _repository(
        tmp_path,
        monkeypatch,
        {"fitness": True},
        [{"system": "fitness", "path": A, "source": SOURCE, "adapted_text": ADAPTED}],
    )
    report = _report(["fitness"], {"fitness": {"passed": 1}})
    decision = _decision(root, report)
    assert not decision.passes
    assert any("differ without a ruling" in stop for stop in decision.stops), decision.stops
    (root / cr.RECORDS / "rulings.toml").write_text(
        "[[ruling]]\n"
        'kind = "renewal"\n'
        f'item = "{keys[A]}"\n'
        'output = "z"\n'
        'cases = ["default"]\n'
        'decision = "corrected"\n'
        "date = 2026-12-28\n"
        'words = "the corrected text adds z"\n',
        encoding="utf-8",
    )
    decision = _decision(root, report)
    assert decision.passes, decision.stops


def test_an_unverified_old_text_without_a_ruling_stops_and_a_ruling_allows_it(tmp_path, monkeypatch):
    root, keys = _repository(
        tmp_path,
        monkeypatch,
        {"fitness": True},
        [{"system": "fitness", "path": A, "source": FAILED, "adapted_text": ADAPTED}],
    )
    report = _report(["fitness"], {"fitness": {"passed": 1}})
    decision = _decision(root, report)
    assert not decision.passes
    assert any("never ran" in stop for stop in decision.stops), decision.stops
    (root / cr.RECORDS / "rulings.toml").write_text(
        "[[ruling]]\n"
        'kind = "unverified"\n'
        f'item = "{keys[A]}"\n'
        'output = "y"\n'
        'cases = ["default"]\n'
        'decision = "accepted"\n'
        "date = 2026-12-28\n"
        'words = "the old text needs the adapted copy"\n',
        encoding="utf-8",
    )
    decision = _decision(root, report)
    assert decision.passes, decision.stops


def test_a_wrong_environment_always_stops(tmp_path, monkeypatch):
    root, _ = _repository(tmp_path, monkeypatch, {"fitness": False}, [])
    report = red.RunReport.empty(["fitness"])
    report.record_environment_void(["python version: expected 3.13.5, found 3.14.0"])
    decision = _decision(root, report)
    assert not decision.passes
    assert any("wrong environment" in stop for stop in decision.stops), decision.stops


def test_planning_complete_requires_a_plan_and_all_complete(tmp_path):
    planning = tmp_path / "system_designs"
    assert not rc.planning_complete(planning, "fitness")
    folder = planning / "fitness" / "records"
    folder.mkdir(parents=True)
    record = folder / "plan-a.yaml"
    record.write_text("completed: true\n", encoding="utf-8")
    assert rc.planning_complete(planning, "fitness")
    second = folder / "plan-b.yaml"
    second.write_text("completed: false\n", encoding="utf-8")
    assert not rc.planning_complete(planning, "fitness")
    second.write_text("completed: maybe\n", encoding="utf-8")
    with pytest.raises(ValueError, match="completed"):
        rc.planning_complete(planning, "fitness")


def test_the_planning_command_compares_and_writes(tmp_path, monkeypatch):
    root, _ = _repository(tmp_path, monkeypatch, {"fitness": False, "normalization": False}, [])
    planning = tmp_path / "system_designs"
    record = planning / "fitness" / "records" / "plan-a.yaml"
    record.parent.mkdir(parents=True)
    record.write_text("completed: true\n", encoding="utf-8")
    (planning / "normalization" / "records").mkdir(parents=True)
    assert rc.main(["--root", str(root), "--planning", str(planning)]) == 1
    assert {s.name: s.complete for s in register.system_records(root)} == {
        "fitness": False,
        "normalization": False,
    }
    assert rc.main(["--root", str(root), "--planning", str(planning), "--write"]) == 0
    assert {s.name: s.complete for s in register.system_records(root)} == {
        "fitness": True,
        "normalization": False,
    }
    assert rc.main(["--root", str(root), "--planning", str(planning)]) == 0


def test_the_planning_command_names_both_kinds_of_list_difference(tmp_path, monkeypatch, capsys):
    root, _ = _repository(tmp_path, monkeypatch, {"fitness": False, "normalization": False}, [])
    planning = tmp_path / "system_designs"
    (planning / "fitness" / "records").mkdir(parents=True)
    (planning / "normalization").mkdir(parents=True)
    (planning / "estate" / "records").mkdir(parents=True)

    assert rc.main(["--root", str(root), "--planning", str(planning)]) == 1
    error = capsys.readouterr().err
    assert f"planning directory {planning} has no records folder for system(s): normalization" in error
    assert "estate" in error and "systems.toml" in error

    (planning / "normalization" / "records").mkdir()
    (planning / "estate" / "records").rmdir()
    (planning / "estate").rmdir()
    assert rc.main(["--root", str(root), "--planning", str(planning)]) == 0


def test_the_outcome_list_names_each_outcome_its_reason_file_and_a_digest(tmp_path):
    script = ROOT / "scripts" / "list_test_outcomes.py"
    report = tmp_path / "report.xml"
    report.write_text(
        '<?xml version="1.0"?>'
        '<testsuites><testsuite name="pytest" tests="6">'
        '<testcase classname="tests.equivalence.test_one" name="test_passed" />'
        '<testcase classname="tests.equivalence.test_one" name="test_failed"><failure message="boom" /></testcase>'
        '<testcase classname="tests.equivalence.test_one" name="test_error"><error message="setup" /></testcase>'
        '<testcase classname="tests.equivalence.test_one" name="test_skipped">'
        '<skipped type="pytest.skip" message="why skipped" /></testcase>'
        '<testcase classname="tests.equivalence.test_one" name="test_xfailed">'
        '<skipped type="pytest.xfail" message="why xfail" /></testcase>'
        '<testcase classname="tests.equivalence.test_one" name="test_xpassed">'
        '<failure message="[XPASS(strict)] why xpass" /></testcase>'
        "</testsuite></testsuites>",
        encoding="utf-8",
    )
    completed = subprocess.run([sys.executable, str(script), str(report)], capture_output=True, text=True, check=False)
    assert completed.returncode == 0, completed.stderr
    lines = completed.stdout.splitlines()
    assert lines[:-1] == [
        "error tests/equivalence/test_one.py::test_error",
        "failed tests/equivalence/test_one.py::test_failed",
        "passed tests/equivalence/test_one.py::test_passed",
        "skipped tests/equivalence/test_one.py::test_skipped - why skipped",
        "xfailed tests/equivalence/test_one.py::test_xfailed",
        "xpassed tests/equivalence/test_one.py::test_xpassed",
    ]
    assert lines[-1].startswith("6 tests digest ")
    digest = lines[-1].rsplit(" ", 1)[1]
    assert len(digest) == 64 and set(digest) <= set("0123456789abcdef")

    missing = subprocess.run(
        [sys.executable, str(script), str(tmp_path / "absent.xml")], capture_output=True, text=True, check=False
    )
    assert missing.returncode == 1
    empty = tmp_path / "empty.xml"
    empty.write_text("<testsuites><testsuite tests='0' /></testsuites>", encoding="utf-8")
    assert (
        subprocess.run(
            [sys.executable, str(script), str(empty)], capture_output=True, text=True, check=False
        ).returncode
        == 1
    )


def test_the_outcome_list_can_print_the_facts_and_one_github_notice(tmp_path):
    script = ROOT / "scripts" / "list_test_outcomes.py"
    report = tmp_path / "report.xml"
    report.write_text(
        '<?xml version="1.0"?><testsuites><testsuite tests="1">'
        '<testcase classname="tests.equivalence.test_one" name="test_passed" />'
        "</testsuite></testsuites>",
        encoding="utf-8",
    )
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    completed = subprocess.run(
        [sys.executable, str(script), "--facts", "--github", str(report)],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert completed.returncode == 0, completed.stderr
    notice = completed.stdout.splitlines()[-1]
    assert notice.startswith("::notice::")
    for fact in ("lock_digest=", "python_version=", "machine=", "settings_digest="):
        assert fact in notice
    assert "1 tests" in notice and "digest " in notice


def _page(system: str, text: str, needs: str = "") -> str:
    return (
        f"# Usage\n<!-- passage: usage\nsystem: {system}\nneeds: [{needs}]\nrelies: nothing\nbecause: x\n-->\n{text}\n"
    )


def test_the_tag_check_requires_history_and_no_user_documentation(tmp_path, monkeypatch):
    root, _ = _repository(tmp_path, monkeypatch, {"fitness": True, "normalization": False}, [])
    report = _report(["fitness", "normalization"], {"fitness": {"passed": 1}})
    (root / "HISTORY.md").write_text(
        "# Changelog\n\n## v1.0.0\n\n- normalization is a system under development.\n",
        encoding="utf-8",
    )
    docs = root / "docs"
    docs.mkdir()
    (docs / "usage.md").write_text(_page("fitness", "The acquisition system downloads data."), encoding="utf-8")
    decision = _decision(root, report, tag="v1.0.0")
    assert decision.passes, decision.stops
    (root / "HISTORY.md").write_text("# Changelog\n\n## v1.0.0\n\n- nothing to report.\n", encoding="utf-8")
    decision = _decision(root, report, tag="v1.0.0")
    assert not decision.passes
    assert any("does not name unreleased system normalization" in stop for stop in decision.stops), decision.stops
    (root / "HISTORY.md").write_text(
        "# Changelog\n\n## v1.0.0\n\n- normalization.\n",
        encoding="utf-8",
    )
    # A passage of `docs/` on an unfinished system is left out of the site, so it stops nothing.
    (docs / "usage.md").write_text(_page("normalization", "Text."), encoding="utf-8")
    assert _decision(root, report, tag="v1.0.0").passes


@pytest.mark.parametrize("page", [_page("normalization", "Text."), _page("fitness", "Text.", "normalization")])
def test_the_same_passage_stops_a_release_in_the_readme_and_not_in_docs(tmp_path, monkeypatch, page):
    root, _ = _repository(tmp_path, monkeypatch, {"fitness": True, "normalization": False}, [])
    report = _report(["fitness", "normalization"], {"fitness": {"passed": 1}})
    (root / "HISTORY.md").write_text("## 1.0.0\n\nnormalization\n", encoding="utf-8")
    (root / "docs").mkdir()
    (root / "docs" / "usage.md").write_text(page, encoding="utf-8")
    assert _decision(root, report, tag="v1.0.0").passes
    (root / "README.md").write_text(page, encoding="utf-8")
    stops = _decision(root, report, tag="v1.0.0").stops
    assert any("README.md" in stop and "unreleased system normalization" in stop for stop in stops), stops


@pytest.mark.parametrize(
    ("page", "told"),
    [
        ("# Usage\n\nNo mark.\n", "docs/usage.md:1: the passage has no mark"),
        (_page("normalisation", "Text."), "there is no system `normalisation`"),
    ],
)
def test_a_wrong_mark_stops_a_release_and_is_only_reported_for_a_trial(tmp_path, monkeypatch, page, told):
    root, _ = _repository(tmp_path, monkeypatch, {"fitness": True, "normalization": False}, [])
    report = _report(["fitness", "normalization"], {"fitness": {"passed": 1}})
    (root / "HISTORY.md").write_text("## 1.0.0\n\nnormalization\n\n## 1.0.0rc1\n\nnormalization\n", encoding="utf-8")
    (root / "docs").mkdir()
    (root / "docs" / "usage.md").write_text(page, encoding="utf-8")
    release = _decision(root, report, tag="v1.0.0")
    assert any(told in stop for stop in release.stops), release.stops
    trial = _decision(root, report, tag="v1.0.0rc1")
    assert trial.passes, trial.stops
    assert any(told in line for line in trial.reports), trial.reports


def test_the_readme_stops_a_release_and_a_trial_by_its_words_and_its_marks(tmp_path, monkeypatch):
    root, _ = _repository(tmp_path, monkeypatch, {"fitness": True, "normalization": False}, [])
    report = _report(["fitness", "normalization"], {"fitness": {"passed": 1}})
    (root / "HISTORY.md").write_text("## 1.0.0\n\nnormalization\n\n## 1.0.0rc1\n\nnormalization\n", encoding="utf-8")
    readme = root / "README.md"
    # The names in a mark are no words of the README.
    readme.write_text(_page("fitness", "Text."), encoding="utf-8")
    assert _decision(root, report, tag="v1.0.0").passes
    for text in (_page("fitness", "See normalization."), _page("normalization", "Text.")):
        readme.write_text(text, encoding="utf-8")
        for tag in ("v1.0.0", "v1.0.0rc1"):
            stops = _decision(root, report, tag=tag).stops
            assert any("unreleased system normalization" in stop for stop in stops), (tag, stops)


def test_the_main_command_reads_the_report_not_an_exit_code(tmp_path, monkeypatch):
    root, _ = _repository(
        tmp_path,
        monkeypatch,
        {"fitness": True},
        [{"system": "fitness", "path": A, "source": SOURCE}],
    )

    def good(root_path: Path) -> None:
        _report(["fitness"], {"fitness": {"passed": 1}}).write(red.report_path(root_path))

    def bad(root_path: Path) -> None:
        _report(["fitness"], {"fitness": {"waiting": 1}}).write(red.report_path(root_path))

    monkeypatch.setattr(rc, "run_corpus", good)
    assert rc.main(["--root", str(root)]) == 0
    monkeypatch.setattr(rc, "run_corpus", bad)
    assert rc.main(["--root", str(root)]) == 1


PARTS_PATH = f"{LEGACY}/shared.py"
PARTS_SOURCE = "y = x + 1\na = y + 1\nb = a + 1\nc = b + 1\nd = c + 1\ne = d + 1\nf = e + 1\ng = f + 1\n"


def _parts_module_text(first: int, last: int, digest: str, comparisons: list[dict[str, Any]]) -> str:
    blocks = [
        "from hydro_fetch.equivalence.capability_census import RejectedArms",
        "from hydro_fetch.equivalence.decorator import Evidence, equivalence",
        "from hydro_fetch.equivalence.lift_runner import Case, lift",
        "",
        "",
        "def values():",
        '    return {"x": 1.0}',
        "",
        "",
        "def build(values, folder):",
        '    return {"x": values["x"]}',
    ]
    for comparison in comparisons:
        name = comparison["name"]
        lines = comparison.get("lines")
        lines_argument = "" if lines is None else f", lines={lines!r}"
        case = comparison["case"]
        blocks.extend(
            [
                "",
                f'@lift("{PARTS_PATH}:{first}-{last}"{lines_argument}, cases={{"{case}": '
                "Case(values=values, build=build)})",
                f"def prepare_{name}(loaded):",
                '    return {"x": loaded["x"]}, {}',
                "",
                "",
                f"def picker_{name}(namespace):",
                '    return {"y": float(namespace["y"])}',
                "",
                "",
                f"test_{name} = equivalence(",
                f'    Evidence(path="{PARTS_PATH}", start_line={first}, end_line={last}, segment_digest="{digest}",',
                '             extraction_method="lifted", operation_class="elementwise",',
                '             rejected_arms=RejectedArms("add"), reference_value=None, known_limits=()),',
                f"    declaration=prepare_{name},",
                '    new=lambda inputs: {"y": float(inputs["x"]) + 1.0},',
                f'    case="{case}",',
                f")(picker_{name})",
            ]
        )
    return "\n".join(blocks) + "\n"


def _parts_capture(root: Path, comparisons: list[dict[str, Any]]) -> None:
    module = rv.load_module_file(root / cr.RECORDS / "corpus" / "parts.py", prefix="_parts_capture")
    previous = os.environ.get(env.ENVIRONMENT_VARIABLE)
    try:
        for comparison in comparisons:
            name = comparison["name"]
            declaration = getattr(module, f"prepare_{name}")
            picker = getattr(module, f"picker_{name}")
            for side in rv.SIDES:
                os.environ[env.ENVIRONMENT_VARIABLE] = "old" if side == "old" else "test"
                if side == "old":
                    rv.capture_old(root, declaration, picker, case=comparison["case"])
                else:
                    rv.capture_today(root, declaration, picker, case=comparison["case"])
    finally:
        if previous is None:
            os.environ.pop(env.ENVIRONMENT_VARIABLE, None)
        else:
            os.environ[env.ENVIRONMENT_VARIABLE] = previous


def _parts_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, correction_complete: bool
) -> tuple[Path, str]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    _fake_environment(tmp_path, monkeypatch)
    root = make_repo(tmp_path / "repo", {PARTS_PATH: PARTS_SOURCE})
    systems = _systems({"normalization": False, "correction": correction_complete, "delivery": False})
    key = f"{PARTS_PATH}:1-8"
    row = (
        f'legacy_file = "{PARTS_PATH}"\n\n[[item]]\nlines = [1, 8]\ndigest = "digest"\n'
        'verdict = "scope-in"\nreason = "adds"\nsystem = "normalization"\n'
        'gate = {date = "2026-01-01", quote = "agreed"}\n'
        "parts = [\n"
        '  {lines = [2, 3], system = "correction", holds = "first"},\n'
        '  {lines = [4, 5], system = "correction", holds = "second"},\n'
        '  {lines = [6, 7], system = "delivery", holds = "export"},\n'
        "]\n"
    )
    write(
        root,
        {
            "tests/equivalence/register/systems.toml": systems,
            "tests/equivalence/rulings.toml": "",
            f"tests/equivalence/register/{PARTS_PATH}.toml": row,
        },
    )
    cr.write_manifest(root)
    es.write(root, [key])
    digest = label(RULE, cut_range(root, PARTS_PATH, 1, 8))
    comparisons = [
        {"name": "kept", "lines": None, "case": "default"},
        {"name": "corr_a", "lines": ((2, 3),), "case": "default_correction_a"},
    ]
    target = root / cr.RECORDS / "corpus" / "parts.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(_parts_module_text(1, 8, digest, comparisons), encoding="utf-8")
    _parts_capture(root, comparisons)
    junit = rc.junit_path(root)
    junit.parent.mkdir(parents=True, exist_ok=True)
    junit.write_text(
        '<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite name="pytest" tests="2">'
        '<testcase classname="tests.equivalence.corpus.parts" name="test_kept" />'
        '<testcase classname="tests.equivalence.corpus.parts" name="test_corr_a" />'
        "</testsuite></testsuites>",
        encoding="utf-8",
    )
    return root, key


def test_a_part_gap_stops_a_released_system_and_is_printed_for_an_unreleased_one(tmp_path, monkeypatch):
    root, key = _parts_repository(tmp_path, monkeypatch, correction_complete=True)
    report = _report(
        ["normalization", "correction", "delivery"],
        {"normalization": {"passed": 1}, "correction": {"passed": 1}},
    )
    decision = _decision(root, report)
    assert not decision.passes
    correction_stops = [stop for stop in decision.stops if stop.startswith("correction:")]
    assert len(correction_stops) == 1, decision.stops
    assert key in correction_stops[0] and "lines 4-5" in correction_stops[0] and "no comparison" in correction_stops[0]
    assert not any("2-3" in stop for stop in decision.stops)

    root2, _ = _parts_repository(tmp_path / "unreleased", monkeypatch, correction_complete=False)
    report2 = _report(
        ["normalization", "correction", "delivery"],
        {"normalization": {"passed": 1}, "correction": {"passed": 1}},
    )
    decision2 = _decision(root2, report2)
    assert decision2.passes, decision2.stops
    assert any(
        line.startswith("correction:") and "lines 4-5" in line and "no comparison" in line for line in decision2.reports
    )


def test_both_publishing_jobs_need_the_equivalence_check():
    workflow = yaml.safe_load((ROOT / ".github/workflows/publish.yml").read_text(encoding="utf-8"))
    jobs = workflow["jobs"]
    for name in ("testpypi", "pypi"):
        assert "equivalence" in jobs[name]["needs"], jobs[name]["needs"]
    assert "equivalence" in jobs
    checks = yaml.safe_load((ROOT / ".github/workflows/checks.yml").read_text(encoding="utf-8"))
    assert "tests" in checks["jobs"]
    assert "corpus" in checks["jobs"]
