"""The command that answers for a commit, on the stored folder of a small project."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "docs"))

import ready  # noqa: E402

SYSTEMS = {"product": True, "delivery": False}
MARK = "<!-- passage: {0}\nsystem: {0}\nneeds: []\nrelies: nothing\nbecause: a test\n-->\n"
INDEX = f"# Start\n{MARK.format('product')}\n```python\nprint(1)\n```\n"
PLAIN = f"# Plain\n{MARK.format('product')}\nNo step.\n"
LATER = f"# Later\n{MARK.format('delivery')}\n```python\nprint(2)\n```\n"
PAGES = "- {page: index.md, title: Home}\n- {page: plain.md, title: Plain}\n- {page: later.md, title: Later}\n"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def git(root: Path, *arguments: str) -> str:
    command = ["git", "-c", "user.name=a", "-c", "user.email=a@b", "-c", "commit.gpgsign=false", *arguments]
    return subprocess.run(command, cwd=root, check=True, capture_output=True, text=True).stdout.strip()


class Stored:
    """A checkout, the stored package files and the folder of the site of one version."""

    def __init__(self, tmp_path: Path, version: str) -> None:
        self.version = version
        self.root, self.folder, self.files = tmp_path / "root", tmp_path / "folder", tmp_path / "dist"
        register = self.root / "tests" / "equivalence" / "register"
        register.mkdir(parents=True)
        (register / "systems.toml").write_text(
            "".join(
                f'[[system]]\nname = "{name}"\nsentence = "Of {name}."\ncomplete = {str(done).lower()}\n'
                for name, done in SYSTEMS.items()
            ),
            encoding="utf-8",
        )
        (self.root / "docs").mkdir()
        for name, text in {"pages.yaml": PAGES, "index.md": INDEX, "plain.md": PLAIN, "later.md": LATER}.items():
            (self.root / "docs" / name).write_text(text, encoding="utf-8")
        (self.root / "uv.lock").write_text("locked\n", encoding="utf-8")
        git(self.root, "init", "-q")
        git(self.root, "commit", "-q", "--allow-empty", "--no-verify", "-m", "one")
        self.commit = git(self.root, "rev-parse", "HEAD")

        self.files.mkdir()
        pair = {"x-1-py3-none-any.whl": b"wheel", "x-1.tar.gz": b"source"}
        for name, data in pair.items():
            (self.files / name).write_bytes(data)
        sums = "".join(f"{sha(data)}  {name}\n" for name, data in pair.items())
        (self.files / "SHA256SUMS").write_text(sums, encoding="utf-8")

        listed = {}
        for name in ("index.html", "plain/index.html"):
            path = self.folder / "site" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name, encoding="utf-8")
            listed[name] = {"sha256": sha(name.encode()), "size": len(name)}
        (self.folder / "files.json").write_text(json.dumps(listed), encoding="utf-8")
        line = INDEX.split("\n").index("```python") + 1
        self.write(
            {
                "version": version,
                "commit": self.commit,
                "lock_digest": sha(b"locked\n"),
                "wheel": sha(b"wheel"),
                "mode": "release",
                "steps": [{"page": "index.md", "name": f"line {line}", "outcome": "passed", "by": "run"}],
                "pages": {"index.md": "real", "plain.md": "none"},
            }
        )

    def record(self) -> dict:
        return json.loads((self.folder / "record.json").read_text(encoding="utf-8"))

    def write(self, record: dict) -> None:
        (self.folder / "record.json").write_text(json.dumps(record), encoding="utf-8")

    def problems(self) -> str:
        return "\n".join(ready.problems(self.root, self.folder, self.commit, self.version, self.files))


@pytest.fixture(params=["0.2.0", "0.2.0rc1"])
def stored(request, tmp_path) -> Stored:
    return Stored(tmp_path, request.param)


def test_a_sound_folder_passes_also_with_pages_that_ask_no_source(stored):
    assert stored.problems() == ""
    stored.write(stored.record() | {"pages": {"index.md": "none", "plain.md": "none"}})
    assert stored.problems() == ""


@pytest.mark.parametrize(
    ("change", "named"),
    [
        ({"lock_digest": sha(b"another lock\n")}, "uv.lock"),
        ({"commit": "0" * 40}, "commit of the record"),
        ({"version": "0.1.0"}, "version of the record"),
        ({"wheel": sha(b"another wheel")}, "another wheel"),
        ({"wheel": None}, "another wheel"),
        ({"mode": "change"}, "mode of the record"),
        ({"pages": {}}, "has no page"),
        ({"pages": {"index.md": "real"}}, "plain.md"),
        ({"pages": {"index.md": "real", "plain.md": "none", "later.md": "none"}}, "later.md"),
        ({"pages": {"index.md": "stored", "plain.md": "none"}}, "`stored`"),
        ({"steps": []}, "not recorded as passed"),
    ],
)
def test_a_record_that_does_not_answer_is_refused(stored, change, named):
    stored.write(stored.record() | change)
    assert named in stored.problems()


@pytest.mark.parametrize(
    "change", [{"outcome": "failed"}, {"outcome": "not run"}, {"by": "person"}, {"name": "line 1"}]
)
def test_a_step_that_the_run_did_not_pass_is_refused(stored, change):
    record = stored.record()
    record["steps"] = [record["steps"][0] | change]
    stored.write(record)
    assert "not recorded as passed" in stored.problems()


@pytest.mark.parametrize("damage", ["altered", "absent", "added"])
def test_a_folder_that_differs_from_its_list_is_refused(stored, damage):
    path = stored.folder / "site" / ("extra.html" if damage == "added" else "plain/index.html")
    if damage == "absent":
        path.unlink()
    else:
        path.write_text("another", encoding="utf-8")
    assert "the file is" in stored.problems()


@pytest.mark.parametrize("name", ["record.json", "files.json"])
def test_absent_evidence_is_refused(stored, name):
    (stored.folder / name).unlink()
    assert name in stored.problems()


def test_absent_package_files_are_refused(stored):
    (stored.files / "SHA256SUMS").unlink()
    assert "stored package files" in stored.problems()


def test_another_checkout_than_that_of_the_commit_is_refused(stored):
    git(stored.root, "commit", "-q", "--allow-empty", "--no-verify", "-m", "two")
    assert "the checkout is not at the commit" in stored.problems()


def test_pages_whose_only_steps_are_by_hand_are_refused(stored):
    index = INDEX.replace("```python\nprint(1)", "<!-- by-hand: it, needs: cluster -->\n```bash\nsrun true")
    (stored.root / "docs" / "index.md").write_text(index, encoding="utf-8")
    record = stored.record()
    record["steps"] = [{"page": "index.md", "name": "it", "outcome": "passed", "by": "person"}]
    stored.write(record)
    found = stored.problems()
    assert "the run carried out no step" in found
    # Nothing records that a person ran it, whatever the record of the site says.
    assert "has no run by hand" in found
