"""scripts/build_image.py: which commits it refuses, and what it leaves when a build breaks off.

`uv` and Docker are stood in for; `git` is real and works on a small repository made here.
"""

from __future__ import annotations

import hashlib
import importlib.util
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("build_image", ROOT / "scripts" / "build_image.py")
build_image = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_image)


def git(folder: Path, *args: str) -> str:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.org", "-c", "commit.gpgsign=false")
    done = subprocess.run(["git", *identity, *args], cwd=folder, check=True, capture_output=True, text=True)
    return done.stdout.strip()


@pytest.fixture
def commits(tmp_path, monkeypatch) -> dict[str, str]:
    """A repository with one commit without the recipe and one with it."""
    repository = tmp_path / "repository"
    repository.mkdir()
    git(repository, "init", "--quiet")
    found = {}
    for label, path in (("bare", "uv.lock"), ("recipe", "container/Dockerfile")):
        (repository / path).parent.mkdir(exist_ok=True)
        (repository / path).write_text("FROM scratch\n")
        git(repository, "add", path)
        git(repository, "commit", "--quiet", "--no-verify", "-m", label)
        found[label] = git(repository, "rev-parse", "HEAD")
    monkeypatch.setattr(build_image, "ROOT", repository)
    return found


def stand_in(monkeypatch, breaks_at: str | None = None) -> None:
    """Replace `uv` and `docker`; the step `breaks_at` leaves half of its work and fails."""
    real = build_image.run

    def run(*command):
        parts = [str(part) for part in command]
        if parts[0] == "git":
            return real(*parts)
        step = " ".join(parts[:2])
        if step == "uv build":
            context = Path(parts[parts.index("--out-dir") + 1])
            context.mkdir()
            (context / "hydro_fetch-1.2.3-py3-none-any.whl").write_bytes(b"wheel")
        elif step == "docker run":
            work = Path(parts[parts.index("--volume") + 1].removesuffix(":/work"))
            (work / Path(parts[-2]).name).write_bytes(b"image")
        if step == breaks_at:
            raise build_image.BuildError(f"{step} broke off")
        return ""

    monkeypatch.setattr(build_image, "run", run)


@pytest.mark.parametrize(("commit", "reason"), [("0" * 40, "no such commit"), ("bare", "has no recipe")])
def test_a_commit_that_cannot_be_built_is_refused(commits, monkeypatch, tmp_path, capsys, commit, reason):
    stand_in(monkeypatch)
    output = tmp_path / "output"
    assert build_image.main(["--commit", commits.get(commit, commit), "--output", str(output)]) == 1
    assert reason in capsys.readouterr().err
    assert not output.exists()


def test_the_finished_file_and_its_digest_are_left(commits, monkeypatch, tmp_path, capsys):
    stand_in(monkeypatch)
    output = tmp_path / "output"
    assert build_image.main(["--commit", commits["recipe"], "--output", str(output)]) == 0
    name, digest = "hydro-fetch-1.2.3.sif", hashlib.sha256(b"image").hexdigest()
    assert sorted(path.name for path in output.iterdir()) == [name, f"{name}.sha256"]
    assert (output / f"{name}.sha256").read_text() == f"{digest}  {name}\n"
    assert f"sha256: {digest}" in capsys.readouterr().out


@pytest.mark.parametrize("step", ["uv build", "uv export", "docker build", "docker save", "docker run"])
def test_a_build_that_breaks_off_leaves_no_image_file(commits, monkeypatch, tmp_path, step):
    stand_in(monkeypatch, breaks_at=step)
    output = tmp_path / "output"
    assert build_image.main(["--commit", commits["recipe"], "--output", str(output)]) == 1
    assert list(output.iterdir()) == []
