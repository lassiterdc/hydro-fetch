"""The forms of scripts/scan_private.py: what each one reads, what it prints and how it ends."""

from __future__ import annotations

import json
import shutil
import subprocess

from tests.test_planning_references import (
    REF,
    ROOT,
    commit,
    git,
    make_repo,
    own_git_and_no_private_list,  # noqa: F401
    places,
    sp,
)

PRIVATE = "zzz-" + "hidden"  # matched by the private list below and by no public pattern
LIST_COMMIT = "0123456789" * 4
PRIVATE_LIST = f"""# commit of private-patterns.toml: {LIST_COMMIT}
[extend]
path = ".gitleaks.toml"

[[rules]]
id = "private-example"
regex = '''{PRIVATE}'''
"""


def test_the_check_command_reads_files_names_messages_branch_and_tags(tmp_path, capsys):
    root = make_repo(tmp_path / "r")
    base = commit(root, {".gitignore": "ignored\n"})
    git(root, "checkout", "-q", "-b", f"work/{REF}")
    head = commit(root, {"a.py": f"# {REF}\n", f"{REF}.txt": f"{REF}\n"}, f"about {REF}")
    git(root, "tag", "-a", f"v-{REF}", "-m", f"the tag of {REF}")
    (root / "new.txt").write_text(f"{REF}\n")
    (root / "ignored").write_text(f"{REF}\n")

    status, found = places(root, tmp_path)

    assert status == 1 and base != head
    assert found == {
        "a.py:1",
        "new.txt:1",
        "(a file with a reference in its name):1",
        "file name in the working tree",
        f"{head} message",
        f"branch name {head}",
        f"tag name {head}",
        f"{head} tag message",
    }
    out = capsys.readouterr().out
    assert REF not in out and REF not in (tmp_path / "report.json").read_text()
    assert "private patterns were not checked" in out
    assert sp.main(["--require-private"], root) == 2


def test_private_patterns_are_added_and_only_the_commit_of_the_list_is_printed(tmp_path, capsys, monkeypatch):
    root = make_repo(tmp_path / "r")
    commit(root, {"a.py": f"# {PRIVATE}\n"})
    private = tmp_path / "private.toml"
    private.write_text(PRIVATE_LIST)

    assert places(root, tmp_path)[0] == 0
    status, found = places(root, tmp_path, "--private-list", str(private))
    assert status == 1 and "a.py:1" in found
    out = capsys.readouterr().out
    assert f"private list commit: {LIST_COMMIT}\n" in out
    assert PRIVATE not in out and "# commit of" not in out

    monkeypatch.setenv("PRIVATE_PATTERNS", PRIVATE_LIST.split("\n", 1)[1])
    assert sp.main(["--require-private"], root) == 1
    assert "the private list names no commit" in capsys.readouterr().out

    # A list that does not build on the public settings would switch the public patterns off.
    private.write_text(PRIVATE_LIST.replace('path = ".gitleaks.toml"', 'path = "other.toml"'))
    assert sp.main(["--private-list", str(private)], root) == 2


def test_a_stray_reference_is_found_beside_a_kept_one(tmp_path, capsys):
    """The kept text is kept in its own file only, and no file or comment is passed over."""
    kept_in = "tests/product/data/ro-crate-1.2-context.jsonld"
    word = "Se" + "at"
    root = make_repo(tmp_path / "r")
    commit(
        root,
        {
            kept_in: f"{word}\n{word} {REF}\n{REF}\n",
            ".gitleaks.toml": f"# {REF}\n",
            "tests/test_planning_references.py": f"# {REF}\n",
            "other.txt": f"{word}\n{REF}  # gitleaks:allow\n",
            "_old_code_to_refactor/a.py": f"# {REF}\n",
        },
    )

    _, found = places(root, tmp_path)

    assert {place for place in found if " " not in place} == {
        f"{kept_in}:2",
        f"{kept_in}:3",
        ".gitleaks.toml:1",
        "tests/test_planning_references.py:1",
        "other.txt:1",
        "other.txt:2",
        "_old_code_to_refactor/a.py:1",
    }
    assert "kept on purpose, role-word: " in capsys.readouterr().out
    (root / ".gitleaksignore").write_text("x\n")
    assert sp.main([], root) == 2  # gitleaks would obey it


def test_text_that_begins_like_a_binary_file_is_read(tmp_path):
    root = make_repo(tmp_path / "r")
    head = commit(root, {"a.md": f"MZ {REF}\n"}, f"SQLi: {REF}")
    assert places(root, tmp_path) == (1, {"a.md:1", f"{head} message"})


def test_a_path_that_turns_from_a_file_into_a_folder_is_scanned(tmp_path):
    origin = make_repo(tmp_path / "origin")
    commit(origin, {"x": "1\n"})
    (origin / "x").unlink()
    commit(origin, {"x/y": f"# {REF}\n"})
    root = tmp_path / "clone"
    git(tmp_path, "clone", "-q", str(origin), str(root))
    assert places(root, tmp_path, "--published")[0] == 1


