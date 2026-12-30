"""Reviewer's tests: every reader agrees on who owns a comparison's lines (DR-13, DR-14, DR-15)."""

from __future__ import annotations

from pathlib import Path

from hydro_fetch.equivalence import corpus_record as cr
from hydro_fetch.equivalence import extraction_store as es
from hydro_fetch.equivalence import reach, register
from hydro_fetch.equivalence.range_cutter import RULE, cut_range, label

from .._support import LEGACY, make_repo, write
from .test_citation_join import A, _findings, _module, _repo, _row
from .test_release_check import (
    PARTS_PATH,
    _decision,
    _parts_capture,
    _parts_module_text,
    _parts_repository,
    _report,
)

# The shape of the row of hpc/_i_extract_mrms_at_gages.py 69-145: one comparison of `fitness`
# covers two parts of the row (101-117 and 138-142).
SOURCE = "a = x + 1\nb = a + 1\nc = b + 1\nd = c + 1\ne = d + 1\n"


def _two_parts_of_one_system(tmp_path: Path) -> tuple[Path, str]:
    key = f"{A}:1-5"
    parts = '[{lines = [2, 2], system = "fitness", holds = "a"}, {lines = [4, 4], system = "fitness", holds = "b"}]'
    root = _repo(tmp_path, rows={A: [_row(key, system='"normalization"', parts=parts)]}, files={A: SOURCE})
    return root, key


def test_one_comparison_may_cover_two_parts_of_one_system(tmp_path):
    root, key = _two_parts_of_one_system(tmp_path)
    _module(root, "test_kept", key)
    _module(root, "test_both", key, lines=((2, 2), (4, 4)), case_name="default_statistics")
    found = _findings(root)
    assert found.startswith("clean"), found


def test_the_tide_gage_row_names_only_the_part_left_without_a_comparison(tmp_path):
    source = "".join(f"v{number} = {number}\n" for number in range(1, 68))
    key = f"{A}:1-67"
    # lines 207-273 of the tide gage script, shifted to 1-67
    parts = (
        '[{lines = [14, 17], system = "correction", holds = "surge"},'
        ' {lines = [25, 28], system = "correction", holds = "hourly surge"},'
        ' {lines = [40, 66], system = "delivery", holds = "exports"}]'
    )
    root = _repo(tmp_path, rows={A: [_row(key, system='"normalization"', parts=parts)]}, files={A: source})
    systems = "".join(
        f'[[system]]\nname = "{name}"\nsentence = "For the test."\n\n'
        for name in ("normalization", "correction", "delivery")
    )
    write(root, {"tests/equivalence/register/systems.toml": systems})
    _module(root, "test_kept", key)
    _module(root, "test_surge", key, lines=((14, 17),), case_name="default_surge")
    _module(root, "test_export", key, lines=((40, 66),), case_name="default_export")
    assert _findings(root) == f"{key}: no comparison of lines 25-28 for correction"
    owned = {
        (owner.system, owner.lines)
        for owner in register.owners(register.read_file(root / f"tests/equivalence/register/{A}.toml", A)[0])
    }
    assert ("normalization", ((1, 13),)) not in owned
    assert ("normalization", ((1, 13), (18, 24), (29, 39), (67, 67))) in owned


def test_an_unreached_line_of_a_discarded_supporting_item_is_still_reported(tmp_path):
    helpers = f"{LEGACY}/helpers.py"
    main = f"{LEGACY}/main.py"
    files: dict[str, str | bytes] = {
        helpers: "def choose(flag):\n    if flag:\n        return 1\n    return 0\n\n\ndef other():\n    return 2\n",
        main: "answer = choose(flag)\n",
    }
    root = make_repo(tmp_path / "repo", files)
    cr.write_manifest(root)
    manifest = cr.read_manifest(root)
    choose, other = (f"{helpers}:{first}-{last}" for first, last in manifest["files"][helpers]["items"])
    main_key = f"{main}:1-1"
    names = "".join(
        f'[[system]]\nname = "{name}"\nsentence = "For the test."\n\n' for name in ("fitness", "normalization")
    )

    def row(key: str, verdict: str, system: str | None) -> str:
        first, _, last = key.rpartition(":")[2].partition("-")
        line = "" if system is None else f'system = "{system}"\n'
        return (
            f'[[item]]\nlines = [{first}, {last}]\ndigest = "digest"\nverdict = "{verdict}"\n'
            f'reason = "test"\n{line}gate = {{date = "2026-01-01", quote = "agreed"}}\n'
        )

    write(
        root,
        {
            "tests/equivalence/register/systems.toml": names,
            f"tests/equivalence/register/{helpers}.toml": f'legacy_file = "{helpers}"\n'
            + row(choose, "discard", None)
            + row(other, "scope-in", "normalization"),
            f"tests/equivalence/register/{main}.toml": f'legacy_file = "{main}"\n'
            + row(main_key, "scope-in", "fitness"),
        },
    )
    module = "\n".join(
        [
            "from hydro_fetch.equivalence.capability_census import RejectedArms",
            "from hydro_fetch.equivalence.decorator import Evidence, equivalence",
            "from hydro_fetch.equivalence.lift_runner import Case, lift",
            "",
            "def _values():",
            '    return {"flag": True}',
            "",
            "def _build(values, folder):",
            '    return {"flag": values["flag"]}',
            "",
            f'@lift("{main_key}", supporting=("{choose}",), cases={{"default": Case(values=_values, build=_build)}})',
            "def _prepare(loaded):",
            '    return {"flag": loaded["flag"]}, {}',
            "",
            "@equivalence(",
            f'    Evidence(path="{main}", start_line=1, end_line=1, segment_digest="digest",',
            '             extraction_method="lifted", operation_class="elementwise",',
            '             rejected_arms=RejectedArms("add"), reference_value=None, known_limits=()),',
            "    declaration=_prepare,",
            '    new=lambda inputs: {"out": 1},',
            ")",
            "def test_main(namespace):",
            '    return {"out": namespace["answer"]}',
            "",
        ]
    )
    write(root, {f"{cr.RECORDS}/corpus/fitness.py": module})
    es.write(root)
    outcome = reach.report(root)
    assert reach.Line(helpers, 4) in outcome.unreached, outcome.findings


