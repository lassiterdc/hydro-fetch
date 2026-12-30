"""Tests of the reach report (DR-15): unreached lines, written reasons and shell items."""

from __future__ import annotations

from pathlib import Path

from hydro_fetch.equivalence import corpus_record as cr
from hydro_fetch.equivalence import extraction_store as es
from hydro_fetch.equivalence import reach

from .._support import LEGACY, make_repo, write

A = f"{LEGACY}/a.py"
B = f"{LEGACY}/b.py"
SH = f"{LEGACY}/run.sh"
KEY_A = f"{A}:1-4"
KEY_B = f"{B}:1-2"
KEY_SH = f"{SH}:1-2"

CHOOSE = 'if flag:\n    answer = "yes"\nelse:\n    answer = "no"\n'
TINY = "def two():\n    return 2\n"
SHELL = "#!/bin/bash\necho hi\n"


def _row(key: str, system: str = "fitness") -> str:
    _, _, span = key.rpartition(":")
    first, last = (int(part) for part in span.split("-"))
    return (
        f'[[item]]\nlines = [{first}, {last}]\ndigest = "digest"\nverdict = "scope-in"\n'
        f'reason = "test"\nsystem = "{system}"\ngate = {{date = "2026-01-01", quote = "agreed"}}\n'
    )


def _repo(
    tmp_path: Path,
    files: dict[str, str] | None = None,
    row_systems: dict[str, str] | None = None,
) -> Path:
    contents: dict[str, str | bytes] = {A: CHOOSE, SH: SHELL} if files is None else dict(files)
    systems = {} if row_systems is None else row_systems
    root = make_repo(tmp_path / "repo", contents)
    cr.write_manifest(root)
    names = "".join(
        f'[[system]]\nname = "{name}"\nsentence = "For the test."\n\n' for name in ("fitness", "normalization")
    )
    write(root, {"tests/equivalence/register/systems.toml": names})
    manifest = cr.read_manifest(root)
    for path, info in manifest["files"].items():
        chosen = systems.get(path, "fitness")
        rows = "".join(_row(f"{path}:{first}-{last}", chosen) for first, last in info["items"])
        write(root, {f"tests/equivalence/register/{path}.toml": f'legacy_file = "{path}"\n' + rows})
    return root


def _choose_module(
    root: Path,
    cases: dict[str, bool],
    system: str = "fitness",
    picker: str = 'return {"out": namespace["answer"]}',
) -> None:
    values = []
    entries = []
    for name, flag in cases.items():
        values.append(f'def _values_{name}():\n    return {{"flag": {flag!r}}}\n')
        entries.append(f'    "{name}": Case(values=_values_{name}, build=_build),')
    lines = [
        "from hydro_fetch.equivalence.capability_census import RejectedArms",
        "from hydro_fetch.equivalence.decorator import Evidence, equivalence",
        "from hydro_fetch.equivalence.lift_runner import Case, lift",
        "",
        *values,
        "def _build(values, folder):",
        '    return {"flag": values["flag"]}',
        "",
        f'@lift("{KEY_A}", cases={{',
        *entries,
        "})",
        "def _prepare(loaded):",
        '    return {"flag": loaded["flag"]}, {}',
        "",
        "@equivalence(",
        f'    Evidence(path="{A}", start_line=1, end_line=4, segment_digest="digest",',
        '             extraction_method="lifted", operation_class="elementwise",',
        '             rejected_arms=RejectedArms("choosing"), reference_value=None, known_limits=()),',
        "    declaration=_prepare,",
        '    new=lambda inputs: {"out": "?"},',
        ")",
        "def test_choose(namespace):",
        f"    {picker}",
        "",
    ]
    target = root / cr.RECORDS / "corpus" / f"{system}.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines), encoding="utf-8")


def _reasons(root: Path, system: str, entries: list[tuple[str, int, str]]) -> None:
    text = "".join(
        f'[[line]]\npath = "{path}"\nline = {line}\nreason = "{reason}"\n\n' for path, line, reason in entries
    )
    write(root, {f"tests/equivalence/unreached/{system}.toml": text})


def test_runnable_lines_are_the_lines_with_bytecode():
    text = "def f(flag):\n    if flag:\n        return 1\n    return 0\n"
    assert reach.runnable_lines(text) == {1, 2, 3, 4}
    assert reach.runnable_lines("x = 1\n", first=10) == {10}


