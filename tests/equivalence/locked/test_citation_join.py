"""Tests of the citation join: each citation-join finding is raised by a made-up case."""

from __future__ import annotations

from pathlib import Path

from hydro_fetch.equivalence import citation_join as cj
from hydro_fetch.equivalence import corpus_record as cr
from hydro_fetch.equivalence import extraction_store, register, register_checks
from hydro_fetch.equivalence.range_cutter import RULE, cut_range, label

from .._support import LEGACY, make_repo, write

ROOT = Path(__file__).resolve().parents[3]
A = f"{LEGACY}/a.py"
B = f"{LEGACY}/b.py"
KEY_A = f"{A}:1-1"
KEY_B = f"{B}:1-1"
SOURCES = {A: "y = x + 1\n", B: "z = q + 2\n"}


def _row(key: str, **changes: str | None) -> str:
    path, _, span = key.rpartition(":")
    first, last = (int(part) for part in span.split("-"))
    values: dict[str, str | None] = {
        "lines": f"[{first}, {last}]",
        "digest": '"digest"',
        "verdict": '"scope-in"',
        "reason": '"adds"',
        "system": '"fitness"',
        "gate": '{date = "2026-01-01", quote = "agreed"}',
    }
    values.update(changes)
    return "[[item]]\n" + "".join(f"{name} = {value}\n" for name, value in values.items() if value is not None)


def _repo(tmp_path: Path, rows: dict[str, list[str]] | None = None, files: dict[str, str] | None = None) -> Path:
    root = make_repo(tmp_path / "repo", dict(SOURCES if files is None else files))
    cr.write_manifest(root)
    systems = "".join(
        f'[[system]]\nname = "{name}"\nsentence = "For the test."\n\n' for name in ("fitness", "normalization")
    )
    write(root, {"tests/equivalence/register/systems.toml": systems})
    chosen = rows if rows is not None else {A: [_row(KEY_A)]}
    for path, tables in chosen.items():
        write(root, {f"tests/equivalence/register/{path}.toml": f'legacy_file = "{path}"\n' + "".join(tables)})
    return root


def _module(root: Path, function: str, key: str, **options: object) -> None:
    path, _, span = key.rpartition(":")
    first, last = (int(part) for part in span.split("-"))
    digest = label(RULE, cut_range(root, path, first, last))
    capability = str(options.get("capability", "add"))
    rejected = tuple(options.get("rejected", ()))
    adapted = bool(options.get("adapted", False))
    supporting = tuple(options.get("supporting", ()))
    values = str(options.get("values", 'return {"x": 1}'))
    hand_worked = options.get("hand_worked")
    hand_argument = "" if hand_worked is None else f", hand_worked={hand_worked}"
    system = str(options.get("system", "fitness"))
    declared_lines = options.get("lines")
    lines_argument = "" if declared_lines is None else f", lines={declared_lines!r}"
    case_name = str(options.get("case_name", "default"))
    lines = [
        "import numpy as np",
        "",
        "from hydro_fetch.equivalence.capability_census import RejectedArms",
        "from hydro_fetch.equivalence.decorator import Evidence, equivalence",
        "from hydro_fetch.equivalence.lift_runner import Case, lift",
        "",
        "",
        f"def {function}_values():",
        f"    {values}",
        "",
        "",
        f"def {function}_build(values, folder):",
        '    return {"x": values["x"]}',
        "",
        "",
        f'@lift("{key}", supporting={supporting!r}, adapted={adapted!r}{lines_argument}, cases='
        f'{{"{case_name}": Case(values={function}_values, build={function}_build)}})',
        f"def {function}_prepare(loaded):",
        '    return {"x": loaded["x"]}, {}',
        "",
        "",
        "@equivalence(",
        f'    Evidence(path="{path}", start_line={first}, end_line={last}, segment_digest="{digest}",',
        '             extraction_method="lifted", operation_class="elementwise",',
        f'             rejected_arms=RejectedArms("{capability}", {rejected!r}),',
        "             reference_value=None, known_limits=()),",
        f"    declaration={function}_prepare,",
        f'    new=lambda inputs: {{"x": 0}}{hand_argument},',
        ")",
        f"def {function}(namespace):",
        '    return {"y": 1}',
    ]
    target = root / cr.RECORDS / "corpus" / f"{system}.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    previous = target.read_text(encoding="utf-8") if target.exists() else ""
    target.write_text(previous + "\n" + "\n".join(lines) + "\n", encoding="utf-8")


