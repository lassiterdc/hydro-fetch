"""What scripts/check_statements.py refuses, on a copy of the files it compares."""

from __future__ import annotations

import importlib.util
import io
import os
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
_spec = importlib.util.spec_from_file_location("check_statements", ROOT / "scripts/check_statements.py")
assert _spec is not None and _spec.loader is not None
statements = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(statements)

DOI = "10.5281/zenodo.123456"
COPIED = ("CITATION.cff", "HISTORY.md", "README.md", "docs/index.md", "LICENSE", "pyproject.toml", "uv.lock")


def git(root: Path, *args: str) -> str:
    command = ["git", "-c", "user.name=t", "-c", "user.email=t@example.org", "-c", "commit.gpgsign=false", *args]
    env = {**os.environ, "GIT_COMMITTER_DATE": "2027-01-02T12:00:00+00:00"}
    return subprocess.run(command, cwd=root, env=env, check=True, capture_output=True, text=True).stdout


def edit(root: Path, name: str, old: str, new: str) -> None:
    text = (root / name).read_text(encoding="utf-8")
    assert old in text, (name, old)
    (root / name).write_text(text.replace(old, new), encoding="utf-8")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """The compared files as a trial, whatever version the repository is preparing."""
    for name in list(os.environ):
        if name.startswith("GIT_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    root = tmp_path / "repo"
    (root / "docs").mkdir(parents=True)
    for name in COPIED:
        (root / name).write_bytes((ROOT / name).read_bytes())
    (root / "CITATION.cff").write_text(
        f"cff-version: 1.2.0\nmessage: {statements.TRIAL_MESSAGE}\nversion: 0.2.0rc1\n"
        "date-released: 2027-01-01\nlicense: AGPL-3.0-or-later\n",
        encoding="utf-8",
    )
    (root / "HISTORY.md").write_text("# Changelog\n\n## 0.2.0rc1 - 2027-01-01\n", encoding="utf-8")
    for page in statements.PAGES:
        text = statements.IDENTIFIER.sub("", (root / page).read_text(encoding="utf-8"))
        (root / page).write_text(text, encoding="utf-8")
    monkeypatch.setattr(statements, "ROOT", root)
    # `pip-licenses` and `check-jsonschema` belong to the extra `check`; the real run uses them.
    licences = dict.fromkeys(statements.locked_libraries((root / "uv.lock").read_text(encoding="utf-8")), "MIT")
    monkeypatch.setattr(statements, "installed_licences", lambda: licences)
    monkeypatch.setattr(statements, "form_problems", lambda citation: [])
    return root


def release(root: Path) -> None:
    """Turn the trial into the release 0.2.0, with its identifier everywhere."""
    edit(root, "CITATION.cff", statements.TRIAL_MESSAGE, "Please cite it.")
    edit(root, "CITATION.cff", "version: 0.2.0rc1", f"version: 0.2.0\ndoi: {DOI}")
    edit(root, "HISTORY.md", "0.2.0rc1", "0.2.0")
    for page in statements.PAGES:
        with (root / page).open("a", encoding="utf-8") as file:
            file.write(f"\nhttps://doi.org/{DOI}\n")


def packages(root: Path, folder: Path, version: str, licence: str = "AGPL-3.0-or-later", **description: str) -> Path:
    """A wheel and a source file that hold only their metadata."""
    folder.mkdir(exist_ok=True)
    readme = (root / "README.md").read_text(encoding="utf-8")
    texts = {
        label: f"Version: {version}\nLicense-Expression: {licence}\n\n{description.get(label, readme)}".encode()
        for label in ("wheel", "source")
    }
    with zipfile.ZipFile(folder / f"hydro_fetch-{version}-py3-none-any.whl", "w") as wheel:
        wheel.writestr(f"hydro_fetch-{version}.dist-info/METADATA", texts["wheel"])
    with tarfile.open(folder / f"hydro_fetch-{version}.tar.gz", "w:gz") as source:
        member = tarfile.TarInfo(f"hydro_fetch-{version}/PKG-INFO")
        member.size = len(texts["source"])
        source.addfile(member, io.BytesIO(texts["source"]))
    return folder


def refused(capsys, *arguments: str) -> list[str]:
    status = statements.main(list(arguments))
    lines = capsys.readouterr().out.splitlines()
    assert status == (1 if lines else 0)
    return lines


@pytest.mark.parametrize(
    ("name", "old", "new", "statement"),
    [
        ("CITATION.cff", "version: 0.2.0rc1", "version: 0.2.0rc2", "version"),
        ("HISTORY.md", "0.2.0rc1", "0.2.0rc2", "version"),
        ("CITATION.cff", "date-released: 2027-01-01", "date-released: 2026-01-01", "date"),
        ("HISTORY.md", "2027-01-01", "2026-01-01", "date"),
        ("LICENSE", "AFFERO ", "", "licence"),
        ("pyproject.toml", 'license = "AGPL-3.0-or-later"', 'license = "MIT"', "licence"),
        ("CITATION.cff", "license: AGPL-3.0-or-later", "license: MIT", "licence"),
        ("README.md", "AGPL-3.0-or-later", "MIT", "licence"),
        ("docs/index.md", "AGPL-3.0-or-later", "MIT", "licence"),
        ("README.md", "# Hydro Fetch", f"# Hydro Fetch {DOI}", "identifier"),
        ("docs/index.md", "# Hydro Fetch", f"# Hydro Fetch {DOI}", "identifier"),
        ("CITATION.cff", "version: 0.2.0rc1", f"version: 0.2.0rc1\ndoi: {DOI}", "identifier"),
        ("CITATION.cff", statements.TRIAL_MESSAGE, "Please cite it.", "trial"),
        ("README.md", "published under the MIT licence", "published", "0.1.0"),
    ],
)
def test_one_changed_statement_is_refused(repo, capsys, name, old, new, statement):
    assert refused(capsys) == []
    edit(repo, name, old, new)
    lines = refused(capsys)
    assert lines and all(line.startswith(f"{statement}: ") for line in lines)


def test_a_locked_library_under_a_licence_that_is_not_listed_is_refused(repo, capsys, monkeypatch):
    licences = statements.installed_licences() | {"numpy": "BSD-3-Clause AND SSPL-1.0"}
    monkeypatch.setattr(statements, "installed_licences", lambda: licences)
    assert refused(capsys) == [
        "licences of libraries: numpy has a licence that is not listed: BSD-3-Clause AND SSPL-1.0"
    ]


def test_a_trial_may_state_the_identifier_of_the_software(repo, capsys):
    edit(repo, "README.md", "# Hydro Fetch", f"# Hydro Fetch {statements.SOFTWARE_IDENTIFIER}")
    assert refused(capsys) == []


def test_a_release_without_its_identifier_is_refused_and_a_trial_is_not(repo, tmp_path, capsys):
    assert refused(capsys, "--files", str(packages(repo, tmp_path / "trial", "0.2.0rc1"))) == []
    release(repo)
    good = packages(repo, tmp_path / "good", "0.2.0")
    assert refused(capsys, "--files", str(good)) == []
    for label in ("wheel", "source"):
        lacking = packages(repo, tmp_path / label, "0.2.0", **{label: "no identifier"})
        assert refused(capsys, "--files", str(lacking)) == ["identifier: missing"]
    for name in ("CITATION.cff", *statements.PAGES):
        text = (repo / name).read_text(encoding="utf-8")
        text = text.replace(f"doi: {DOI}\n", "").replace(f"https://doi.org/{DOI}\n", "")
        (repo / name).write_text(text, encoding="utf-8")
    assert refused(capsys) == ["identifier: missing"]


def test_the_tag_alone_needs_no_package_file(repo, capsys):
    git(repo, "init", "-q")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "trial")
    git(repo, "tag", "-a", "-m", "trial", "v0.2.0rc1")
    git(repo, "tag", "v0.2.0")
    assert refused(capsys, "--tag", "v0.2.0rc1") == []
    lines = refused(capsys, "--tag", "v0.2.0")
    assert [line.partition(":")[0] for line in lines] == ["version", "trial"]
    edit(repo, "CITATION.cff", "2027-01-01", "2027-01-03")
    edit(repo, "HISTORY.md", "2027-01-01", "2027-01-03")
    assert refused(capsys, "--tag", "v0.2.0rc1") == ["date: 2027-01-03 is after 2027-01-02, the day of the tag"]
    assert statements.main(["--tag", "v9.9.9"]) == 2


def test_the_text_inside_both_package_files_is_compared(repo, tmp_path, capsys):
    git(repo, "init", "-q")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "trial")
    git(repo, "tag", "v0.2.0rc1")
    wrong = packages(repo, tmp_path / "wrong", "0.2.0rc2", licence="MIT", wheel=DOI)
    lines = refused(capsys, "--tag", "v0.2.0rc1", "--files", str(wrong))
    found = [line.partition(":")[0] for line in lines]
    assert found == ["version", "version", "licence", "licence", "identifier"]
    # Without a tag, and as a release, the number of a built package is not compared.
    assert not any(line.startswith("version") for line in refused(capsys, "--files", str(wrong)))
    for folder in (tmp_path / "absent", tmp_path):
        assert statements.main(["--files", str(folder)]) == 2
    next(wrong.glob("*.tar.gz")).unlink()
    assert statements.main(["--files", str(wrong)]) == 2


def test_an_earlier_commit_is_judged_as_a_release(repo, capsys):
    git(repo, "init", "-q")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "trial")
    release(repo)
    git(repo, "commit", "-q", "-a", "-m", "release")
    assert refused(capsys, "--as-release") == []
    assert "identifier: missing" in refused(capsys, "--as-release", "--rev", "HEAD^")
