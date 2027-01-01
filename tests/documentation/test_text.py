"""The rules of the public text, the finished pages and the findings that stand."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "docs"))

import kinds  # noqa: E402
import text_check  # noqa: E402

REPOSITORY = "https://github.com/lassiterdc/hydro-fetch"
TABLE = {"article": "article", "theme_parts": ["footer"]}
PAGE = "<html><body><nav>{menu}</nav><div>{notice}</div><article>{article}</article><footer>TODO</footer></body></html>"


def written(text: str) -> list[tuple[str, str]]:
    """The rules and the words they find in one written page."""
    findings, problems = text_check.check_written([kinds.Text("guide page", "docs/page.md", words=text)])
    assert problems == []
    return [(finding.rule.removeprefix("HydroFetch."), finding.match) for finding in findings]


@pytest.mark.parametrize(
    ("text", "rule", "match"),
    [
        ("Plots are coming soon.", "Unfinished", "coming soon"),
        ("TBD", "Unfinished", "TBD"),
        ("The page is under construction.", "Unfinished", "under construction"),
        ("Open the data set.", "Terms", "data set"),
        ("Each rain gauge reports.", "Terms", "rain gauge"),
        ("Write a config file.", "Terms", "config file"),
        ("See Github.", "Terms", "Github"),
        ("It is on Github", "Terms", "Github"),
        ("See `deliver.py:51`.", "CodeLine", "deliver.py:51"),
        ("See line 51 of `deliver.py`.", "CodeLine", "line 51 of `deliver.py"),
        (f"[code]({REPOSITORY}/blob/v0.2.0/a.py#L51)", "CodeLine", "#L51"),
        (f"[code]({REPOSITORY}/blob/develop/a.py)", "CodeLink", "lassiterdc/hydro-fetch/blob/develop"),
        ("!!! note\n    Words.", "SpecialForm", "!!!"),
        ("```{note}\nWords.\n```", "SpecialForm", "```{"),
        ("You will recieve it.", "Spelling", "recieve"),
    ],
)
def test_a_rule_finds(text, rule, match):
    # A wrong form of a name can be a spelling error too.
    assert [found for found in written(text) if rule == "Spelling" or found[0] != "Spelling"] == [(rule, match)]


@pytest.mark.parametrize(
    "text",
    [
        "## What the software cannot do yet",
        "Run `data set`, `Github` and `config file` in code.\n\n```text\nrain gauge TODO\n```",
        "Read line 3 of the time series.",
        f"[code]({REPOSITORY}/blob/v0.2.0/a.py)",
        "```bash\nls\n```",
        "Deposit it at Zenodo and run it with Apptainer.",
    ],
)
def test_a_rule_passes(text):
    assert written(text) == []


def test_a_comment_that_switches_vale_off_is_refused_outside_code():
    text = kinds.Text("guide page", "docs/page.md", words="<!-- vale off -->\n\nTODO\n\n`<!-- vale on -->`\n")
    _, problems = text_check.check_written([text])
    assert len(problems) == 1 and problems[0].startswith("docs/page.md: a comment switches Vale off")


def test_a_finding_in_a_docstring_keeps_its_line_and_indented_sections_are_read():
    words = "Do it.\n\nArgs:\n    a: coming soon."
    findings, _ = text_check.check_written([kinds.Text("docstring that is shown", "function:f", words=words)])
    assert [(f.place, f.line, f.match) for f in findings] == [("function:f", 4, "coming soon")]


def finished(tmp_path: Path, entries: list[str] | None = None, table: dict = TABLE, **parts: str):
    page = tmp_path / "index.html"
    page.write_text(PAGE.format(**{"menu": "Home", "notice": "Words.", "article": "<p>Words.</p>", **parts}), "utf-8")
    return text_check.check_finished({"index.html": page}, {"index.html": entries or []}, table)


def test_the_theme_part_is_taken_out_and_both_marks_come_out(tmp_path):
    assert finished(tmp_path) == ([], [])


@pytest.mark.parametrize("where", ["menu", "notice", "article"])
def test_unfinished_text_is_found_anywhere_on_a_finished_page(tmp_path, where):
    findings, problems = finished(tmp_path, **{where: "<p>coming soon</p>"})
    assert [(f.place, f.match) for f in findings] == [("index.html", "coming soon")]
    assert problems == []


def test_a_finding_on_a_made_page_names_the_entry(tmp_path):
    article = (
        "<p>Words.</p><section><span id='function:one'></span><h2>One</h2><p>TODO</p></section>"
        "<section id='function:two'><h2>Two</h2><p>TBD</p></section><p>FIXME</p>"
    )
    findings, problems = finished(tmp_path, ["function:one", "function:two"], article=article)
    assert sorted((f.match, f.place) for f in findings) == [
        ("FIXME", "index.html"),
        ("TBD", "index.html function:two"),
        ("TODO", "index.html function:one"),
    ]
    assert problems == []


def test_a_comment_of_a_finished_page_does_not_switch_vale_off(tmp_path):
    findings, _ = finished(tmp_path, article="<!-- vale off --><p>TODO</p>")
    assert [f.match for f in findings] == ["TODO"]


def test_an_article_whose_end_is_not_read_fails(tmp_path):
    table = {"article": "article", "theme_parts": ["footer", "article > p:last-child"]}
    _, problems = finished(tmp_path, table=table)
    assert len(problems) == 1 and "`qzmarkend` of its article did not come out" in problems[0]


def test_a_selector_that_matches_nothing_and_an_absent_entry_fail(tmp_path):
    table = {"article": "article", "theme_parts": ["footer", ".gone"]}
    _, problems = finished(tmp_path, ["function:gone"], table)
    assert problems == [
        "index.html: the entry `function:gone` is absent",
        "kinds.yaml: the selector `.gone` matches nothing",
    ]


@pytest.mark.parametrize(
    "words",
    [
        "One sentence.",
        "Do it.\n\n    Args:\n        a: The one.\n\n    Returns:\n        The other.\n    ",
        "Do it.\n\nNote:\n    Words.",
        "Do it.\n\n```yaml\nReturns:\n:param a: b\n```",
    ],
)
def test_a_docstring_in_the_google_form_passes(words):
    assert text_check.docstring_findings("function:f", words) == []


@pytest.mark.parametrize(
    "words",
    [
        "Do it.\n\nArgs:\n    a: The one.\n:param b: The other.",
        "Do it.\n\nParameters\n----------\na : int",
        "Do it.\n\nArgs:\nnot indented",
        "Do it.\n\nArgs:\n    a without a colon",
    ],
)
def test_a_mixed_or_broken_section_is_found(words):
    assert {f.rule for f in text_check.docstring_findings("function:f", words)} == {"Docstring"}


FINDING = text_check.Finding("HydroFetch.Terms", "docs/page.md", "data set", "write 'dataset'", 1)
ROW = {"rule": "HydroFetch.Terms", "place": "docs/page.md", "text": "data set", "matches": 1, "reason": "a name"}


def test_an_exception_that_matches_as_often_as_it_says_excuses():
    assert text_check.apply_exceptions([FINDING], [ROW]) == ([], [])


@pytest.mark.parametrize("findings", [[], [FINDING, FINDING]], ids=["nothing", "once more"])
def test_an_exception_that_matches_another_number_fails(findings):
    left, problems = text_check.apply_exceptions(findings, [ROW])
    assert left == findings and len(problems) == 1


def test_an_exception_without_a_reason_fails(tmp_path):
    path = tmp_path / "exceptions.yaml"
    path.write_text("- {rule: a, place: b, text: c, matches: 1}\n", encoding="utf-8")
    with pytest.raises(text_check.TextError, match="row 1 has no `reason`"):
        text_check.read_exceptions(path)
