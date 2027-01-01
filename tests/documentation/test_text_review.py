"""Review of the text check: the files it brings along, and the links of the finished pages."""

from __future__ import annotations

import pytest

from tests.documentation.test_text import REPOSITORY, finished, kinds, text_check


def test_every_tracked_text_of_the_repository_has_its_place(monkeypatch):
    # The step `docs` fails on a tracked text of no kind, the word list of the spelling rule included.
    monkeypatch.setattr(kinds, "_site", lambda _: ([], [], []))
    assert [problem for problem in kinds.survey().problems if problem.endswith("(file)")] == []


@pytest.mark.parametrize(
    ("address", "rule"),
    [
        (f"{REPOSITORY}/blob/develop/a.py", "HydroFetch.CodeLink"),
        (f"{REPOSITORY}/blob/v0.2.0/a.py#L5", "HydroFetch.CodeLine"),
    ],
)
def test_the_address_of_a_link_on_a_finished_page_is_read(tmp_path, address, rule):
    findings, problems = finished(tmp_path, article=f'<p><a href="{address}">code</a></p>')
    assert [finding.rule for finding in findings] == [rule]
    assert problems == []


@pytest.mark.parametrize("header", ["Examples", "Example", "Note"])
def test_a_section_that_holds_only_a_fenced_block_passes(header):
    # The page shows it as a section; leaving the block out must not empty the section.
    words = f"Do it.\n\n{header}:\n    ```python\n    fetch()\n    ```"
    assert text_check.docstring_findings("function:f", words) == []
