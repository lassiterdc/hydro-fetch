"""The licence audit of the absorbed scripts, and the notices that must agree with it."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from hydro_fetch.equivalence import extraction_store

ROOT = Path(__file__).resolve().parents[2]
NOTICES = "THIRD_PARTY_NOTICES.md"
EXTRACTS = "tests/equivalence/extractions/_old_code_to_refactor/from_multidriver_swg"

SCRIPTS = (
    "_a2_dwnld_aorc_pre_mrms.py",
    "_a_dwnld_and_process_water-level-data.py",
    "_b_gen_wshed-precip-tseries-from-mrms.py",
    "_c_gen_ncei_hrly_and_daily_data.py",
)

SOURCE_COMMIT = "1fba5826d024cf10ffb5d31ebd268b2900c48651"
SOURCE_DIR = "_old_code_to_refactor"

HEADERS = (
    "Script",
    "Source path and full commit",
    "Edits",
    "Stored extracts",
    "Declared licence and where it is declared",
    "Result",
)
COLUMNS = tuple(header.lower() for header in HEADERS)
RESULTS = ("confirmed", "not confirmed")

MIT_LICENSE = """\
MIT License

Copyright (c) 2022 Daniel Lassiter

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

_MIT_NORMALIZED = " ".join(MIT_LICENSE.split())
_RANGE = re.compile(r"(?<!\d)(\d+)-(\d+)(?!\d)")
_COMMIT = re.compile(r"\b[0-9a-f]{40}\b")
_SEPARATOR = re.compile(r"^:?-{3,}:?$")
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*$")


class NoticeError(ValueError):
    """THIRD_PARTY_NOTICES.md departs from the audit rule."""


def _cell(text: str) -> str:
    return text.strip().strip("`").strip()


def _cells(line: str) -> list[str]:
    body = line.strip()
    if body.startswith("|"):
        body = body[1:]
    if body.endswith("|"):
        body = body[:-1]
    return [cell.strip() for cell in body.split("|")]


def _tables(text: str) -> list[tuple[list[str], list[list[str]]]]:
    """Every pipe table in the file, as (header, rows)."""
    tables: list[tuple[list[str], list[list[str]]]] = []
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        if not lines[index].lstrip().startswith("|"):
            index += 1
            continue
        block: list[str] = []
        while index < len(lines) and lines[index].lstrip().startswith("|"):
            block.append(lines[index])
            index += 1
        if len(block) >= 2 and all(_SEPARATOR.match(cell) for cell in _cells(block[1])):
            tables.append((_cells(block[0]), [_cells(line) for line in block[2:]]))
        else:
            tables.append((_cells(block[0]), [_cells(line) for line in block[1:]]))
    return tables


def _stored_ranges(root: Path, script: str) -> list[tuple[int, int]]:
    prefix = f"{SOURCE_DIR}/from_multidriver_swg/{script}:"
    spans = []
    for key in extraction_store.stored_keys(root):
        if key.startswith(prefix):
            first, _, last = key.rpartition(":")[2].partition("-")
            spans.append((int(first), int(last)))
    return sorted(spans)


def _heading_sections(text: str) -> list[tuple[str, str]]:
    sections: list[tuple[str, str]] = []
    heading: str | None = None
    body: list[str] = []
    for line in text.splitlines():
        match = _HEADING.match(line)
        if match:
            if heading is not None:
                sections.append((heading, "\n".join(body)))
            heading, body = match.group(2).strip(), []
            continue
        if heading is not None:
            body.append(line)
    if heading is not None:
        sections.append((heading, "\n".join(body)))
    return sections


def _mit_count(text: str) -> int:
    return " ".join(text.split()).count(_MIT_NORMALIZED)