def test_the_release_check_counts_one_comparison_over_two_parts_for_both(tmp_path, monkeypatch):
    root, _ = _parts_repository(tmp_path, monkeypatch, correction_complete=True)
    comparisons = [
        {"name": "kept", "lines": None, "case": "default"},
        {"name": "corr_a", "lines": ((2, 3), (4, 5)), "case": "default_correction_a"},
    ]
    digest = label(RULE, cut_range(root, PARTS_PATH, 1, 8))
    module = root / cr.RECORDS / "corpus" / "parts.py"
    module.write_text(_parts_module_text(1, 8, digest, comparisons), encoding="utf-8")
    _parts_capture(root, comparisons)
    report = _report(
        ["normalization", "correction", "delivery"],
        {"normalization": {"passed": 1}, "correction": {"passed": 1}},
    )
    decision = _decision(root, report)
    assert decision.passes, decision.stops


def test_a_reason_in_one_system_file_still_answers_for_a_shared_discarded_item(tmp_path):
    """A row without parts reads as before: one line needs one reason, in one system's file."""
    helpers = f"{LEGACY}/helpers.py"
    mains = {"fitness": f"{LEGACY}/main_f.py", "normalization": f"{LEGACY}/main_n.py"}
    files: dict[str, str | bytes] = {helpers: "def choose(flag):\n    if flag:\n        return 1\n    return 0\n"}
    files.update(dict.fromkeys(mains.values(), "answer = choose(flag)\n"))
    root = make_repo(tmp_path / "repo", files)
    cr.write_manifest(root)
    first, last = cr.read_manifest(root)["files"][helpers]["items"][0]
    choose = f"{helpers}:{first}-{last}"
    names = "".join(f'[[system]]\nname = "{name}"\nsentence = "For the test."\n\n' for name in mains)
    records = {
        "tests/equivalence/register/systems.toml": names,
        f"tests/equivalence/register/{helpers}.toml": f'legacy_file = "{helpers}"\n'
        + _row(choose, verdict='"discard"', system=None),
    }
    for system, path in mains.items():
        records[f"tests/equivalence/register/{path}.toml"] = f'legacy_file = "{path}"\n' + _row(
            f"{path}:1-1", system=f'"{system}"'
        )
        records[f"{cr.RECORDS}/corpus/{system}.py"] = "\n".join(
            [
                "from hydro_fetch.equivalence.capability_census import RejectedArms",
                "from hydro_fetch.equivalence.decorator import Evidence, equivalence",
                "from hydro_fetch.equivalence.lift_runner import Case, lift",
                "",
                "def _values():",
                '    return {"flag": True}',
                "",
                "def _build(values, folder):",
                '    return {"flag": values["flag"]}',
                "",
                f'@lift("{path}:1-1", supporting=("{choose}",), '
                'cases={"default": Case(values=_values, build=_build)})',
                "def _prepare(loaded):",
                '    return {"flag": loaded["flag"]}, {}',
                "",
                "@equivalence(",
                f'    Evidence(path="{path}", start_line=1, end_line=1, segment_digest="digest",',
                '             extraction_method="lifted", operation_class="elementwise",',
                '             rejected_arms=RejectedArms("add"), reference_value=None, known_limits=()),',
                "    declaration=_prepare,",
                '    new=lambda inputs: {"out": 1},',
                ")",
                "def test_main(namespace):",
                '    return {"out": namespace["answer"]}',
                "",
            ]
        )
    records["tests/equivalence/unreached/fitness.toml"] = (
        f'[[line]]\npath = "{helpers}"\nline = 4\nreason = "only the true branch runs"\n'
    )
    write(root, records)
    es.write(root)
    outcome = reach.report(root)
    assert outcome.unreached == (), outcome.findings