def test_declared_reads_the_corpus_declaration(tmp_path):
    root = _repo(tmp_path)
    _choose_module(root, {"yes": True})
    found = reach.declared(root)
    assert [(entry.item, entry.system, entry.test) for entry in found] == [(KEY_A, "fitness", "test_choose")]


def test_an_unreached_line_without_a_reason_is_reported(tmp_path):
    root = _repo(tmp_path)
    _choose_module(root, {"yes": True})
    es.write(root)
    outcome = reach.report(root, "fitness")
    assert outcome.unreached == (reach.Line(A, 4),)
    assert any(f"{A}:4" in finding and "not reached" in finding for finding in outcome.findings)
    assert isinstance(reach.check(root, "fitness"), cr.Findings)


def test_a_reason_for_every_unreached_line_is_clean(tmp_path):
    root = _repo(tmp_path)
    _choose_module(root, {"yes": True})
    es.write(root)
    _reasons(root, "fitness", [(A, 4, "no case passes a false flag")])
    outcome = reach.report(root, "fitness")
    assert outcome.findings == ()
    assert outcome.excused == (reach.Line(A, 4),)
    assert isinstance(reach.check(root, "fitness"), cr.Clean)


def test_a_reason_for_a_reached_line_is_refused(tmp_path):
    root = _repo(tmp_path)
    _choose_module(root, {"yes": True})
    es.write(root)
    _reasons(root, "fitness", [(A, 2, "this line is reached"), (A, 4, "no case passes a false flag")])
    outcome = reach.report(root, "fitness")
    assert outcome.refused == (reach.Refused(A, 2, "reached"),)
    assert any(f"{A}:2" in finding and "reached" in finding for finding in outcome.findings)
    assert isinstance(reach.check(root, "fitness"), cr.Findings)


def test_every_case_is_run_and_no_line_is_unreached(tmp_path):
    root = _repo(tmp_path)
    _choose_module(root, {"yes": True, "no": False})
    es.write(root)
    outcome = reach.report(root, "fitness")
    assert outcome.findings == ()
    assert outcome.unreached == ()
    assert outcome.excused == ()
    assert outcome.reached == 3
    assert isinstance(reach.check(root, "fitness"), cr.Clean)


def test_a_shell_item_is_listed_as_not_measured(tmp_path):
    root = _repo(tmp_path)
    _choose_module(root, {"yes": True})
    es.write(root)
    _reasons(root, "fitness", [(A, 4, "no case passes a false flag")])
    outcome = reach.report(root, "fitness")
    assert reach.NotMeasuredItem(KEY_SH, "shell script") in outcome.not_measured
    assert outcome.findings == ()
    result = reach.check(root, "fitness")
    assert isinstance(result, cr.Clean)
    assert KEY_SH in "\n".join(result.figures["not_measured"])


def test_cli_prints_not_measured_and_exits_one_on_a_finding(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path)
    _choose_module(root, {"yes": True})
    es.write(root)
    monkeypatch.chdir(root)
    assert reach.main(["--system", "fitness"]) == 1
    out = capsys.readouterr().out
    assert "not measured" in out and KEY_SH in out
    assert f"{A}:4" in out
    _reasons(root, "fitness", [(A, 4, "no case passes a false flag")])
    assert reach.main(["--system", "fitness"]) == 0
    out = capsys.readouterr().out
    assert "not measured" in out and KEY_SH in out
    assert "clean:" in out


def test_an_entry_for_a_line_that_cannot_run_is_refused(tmp_path):
    root = _repo(tmp_path)
    _choose_module(root, {"yes": True})
    es.write(root)
    _reasons(root, "fitness", [(A, 4, "no case passes a false flag"), (A, 99, "not a line")])
    outcome = reach.report(root, "fitness")
    assert reach.Refused(A, 99, "no unreached line") in outcome.refused
    assert any(f"{A}:99" in finding for finding in outcome.findings)


def test_an_entry_with_no_reason_is_reported(tmp_path):
    root = _repo(tmp_path)
    _choose_module(root, {"yes": True})
    es.write(root)
    _reasons(root, "fitness", [(A, 4, "")])
    outcome = reach.report(root, "fitness")
    assert any(f"{A}:4" in finding and "no reason" in finding for finding in outcome.findings)
    assert outcome.excused == ()


