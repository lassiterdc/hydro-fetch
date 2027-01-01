"""Review of the list of kinds: who checks what, and the refusals of a faulty list."""

from __future__ import annotations

import pytest

from tests.documentation.test_kinds import kinds, project, track  # noqa: F401  (`project` is a fixture)

# Each check with the kinds it looks at, from the approved table of kinds.
LOOKS_AT = {
    "repeats": {
        "guide page",
        "text of an entry",
        "README, also the description on PyPI",
        "file for contributors",
        "package description and citation",
    },
    "agreement": {"guide page", "README, also the description on PyPI", "file for contributors"},
    "present": {"text of an entry", "help of the commands"},
    "complete": {"made page"},
}


@pytest.mark.parametrize("check", LOOKS_AT)
def test_a_check_looks_at_the_kinds_of_the_approved_table(check):
    assert {row["name"] for row in kinds.read_table()["kinds"] if check in row["checks"]} == LOOKS_AT[check]


def changed(tmp_path_factory, old: str, new: str):
    table = tmp_path_factory.mktemp("list") / "kinds.yaml"
    text = kinds.TABLE.read_text(encoding="utf-8")
    assert old in text
    table.write_text(text.replace(old, new, 1), encoding="utf-8")
    return table


@pytest.mark.parametrize(
    ("old", "new", "reason"),
    [
        ('found: {files: ["HISTORY.md"]}', 'found: {file: ["HISTORY.md"]}', "no way `file`"),
        ("- name: list of changes", "- name: guide page", "two rows are called `guide page`"),
        ("    checks: [vale]\n", "    checks: []\n", "has no `checks`"),
    ],
)
def test_a_faulty_list_is_refused(project, tmp_path_factory, old, new, reason):  # noqa: F811
    with pytest.raises(kinds.KindsError, match=reason):
        kinds.survey(project, changed(tmp_path_factory, old, new))


def test_a_text_both_of_a_kind_and_left_out_is_refused(project, tmp_path_factory):  # noqa: F811
    table = changed(tmp_path_factory, 'files: ["openwiki/**"]', 'files: ["openwiki/**", "docs/usage.md"]')
    assert kinds.survey(project, table).problems == ["docs/usage.md: of a kind and left out at once (file)"]


def test_a_star_stays_inside_its_folder(project, tmp_path_factory):  # noqa: F811
    track(project, "docs/deeper/page.md")
    table = changed(tmp_path_factory, 'files: ["docs/**/*.md"]', 'files: ["docs/*.md"]')
    assert kinds.survey(project, table).problems == ["docs/deeper/page.md: a text of no kind and not left out (file)"]