def _findings(root: Path, **options: object) -> str:
    result = cj.check(root, **options)
    return " | ".join(result.findings) if isinstance(result, cr.Findings) else f"clean: {result}"


def test_discovery_reads_the_declaration(tmp_path):
    root = _repo(tmp_path, files=SOURCES)
    _module(
        root,
        "test_copy",
        KEY_A,
        capability="duplicate latitude check",
        rejected=(KEY_B,),
        adapted=True,
        hand_worked="lambda outputs: True",
        supporting=(KEY_B,),
    )
    found = cj.declared(root)
    assert len(found) == 1
    entry = found[0]
    assert entry.item == KEY_A
    assert entry.capability == "duplicate latitude check"
    assert entry.rejected == (KEY_B,)
    assert entry.adapted and entry.hand_worked
    assert entry.supporting == (KEY_B,)
    assert [case.name for case in entry.cases] == ["default"]
    assert cj.supporting(root) == {KEY_B}


def test_a_complete_corpus_is_clean(tmp_path):
    root = _repo(tmp_path)
    _module(root, "test_ok", KEY_A)
    assert isinstance(cj.check(root), cr.Clean)


def test_a_scope_in_row_no_test_cites_is_reported(tmp_path):
    root = _repo(tmp_path, rows={A: [_row(KEY_A)], B: [_row(KEY_B, system='"normalization"')]})
    _module(root, "test_only_a", KEY_A)
    found = _findings(root)
    assert f"{KEY_B}: no test cites this scope-in row" in found


def test_a_cited_key_with_no_row_is_not_exactly_one_scope_in_row(tmp_path):
    root = _repo(tmp_path, rows={A: [_row(KEY_A)]})
    _module(root, "test_b", KEY_B)
    assert "is not exactly one scope-in row with an approval or a stated obvious fact: 0 register row(s)" in _findings(
        root
    )


def test_a_cited_key_with_two_rows_is_not_exactly_one_scope_in_row(tmp_path):
    root = _repo(tmp_path, rows={A: [_row(KEY_A), _row(KEY_A)]})
    _module(root, "test_a", KEY_A)
    assert "2 register row(s)" in _findings(root)


def test_a_cited_discard_row_is_not_a_scope_in_row(tmp_path):
    rows = {
        A: [_row(KEY_A)],
        B: [_row(KEY_B, verdict='"discard"', reason='"identical"', same_as=f'"{KEY_A}"', system=None)],
    }
    root = _repo(tmp_path, rows=rows)
    _module(root, "test_a", KEY_A)
    _module(root, "test_b", KEY_B)
    assert "its verdict is 'discard'" in _findings(root)


def test_a_cited_row_without_gate_or_obvious_is_refused(tmp_path):
    rows = {A: [_row(KEY_A, gate=None)]}
    root = _repo(tmp_path, rows=rows)
    _module(root, "test_a", KEY_A)
    assert "it carries neither" in _findings(root)


def test_a_cited_row_with_obvious_is_clean(tmp_path):
    rows = {A: [_row(KEY_A, gate=None, obvious='"it is a sum"')]}
    root = _repo(tmp_path, rows=rows)
    _module(root, "test_a", KEY_A)
    assert isinstance(cj.check(root), cr.Clean)