def test_a_broken_reasons_file_is_reported(tmp_path):
    root = _repo(tmp_path)
    _choose_module(root, {"yes": True})
    es.write(root)
    write(root, {"tests/equivalence/unreached/fitness.toml": '[[line]\npath = "x"\n'})
    result = reach.check(root, "fitness")
    assert isinstance(result, cr.Findings)
    assert any("fitness.toml" in finding for finding in result.findings)


def test_an_unknown_system_is_reported(tmp_path):
    root = _repo(tmp_path)
    result = reach.check(root, "nonesuch")
    assert isinstance(result, cr.Findings)
    assert any("unknown system" in finding for finding in result.findings)


def test_only_the_named_system_is_checked(tmp_path):
    root = _repo(tmp_path, files={A: CHOOSE, B: TINY}, row_systems={A: "fitness", B: "normalization"})
    _choose_module(root, {"yes": True})
    es.write(root)
    fitness = reach.report(root, "fitness")
    assert [line.path for line in fitness.unreached + fitness.excused] == [A]
    assert not any(B in finding for finding in fitness.findings)
    normalization = reach.report(root, "normalization")
    assert reach.Line(B, 2) in normalization.unreached
    assert all(line.path == B for line in normalization.unreached)
    everything = reach.report(root)
    assert {line.path for line in everything.unreached} == {A, B}


def test_a_case_that_cannot_run_is_a_finding(tmp_path):
    root = _repo(tmp_path)
    _choose_module(root, {"yes": True}, picker='return {"out": namespace["missing"]}')
    es.write(root)
    outcome = reach.report(root, "fitness")
    assert any(KEY_A in finding and "a case could not run" in finding for finding in outcome.findings)
    assert outcome.unreached == ()
    assert all(entry.key != KEY_A for entry in outcome.not_measured)
    assert isinstance(reach.check(root, "fitness"), cr.Findings)


def test_an_unreached_line_needs_its_reason_in_the_file_of_the_system_that_owns_it(tmp_path):
    root = _repo(tmp_path, files={A: CHOOSE, SH: SHELL}, row_systems={A: "fitness", SH: "fitness"})
    row = (
        '[[item]]\nlines = [1, 4]\ndigest = "digest"\nverdict = "scope-in"\nreason = "test"\n'
        'system = "fitness"\n'
        'parts = [{lines = [2, 2], system = "normalization", holds = "answer"}]\n'
    )
    write(root, {f"tests/equivalence/register/{A}.toml": f'legacy_file = "{A}"\n' + row})
    _choose_module(root, {"no": False})
    es.write(root)
    normalization = reach.report(root, "normalization")
    assert reach.Line(A, 2) in normalization.unreached
    assert any(f"{A}:2" in finding and "unreached/normalization.toml" in finding for finding in normalization.findings)
    assert reach.report(root, "fitness").findings == ()
    _reasons(root, "normalization", [(A, 2, "no case passes a true flag")])
    assert reach.report(root, "normalization").findings == ()
    write(root, {"tests/equivalence/unreached/normalization.toml": ""})
    _reasons(root, "fitness", [(A, 2, "in the wrong file")])
    normalization = reach.report(root, "normalization")
    assert any(f"{A}:2" in finding and "unreached/normalization.toml" in finding for finding in normalization.findings)
    fitness = reach.report(root, "fitness")
    assert any(
        f"{A}:2" in finding and "unreached/fitness.toml" in finding and "names no unreached line" in finding
        for finding in fitness.findings
    )


def test_a_python_item_without_stored_text_is_a_finding(tmp_path):
    root = _repo(tmp_path)
    _choose_module(root, {"yes": True})
    es.write(root)
    es.text_path(root, cr.parse_key(KEY_A)).unlink()
    outcome = reach.report(root, "fitness")
    assert any(KEY_A in finding and "cannot be read" in finding for finding in outcome.findings)
    assert outcome.unreached == ()
    assert all(entry.key != KEY_A for entry in outcome.not_measured)
    assert isinstance(reach.check(root, "fitness"), cr.Findings)
