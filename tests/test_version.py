"""The version number comes from git for an installed copy and is `unknown` otherwise."""

from __future__ import annotations

import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

import pytest

from hydro_fetch.product import record
from hydro_fetch.product.result import load_result_form

ROOT = Path(__file__).resolve().parents[1]
PRINT_VERSION = "import sys; sys.path[:0] = sys.argv[1:]; import hydro_fetch; print(hydro_fetch.__version__)"


def _run(*args: str | Path, cwd: Path) -> str:
    completed = subprocess.run([str(a) for a in args], cwd=cwd, check=False, capture_output=True, text=True)
    assert completed.returncode == 0, completed.stderr
    return completed.stdout.strip()


def _source_copy(repo: Path) -> Path:
    """Copy what a build of the package needs, with the package cut down to its top module."""
    (repo / "src/hydro_fetch").mkdir(parents=True)
    for name in ("pyproject.toml", "MANIFEST.in", "README.md", "LICENSE", "src/hydro_fetch/__init__.py"):
        shutil.copy2(ROOT / name, repo / name)
    (repo / ".gitignore").write_text("*.egg-info/\n__pycache__/\n.venv/\n", encoding="utf-8")
    return repo


def test_each_commit_and_tag_gives_its_own_version(tmp_path):
    repo = _source_copy(tmp_path / "repo")
    git = ("git", "-c", "user.name=Tests", "-c", "user.email=tests@example.invalid", "-c", "commit.gpgsign=false")
    hooks = f"core.hooksPath={tmp_path / 'no-hooks'}"
    _run(*git, "init", "-q", cwd=repo)
    _run(*git, "add", "-A", cwd=repo)
    _run("uv", "venv", "-q", "--python", sys.executable, ".venv", cwd=repo)
    python = repo / ".venv/bin/python"
    # The build tools of this environment, so that a test run downloads nothing. A path line in
    # a .pth file does not run the other .pth files there, so its installed package stays unseen.
    purelib = Path(_run(python, "-c", "import sysconfig; print(sysconfig.get_path('purelib'))", cwd=repo))
    (purelib / "build-tools.pth").write_text(sysconfig.get_path("purelib") + "\n", encoding="utf-8")
    install = ("uv", "pip", "install", "-q", "--python", python, "--no-deps", "--no-build-isolation", "-e", ".")

    def commit_and_install() -> tuple[str, str]:
        _run(*git, "-c", hooks, "commit", "-q", "--allow-empty", "-m", "state", cwd=repo)
        _run(*install, cwd=repo)
        head = _run("git", "rev-parse", "HEAD", cwd=repo)
        return _run(python, "-c", PRINT_VERSION, cwd=tmp_path), head

    first, first_head = commit_and_install()
    second, second_head = commit_and_install()
    assert first != second
    assert f"+g{first_head[:7]}" in first
    assert f"+g{second_head[:7]}" in second
    _run(*git, "tag", "v1.2.3", cwd=repo)
    _run(*install, cwd=repo)
    assert _run(python, "-c", PRINT_VERSION, cwd=tmp_path) == "1.2.3"


def test_code_beside_the_notes_of_a_build_is_not_installed(tmp_path):
    repo = _source_copy(tmp_path / "repo")
    notes = repo / "src/hydro_fetch.egg-info"
    notes.mkdir()
    (notes / "PKG-INFO").write_text("Metadata-Version: 2.4\nName: hydro-fetch\nVersion: 9.9.9\n", encoding="utf-8")
    # -S leaves out site-packages, where this environment has its own installation.
    assert _run(sys.executable, "-S", "-c", PRINT_VERSION, repo / "src", cwd=tmp_path) == "unknown"


@pytest.mark.parametrize(
    "build",
    [
        lambda: record.build_record(
            "a.nc", fields=_core_fields(), inputs=[record.ParentRecord(Path("parent.nc"), "0" * 64)]
        ),
        lambda: record.build_result_record("a.nc", fields=_result_fields(), products=[], form=load_result_form()),
    ],
    ids=["product", "result"],
)
def test_no_record_is_built_with_an_unknown_version(monkeypatch, build):
    monkeypatch.setattr(record, "__version__", "unknown")
    with pytest.raises(record.RecordError, match="not installed"):
        build()


def _core_fields() -> dict[str, str]:
    stated = set(record.PRODUCT_DERIVED_FIELDS)
    return {name: '""' for name in record.load_profile().fields_in("core") if name not in stated}


def _result_fields() -> dict[str, str]:
    stated = {*record.DERIVED_FIELDS, "products"}
    return {
        name: '""'
        for name, field in load_result_form().fields.items()
        if field.group == "core" and field.determinism == "deterministic" and name not in stated
    }