def test_a_copy_the_kept_rows_test_does_not_name_is_reported(tmp_path):
    rows = {
        A: [_row(KEY_A)],
        B: [_row(KEY_B, verdict='"discard"', reason='"identical"', same_as=f'"{KEY_A}"', system=None)],
    }
    root = _repo(tmp_path, rows=rows)
    _module(root, "test_a", KEY_A)
    assert f"{KEY_B}: the test citing {KEY_A} does not name this identical copy" in _findings(root)


def test_a_copy_named_by_the_kept_rows_test_is_clean(tmp_path):
    rows = {
        A: [_row(KEY_A)],
        B: [_row(KEY_B, verdict='"discard"', reason='"identical"', same_as=f'"{KEY_A}"', system=None)],
    }
    root = _repo(tmp_path, rows=rows)
    _module(root, "test_a", KEY_A, rejected=(KEY_B,))
    assert isinstance(cj.check(root), cr.Clean)


def test_an_adapted_copy_without_a_hand_worked_case_is_reported(tmp_path):
    root = _repo(tmp_path)
    _module(root, "test_adapted", KEY_A, adapted=True)
    assert f"adapted copy of {KEY_A} has no hand-worked case" in _findings(root)


def test_an_adapted_copy_with_a_hand_worked_case_is_clean(tmp_path):
    root = _repo(tmp_path)
    _module(root, "test_adapted", KEY_A, adapted=True, hand_worked="lambda outputs: True")
    assert isinstance(cj.check(root), cr.Clean)


def test_a_case_whose_values_use_a_random_generator_is_reported(tmp_path):
    root = _repo(tmp_path)
    _module(root, "test_random", KEY_A, values="return np.random.rand(3)")
    assert "case 'default' values() uses a random generator" in _findings(root)


def test_a_case_whose_values_draw_from_the_standard_random_module_is_reported(tmp_path):
    root = _repo(tmp_path)
    _module(root, "test_random", KEY_A, values="import random\n    return {'x': random.random()}")
    found = _findings(root)
    assert "test_random: case 'default' values() uses a random generator" in found


def test_deterministic_values_are_clean(tmp_path):
    root = _repo(tmp_path)
    _module(root, "test_ok", KEY_A, values="return np.asarray([1, 2, 3])")
    assert isinstance(cj.check(root), cr.Clean)


def test_a_capability_that_claims_no_existing_item_is_reported(tmp_path):
    root = _repo(tmp_path)
    entries = [
        cj.Declared(item=KEY_A, capability="add", source="tests/equivalence/corpus/fitness.py", test="test_a"),
        cj.Declared(
            item=f"{LEGACY}/missing.py:1-1",
            capability="lonely",
            source="tests/equivalence/corpus/fitness.py",
            test="test_l",
        ),
    ]
    found = _findings(root, declarations=entries)
    assert "capability 'lonely': claims no existing item" in found


def test_an_item_no_declared_capability_claims_is_reported(tmp_path):
    root = _repo(tmp_path, rows={A: [_row(KEY_A)], B: [_row(KEY_B, system='"normalization"')]})
    _module(root, "test_a", KEY_A)
    found = _findings(root)
    assert f"{KEY_B}: no declared capability claims this item" in found


def test_no_declared_capability_is_not_a_clean_state(tmp_path):
    root = _repo(tmp_path)
    found = _findings(root, declarations=[])
    assert "capability census" in found and "no capability is declared" in found


def test_a_system_scopes_both_directions(tmp_path):
    rows = {A: [_row(KEY_A)], B: [_row(KEY_B, system='"normalization"')]}
    root = _repo(tmp_path, rows=rows)
    _module(root, "test_a", KEY_A)
    assert isinstance(cj.check(root, system="fitness"), cr.Clean)
    assert f"{KEY_B}: no test cites this scope-in row" in _findings(root, system="normalization")
    assert "unknown system" in _findings(root, system="nowhere")