def test_old_history_is_passed_over_except_by_the_published_form(tmp_path, monkeypatch):
    origin = make_repo(tmp_path / "origin")
    old = commit(origin, {"a.py": "x = 1\n"}, f"about {REF}")
    monkeypatch.setattr(sp, "RECORDED_UNTIL", old)
    added = commit(origin, {"a.py": f"x = 1\n# {REF}\n"})
    removed = commit(origin, {"a.py": "x = 1\n"})
    root = tmp_path / "clone"
    git(tmp_path, "clone", "-q", str(origin), str(root))
    # A branch and a tag that the clone does not have yet.
    git(origin, "checkout", "-q", "-b", "later")
    later = commit(origin, {"b.py": f"# {REF}\n"}, "add files")  # the message of the commits above
    git(origin, "tag", "light-" + REF, old)

    since = {f"{added} a.py:2", f"{later} b.py:1", f"tag name {old}"}
    assert places(root, tmp_path) == (1, {f"{added} a.py:2"}) and removed
    assert places(root, tmp_path, "--daily") == (1, since)
    assert places(root, tmp_path, "--published") == (1, since | {f"{old} message"})
    report = json.loads((tmp_path / "report.json").read_text())
    assert {"rule": "decision-or-record-number", "place": f"{old} message"} in report

    git(root, "remote", "set-url", "origin", str(tmp_path / "gone"))
    assert places(root, tmp_path, "--published") == (2, set())


def test_the_daily_form_reports_only_what_is_new_since_the_commits_already_seen(tmp_path, monkeypatch):
    origin = make_repo(tmp_path / "origin")
    released = commit(origin, {f"{REF}.txt": f"{REF}\n"}, f"about {REF}")
    monkeypatch.setattr(sp, "ALREADY_SEEN", (released,))
    root = tmp_path / "clone"
    git(tmp_path, "clone", "-q", str(origin), str(root))

    assert places(root, tmp_path, "--daily") == (0, set())
    everything = places(root, tmp_path, "--published")[1]
    assert {f"{released} message", f"file name {released}"} <= everything

    later = commit(origin, {"b.py": f"# {REF}\n"})
    # The unchanged file and its name count again in the tree of a later commit.
    assert places(root, tmp_path, "--daily")[1] == {
        f"file name {later}",
        f"{later} (a file with a reference in its name):1",
        f"{later} b.py:1",
    }


def test_the_hook_refuses_a_push_with_a_reference(tmp_path, monkeypatch):
    root = make_repo(tmp_path / "r")
    for name in (".gitleaks.toml", ".githooks/pre-push", "scripts/scan_private.py"):
        (root / name).parent.mkdir(exist_ok=True)
        shutil.copy(ROOT / name, root / name)
    head = commit(root, {"a.py": "x = 1\n"})
    git(tmp_path, "init", "-q", "--bare", str(tmp_path / "remote"))
    git(root, "remote", "add", "origin", str(tmp_path / "remote"))
    git(root, "config", "core.hooksPath", ".githooks")

    def push(*refs: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", "push", "origin", *refs], cwd=root, capture_output=True, text=True)

    assert push("main").returncode == 0

    git(root, "tag", "-a", "v1", "-m", f"the tag of {REF}", head)
    refused = push("v1")  # a tag sent alone
    assert refused.returncode != 0
    assert f"{head} tag message" in refused.stdout + refused.stderr
    assert REF not in refused.stdout + refused.stderr

    # The private list comes from the project folder, and the whole tree of what is sent is read.
    projects = tmp_path / "projects"
    projects.mkdir()
    (projects / "private-patterns.toml").write_text(PRIVATE_LIST)
    commit(root, {"a.py": f"# {PRIVATE}\n"})
    git(root, "checkout", "-q", "-b", "other")
    assert push("other", "--dry-run").returncode == 0
    monkeypatch.setenv("HYDRO_FETCH_PROJECTS", str(projects))
    refused = push("other")
    assert refused.returncode != 0 and f"private list commit: {LIST_COMMIT}" in refused.stdout + refused.stderr
    assert git(tmp_path / "remote", "for-each-ref", "--format=%(refname)") == "refs/heads/main"


def test_only_the_line_of_the_commit_tools_is_passed_over(tmp_path, capsys):
    root = make_repo(tmp_path / "r")
    line = "S" + "eat-Binding: " + "0" * 64
    commit(root, {"a.py": "x = 1\n"}, f"a change\n\n{line}")
    assert places(root, tmp_path) == (0, set())
    other = commit(root, {"a.py": "x = 2\n"}, f"a change\n\n{line} and more")
    assert places(root, tmp_path) == (1, {f"{other} message"})