def _notice_sections(text: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for heading, body in _heading_sections(text):
        name = _cell(heading)
        if name in SCRIPTS:
            found[name] = (found.get(name, "") + "\n" + body).strip()
    return found


def _check_row(root: Path, script: str, row: dict[str, str], problems: list[str]) -> None:
    result = row["result"].strip()
    if result and result not in RESULTS:
        problems.append(f"{NOTICES}: {script}: result {result!r} is not one of {RESULTS}")

    source = row["source path and full commit"]
    if source.strip(" `"):
        if _COMMIT.findall(source) != [SOURCE_COMMIT]:
            problems.append(f"{NOTICES}: {script}: source commit is not {SOURCE_COMMIT}")
        expected = f"{SOURCE_DIR}/{script}"
        if expected not in source:
            problems.append(f"{NOTICES}: {script}: source path is not {expected}")

    extracts = row["stored extracts"]
    if extracts.strip(" `"):
        listed = [(int(first), int(last)) for first, last in _RANGE.findall(extracts)]
        stored = _stored_ranges(root, script)
        if len(listed) != len(set(listed)) or sorted(listed) != stored:
            problems.append(f"{NOTICES}: {script}: stored extracts {extracts!r} differ from the stored ones {stored!r}")


def audit_problems(root: Path) -> list[str]:
    """Every disagreement between THIRD_PARTY_NOTICES.md and the audit rule."""
    path = root / NOTICES
    if not path.exists():
        return [f"{NOTICES}: missing"]
    text = path.read_text(encoding="utf-8")
    problems: list[str] = []

    tables = _tables(text)
    if not tables:
        return [f"{NOTICES}: no audit table"]
    if len(tables) > 1:
        problems.append(f"{NOTICES}: expected one table, found {len(tables)}")
    header, cells = tables[0]
    if tuple(cell.lower() for cell in header) != COLUMNS:
        problems.append(f"{NOTICES}: table columns are {header!r}, not {list(HEADERS)!r}")
        return problems

    rows: dict[str, dict[str, str]] = {}
    for number, row_cells in enumerate(cells, start=1):
        if len(row_cells) != len(COLUMNS):
            problems.append(f"{NOTICES}: row {number} has {len(row_cells)} cells, not {len(COLUMNS)}")
            continue
        row = dict(zip(COLUMNS, row_cells, strict=True))
        for column, value in row.items():
            if not value.strip(" `"):
                problems.append(f"{NOTICES}: empty field {column!r} in row {number}")
        script = _cell(row["script"])
        if not script:
            continue
        if script in rows:
            problems.append(f"{NOTICES}: double row for {script}")
            continue
        rows[script] = row
        if script not in SCRIPTS:
            problems.append(f"{NOTICES}: unknown script {script}")
            continue
        _check_row(root, script, row, problems)
    for script in SCRIPTS:
        if script not in rows:
            problems.append(f"{NOTICES}: missing row for {script}")

    notices = _notice_sections(text)
    for heading, body in _heading_sections(text):
        if _cell(heading) not in SCRIPTS and _mit_count(body):
            problems.append(
                f"{NOTICES}: MIT licence text appears under heading {heading!r}, which does not name an absorbed script"
            )
    named_total = sum(_mit_count(body) for body in notices.values())
    total = _mit_count(text)
    if total != named_total:
        problems.append(
            f"{NOTICES}: MIT licence text occurs {total} time(s) in the file but {named_total} time(s) "
            "inside sections headed by an absorbed script name"
        )
    for script, row in rows.items():
        if script not in SCRIPTS:
            continue
        result = row["result"].strip()
        if result == "confirmed" and script not in notices:
            problems.append(f"{NOTICES}: confirmed row {script} has no notice")
        if result == "not confirmed" and script in notices:
            problems.append(f"{NOTICES}: notice for unconfirmed script {script}")
    for script, body in notices.items():
        count = _mit_count(body)
        if count == 0:
            problems.append(f"{NOTICES}: notice for {script} lacks the MIT licence text")
        elif count > 1:
            problems.append(f"{NOTICES}: notice for {script} holds {count} copies of the MIT licence text")
    return problems


def check_notices(root: Path) -> None:
    """Raise NoticeError when the audit table or its notices disagree with the rule."""
    problems = audit_problems(root)
    if problems:
        raise NoticeError("; ".join(problems))


def test_the_committed_audit_is_complete_and_its_notices_agree():
    assert audit_problems(ROOT) == []


def test_the_committed_audit_records_the_declared_licence():
    header, cells = _tables((ROOT / NOTICES).read_text(encoding="utf-8"))[0]
    assert tuple(cell.lower() for cell in header) == COLUMNS
    rows = {_cell(cells[row][0]): dict(zip(COLUMNS, cells[row], strict=True)) for row in range(len(cells))}
    assert set(rows) == set(SCRIPTS)
    for script, row in rows.items():
        assert row["result"].strip() == "confirmed", script
        assert SOURCE_COMMIT in row["source path and full commit"], script
        assert "MIT" in row["declared licence and where it is declared"], script
        assert "pyproject.toml" in row["declared licence and where it is declared"], script


def _stored_names(script: str) -> list[str]:
    return [f"{first}-{last}" for first, last in _stored_ranges(ROOT, script)]


def _row(script: str, **changes: str) -> dict[str, str]:
    row = {
        "script": f"`{script}`",
        "source path and full commit": f"`{SOURCE_DIR}/{script}` at `{SOURCE_COMMIT}` in `multidriver-swg`",
        "edits": "Provenance header added; import changed",
        "stored extracts": ", ".join(f"`{name}`" for name in _stored_names(script)),
        "declared licence and where it is declared": f"MIT in `pyproject.toml` at `{SOURCE_COMMIT}`",
        "result": "confirmed",
    }
    row.update(changes)
    return row


def _default_rows() -> list[dict[str, str]]:
    return [_row(script) for script in SCRIPTS]


def _document(rows: list[dict[str, str]], notices: list[str] | None = None) -> str:
    if notices is None:
        notices = list(SCRIPTS)
    lines = [
        "# Third-party notices",
        "",
        "## Audit",
        "",
        "| " + " | ".join(HEADERS) + " |",
        "|" + "|".join("---" for _ in HEADERS) + "|",
    ]
    lines += ["| " + " | ".join(row[column] for column in COLUMNS) + " |" for row in rows]
    if notices:
        lines += ["", "## Notices", ""]
        for script in notices:
            lines += [f"### `{script}`", "", MIT_LICENSE, ""]
    return "\n".join(lines) + "\n"


def _make(tmp_path: Path, rows: list[dict[str, str]] | None = None, notices: list[str] | None = None) -> Path:
    for script in SCRIPTS:
        folder = tmp_path / EXTRACTS / script
        folder.mkdir(parents=True, exist_ok=True)
        for name in _stored_names(script):
            (folder / f"{name}.txt").write_text("x\n")
    chosen = _default_rows() if rows is None else rows
    (tmp_path / NOTICES).write_text(_document(chosen, notices=notices))
    return tmp_path


def test_a_made_up_complete_file_is_clean(tmp_path: Path):
    assert audit_problems(_make(tmp_path)) == []


def test_a_bare_list_of_names_is_refused(tmp_path: Path):
    root = _make(tmp_path)
    names = "\n".join(f"- `{script}`" for script in SCRIPTS)
    (root / NOTICES).write_text(f"# Third-party notices\n\n{names}\n")
    assert any("table" in problem for problem in audit_problems(root))


def test_a_missing_row_is_refused(tmp_path: Path):
    rows = _default_rows()[1:]
    problems = audit_problems(_make(tmp_path, rows=rows))
    assert any("missing row" in problem and SCRIPTS[0] in problem for problem in problems)


def test_a_double_row_is_refused(tmp_path: Path):
    rows = _default_rows()
    rows.append(dict(rows[0]))
    problems = audit_problems(_make(tmp_path, rows=rows))
    assert any("double row" in problem and SCRIPTS[0] in problem for problem in problems)


@pytest.mark.parametrize("column", COLUMNS)
def test_an_empty_field_is_refused(tmp_path: Path, column: str):
    rows = _default_rows()
    rows[0][column] = "  "
    problems = audit_problems(_make(tmp_path, rows=rows))
    assert any("empty field" in problem and column in problem for problem in problems)


def test_a_different_list_of_extracts_is_refused(tmp_path: Path):
    rows = _default_rows()
    rows[1]["stored extracts"] += ", `999-1000`"
    problems = audit_problems(_make(tmp_path, rows=rows))
    assert any("stored extracts" in problem and SCRIPTS[1] in problem for problem in problems)

    missing = _default_rows()
    dropped = missing[2]["stored extracts"].rsplit(",", 1)[0]
    missing[2]["stored extracts"] = dropped
    problems = audit_problems(_make(tmp_path / "other", rows=missing))
    assert any("stored extracts" in problem and SCRIPTS[2] in problem for problem in problems)

    extra_extract = _make(tmp_path / "third")
    (extra_extract / EXTRACTS / SCRIPTS[3] / "999-1000.txt").write_text("x\n")
    problems = audit_problems(extra_extract)
    assert any("stored extracts" in problem and SCRIPTS[3] in problem for problem in problems)


def test_a_notice_for_an_unconfirmed_script_is_refused(tmp_path: Path):
    rows = _default_rows()
    rows[0]["result"] = "not confirmed"
    problems = audit_problems(_make(tmp_path, rows=rows))
    assert any("unconfirmed" in problem and SCRIPTS[0] in problem for problem in problems)


def test_a_confirmed_row_without_a_notice_is_refused(tmp_path: Path):
    problems = audit_problems(_make(tmp_path, notices=list(SCRIPTS[1:])))
    assert any("has no notice" in problem and SCRIPTS[0] in problem for problem in problems)


def test_an_unconfirmed_row_without_a_notice_is_clean(tmp_path: Path):
    rows = _default_rows()
    rows[0]["result"] = "not confirmed"
    assert audit_problems(_make(tmp_path, rows=rows, notices=list(SCRIPTS[1:]))) == []


def test_an_unknown_result_is_refused(tmp_path: Path):
    rows = _default_rows()
    rows[0]["result"] = "maybe"
    problems = audit_problems(_make(tmp_path, rows=rows))
    assert any("result" in problem and "maybe" in problem for problem in problems)


def test_a_short_commit_is_refused(tmp_path: Path):
    rows = _default_rows()
    rows[0]["source path and full commit"] = "`_old_code_to_refactor/" + SCRIPTS[0] + "` at `1fba582`"
    problems = audit_problems(_make(tmp_path, rows=rows))
    assert any("source commit" in problem for problem in problems)


@pytest.mark.parametrize(
    "heading",
    [
        f"### MIT notice for `{SCRIPTS[0]}`",
        f"### `{SCRIPTS[0]}` (MIT)",
        f"### `from_multidriver_swg/{SCRIPTS[0]}`",
        f"**{SCRIPTS[0]}**",
    ],
)
def test_a_notice_not_headed_by_the_script_name_is_refused(tmp_path: Path, heading: str):
    rows = _default_rows()
    rows[0]["result"] = "not confirmed"
    root = _make(tmp_path, rows=rows, notices=list(SCRIPTS[1:]))
    path = root / NOTICES
    path.write_text(f"{path.read_text(encoding='utf-8')}\n{heading}\n\n{MIT_LICENSE}", encoding="utf-8")
    assert audit_problems(root) != []


def test_a_notice_without_the_mit_text_is_refused(tmp_path: Path):
    root = _make(tmp_path)
    text = (
        (root / NOTICES).read_text(encoding="utf-8").replace("Permission is hereby granted", "Permission is withheld")
    )
    (root / NOTICES).write_text(text)
    problems = audit_problems(root)
    assert any("MIT licence text" in problem for problem in problems)


def test_check_notices_raises_notice_error_on_a_defect(tmp_path: Path):
    rows = _default_rows()[1:]
    with pytest.raises(NoticeError):
        check_notices(_make(tmp_path, rows=rows))
