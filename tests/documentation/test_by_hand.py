"""The record of the steps run by hand: its two questions, and what a page shows of it."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "docs"))

import build  # noqa: E402
import by_hand  # noqa: E402
import release_pages  # noqa: E402
import run_pages  # noqa: E402

from tests.documentation.test_review import CORE, SEEN, page, small  # noqa: E402

MARK = "<!-- by-hand: {}, needs: cluster -->\n```bash\napptainer exec image.sif {}\n```\n"
PAGE = page() + "\n" + MARK.format("first", "one") + "\n" + MARK.format("second", "two")
BOTH = {"first": "successful", "second": "successful"}


@pytest.fixture
def root(tmp_path: Path) -> Path:
    for name, text in (
        ("docs/pages.yaml", "- {page: a.md, title: A}\n"),
        ("docs/a.md", PAGE),
        ("tests/equivalence/register/systems.toml", '[[system]]\nname = "query"\ncomplete = false\n'),
        ("container/Dockerfile", "FROM scratch\n"),
        ("uv.lock", "version = 1\n"),
    ):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    small(tmp_path)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(tmp_path)]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "commit", "-qm", "x", "--allow-empty"], check=True)
    return tmp_path


def run(root: Path, outcomes: dict[str, str]) -> None:
    given = {
        "version": "1.2.0",
        "image": "sha256:abc",
        "steps": {name: {"outcome": outcome, "printed": f"printed by {name}"} for name, outcome in outcomes.items()},
    }
    path = root / "outcomes.yaml"
    path.write_text(yaml.safe_dump(given), encoding="utf-8")
    by_hand.record("a.md", "someone", path, small(root))


def check(root: Path) -> dict:
    return by_hand.check(root, small(root, core=(root / "src" / "small" / "core.py").read_text()).sources)


def test_a_step_that_was_not_run_fails_and_two_successful_ones_pass(root):
    with pytest.raises(by_hand.RefusedError, match="`first` has no run by hand"):
        check(root)
    run(root, {"first": "successful", "second": "not run"})
    with pytest.raises(by_hand.RefusedError, match="`second` is recorded as `not run`") as refused:
        check(root)
    assert "`first`" not in str(refused.value)
    run(root, BOTH)
    assert check(root)["a.md"]["expired"] == []


def test_a_changed_default_expires_a_run_and_only_a_new_run_renews_it(root):
    run(root, BOTH)
    (root / "src" / "small" / "core.py").write_text(CORE.replace("limit=5", "limit=10"), encoding="utf-8")
    changed = ["things function:small.core.root"]
    assert check(root)["a.md"]["expired"] == changed
    one = small(root, core=CORE.replace("limit=5", "limit=10"))
    one.confirm(("docs/a.md", "a", "function:small.core.root"), **SEEN)
    assert check(root)["a.md"]["expired"] == changed
    by_hand.record("a.md", "someone", root / "outcomes.yaml", one)
    assert check(root)["a.md"]["expired"] == []


@pytest.mark.parametrize(
    ("name", "part"),
    [
        ("uv.lock", "lock"),
        ("container/Dockerfile", "recipe container/Dockerfile"),
        ("docs/examples/gages.yaml", "examples gages.yaml"),
    ],
)
def test_each_file_of_the_state_expires_a_run(root, name, part):
    run(root, BOTH)
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text("changed\n", encoding="utf-8")
    assert check(root)["a.md"]["expired"] == [part]


def test_an_expired_run_is_told_to_a_change_and_refuses_a_version_with_the_page(root, capsys):
    run(root, BOTH)
    (root / "uv.lock").write_text("version = 2\n", encoding="utf-8")
    sources = small(root).sources
    with_page = release_pages.Choice([{"page": "a.md"}], {})
    build.check_by_hand(root, sources, with_page, None)
    assert "a.md: the run by hand has expired: lock" in capsys.readouterr().out
    build.check_by_hand(root, sources, release_pages.Choice([], {}), "1.2.0")
    with pytest.raises(build.BuildError, match="a.md: the run by hand has expired"):
        build.check_by_hand(root, sources, with_page, "1.2.0")
    run(root, BOTH)
    build.check_by_hand(root, sources, with_page, "1.2.0")


def test_a_step_added_to_a_page_fails_until_it_is_run(root):
    run(root, BOTH)
    (root / "docs" / "a.md").write_text(PAGE + "\n" + MARK.format("third", "three"), encoding="utf-8")
    with pytest.raises(by_hand.RefusedError, match="`third` has no run by hand"):
        check(root)
    run(root, BOTH | {"third": "successful"})
    assert check(root)["a.md"]["expired"] == []


def test_the_page_shows_what_the_run_printed_with_date_and_version(root):
    run(root, BOTH)
    (root / "copy").mkdir()
    (root / "copy" / "a.md").write_text(PAGE, encoding="utf-8")
    records, origins = run_pages.run(root, root / "copy", [{"page": "a.md"}], None, None)
    shown = (root / "copy" / "a.md").read_text(encoding="utf-8")
    date = by_hand.records(root)["a.md"]["date"]
    assert f"Run by hand on {date} with version 1.2.0:\n\n```text\nprinted by first\n```" in shown
    assert shown.index("printed by first") < shown.index("image.sif two") < shown.index("printed by second")
    assert [(step["name"], step["outcome"], step["by"]) for step in records] == [
        ("first", "passed", "person"),
        ("second", "passed", "person"),
    ]
    assert origins == {"a.md": "none"}


def test_record_takes_every_step_of_the_page_and_does_not_run_on_github(root, monkeypatch):
    with pytest.raises(by_hand.RefusedError, match="the step `second` of a.md is absent"):
        run(root, {"first": "successful"})
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    with pytest.raises(by_hand.RefusedError, match="GitHub"):
        run(root, BOTH)
    assert not (root / "docs" / "by_hand.yaml").exists()