def test_the_command_reports_a_finding_and_a_clean_join(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path)
    _module(root, "test_a", KEY_A)
    monkeypatch.chdir(root)
    assert cj.main(["--system", "fitness"]) == 0
    assert "clean" in capsys.readouterr().out
    _module(root, "test_b", KEY_B)
    assert cj.main(["--system", "fitness"]) == 1
    assert "not exactly one scope-in row" in capsys.readouterr().out


PARTS_SOURCE = "y = x + 1\nz = x + 2\na = y + z\nb = a + 1\nc = b + 1\n"


def _parts_repo(tmp_path: Path) -> tuple[Path, str]:
    key = f"{A}:1-5"
    parts = '[{lines = [2, 3], system = "correction", holds = "c"}, {lines = [4, 5], system = "delivery", holds = "d"}]'
    rows = {A: [_row(key, system='"normalization"', parts=parts)]}
    root = _repo(tmp_path, rows=rows, files={A: PARTS_SOURCE})
    systems = "".join(
        f'[[system]]\nname = "{name}"\nsentence = "For the test."\n\n'
        for name in ("normalization", "correction", "delivery")
    )
    write(root, {"tests/equivalence/register/systems.toml": systems})
    return root, key


def test_a_row_with_parts_asks_for_each_part_and_the_kept_lines(tmp_path):
    root, key = _parts_repo(tmp_path)
    _module(root, "test_kept", key)
    found = _findings(root)
    assert f"{key}: no comparison of lines 2-3 for correction" in found
    assert f"{key}: no comparison of lines 4-5 for delivery" in found
    assert "kept lines" not in found
    _module(root, "test_correction", key, lines=((2, 3),), case_name="default_correction")
    _module(root, "test_delivery", key, lines=((4, 5),), case_name="default_delivery")
    assert isinstance(cj.check(root), cr.Clean)


def test_a_test_belongs_to_the_system_owning_its_lines_whatever_module_it_is_in(tmp_path):
    root, key = _parts_repo(tmp_path)
    _module(root, "test_kept", key)
    _module(root, "test_correction", key, lines=((2, 3),), case_name="default_correction")
    _module(root, "test_delivery", key, lines=((4, 5),), case_name="default_delivery")
    assert isinstance(cj.check(root, system="correction"), cr.Clean)
    assert isinstance(cj.check(root, system="delivery"), cr.Clean)
    assert isinstance(cj.check(root, system="normalization"), cr.Clean)


def test_a_declaration_whose_lines_span_systems_is_reported(tmp_path):
    root, key = _parts_repo(tmp_path)
    _module(root, "test_kept", key)
    _module(root, "test_correction", key, lines=((2, 3),), case_name="default_correction")
    _module(root, "test_delivery", key, lines=((4, 5),), case_name="default_delivery")
    _module(root, "test_span", key, lines=((1, 2),), case_name="default_span")
    found = _findings(root)
    assert "of " + key + " do not belong to one system" in found


def test_a_case_name_used_twice_with_different_lines_is_reported(tmp_path):
    root, key = _parts_repo(tmp_path)
    _module(root, "test_kept", key)
    _module(root, "test_correction", key, lines=((2, 3),))
    _module(root, "test_delivery", key, lines=((4, 5),), case_name="default_delivery")
    found = _findings(root)
    assert "case name 'default' of " + key + " is used twice with different lines" in found


def test_the_committed_register_and_stored_texts_are_clean():
    results = cr.run_checks(ROOT, [cr.CORPUS_CHECK, extraction_store.STORE_CHECK, register_checks.REGISTER_CHECK])
    for check_result in results.values():
        assert isinstance(check_result, cr.Clean), check_result
    verdicts = register.verdicts(ROOT)
    scope_in = {key for key, verdict in verdicts.items() if verdict == "scope-in"}
    assert len(scope_in) == 93
    assert scope_in <= set(extraction_store.stored_keys(ROOT))
