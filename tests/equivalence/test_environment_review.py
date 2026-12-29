"""Reviewer's tests of the locked-environment module."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from hydro_fetch.equivalence import environment as env


def test_installed_version_is_the_one_an_import_gets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A package shadowing the locked one earlier on sys.path is the version that runs, so it is the one reported."""
    for folder, version in (("first", "1.0"), ("second", "2.0")):
        info = tmp_path / folder / f"shadowed_probe-{version}.dist-info"
        info.mkdir(parents=True)
        (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: shadowed-probe\nVersion: {version}\n")
    monkeypatch.setattr(sys, "path", [str(tmp_path / "first"), str(tmp_path / "second"), *sys.path])

    assert env.installed_packages()["shadowed-probe"] == "1.0"


def test_a_failed_rebuild_is_built_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A rebuild that stops after `uv venv --clear` must not leave the earlier build's record standing."""
    lock_file = tmp_path / "lock.txt"
    lock_file.write_text(f"# python: 3.13.5\n# machine: {env.platform.machine()}\nnumpy==2.5.5\n")
    monkeypatch.setattr(env, "LOCK_PATHS", {"test": lock_file, "old": lock_file})
    monkeypatch.setattr(env, "BUILD_ROOT", tmp_path / ".equivalence")
    python = env.environment_path("test") / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("")
    monkeypatch.setattr(env, "_python_version", lambda _: "3.13.5")
    monkeypatch.setattr(env, "_installed_in", lambda _: {"numpy": "2.5.5"})
    monkeypatch.setattr(env, "_uv", lambda: "uv")
    monkeypatch.setattr(env, "_uv_command", lambda arguments: None)
    env.create("test")
    assert not env.needs_build("test")

    def fail_on_sync(arguments):
        if "sync" in arguments:
            raise env.DefinitionError("sync failed")

    monkeypatch.setattr(env, "_uv_command", fail_on_sync)
    with pytest.raises(env.DefinitionError):
        env.create("test")

    assert env.needs_build("test")


def test_instruction_set_cap_reaches_numba():
    """numbagg compiles through numba, which targets the host CPU unless NUMBA_CPU_NAME says otherwise."""
    assert env.read_settings().process.get("NUMBA_CPU_NAME") in {"haswell", "x86-64-v3"}


def test_old_environment_accepts_the_recorded_calculation_settings():
    """`Settings.calculation_for(name)` is what a test applies in that environment, so the old xarray must take it."""
    if env.needs_build("old"):
        pytest.skip("the old environment is not built")
    program = (
        "import xarray\n"
        "from hydro_fetch.equivalence import environment as env\n"
        "xarray.set_options(**env.read_settings().calculation_for('old')['xarray'])\n"
    )
    completed = subprocess.run(
        [str(env.environment_path("old") / "bin" / "python"), "-c", program],
        env=env.process_environment("old"),
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr


def test_old_requirements_state_the_shapely_version_the_lock_holds():
    """geopandas 0.9.0 needs shapely 1.x; unstated, a fresh resolve of old-requirements.in takes 2.x."""
    requirements = (env.ENVIRONMENT_DIR / "old-requirements.in").read_text().split()
    assert f"shapely=={env.read_lock(env.lock_path('old')).pins['shapely']}" in requirements


def test_the_projects_own_source_metadata_is_not_an_unlisted_package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """`environment run` puts ROOT/src on PYTHONPATH, where an editable install leaves hydro_fetch.egg-info."""
    info = tmp_path / "src" / "hydro_fetch.egg-info"
    info.mkdir(parents=True)
    (info / "PKG-INFO").write_text("Metadata-Version: 2.1\nName: hydro-fetch\nVersion: 0.1.0\n")
    monkeypatch.setattr(env, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "path", [str(tmp_path / "src")])

    assert "unlisted package hydro-fetch" not in [mismatch.fact for mismatch in env.compare("test")]


def test_the_build_probe_leaves_out_only_the_projects_own_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """`create` checks the built environment with the caller's PYTHONPATH=src still set."""
    info = tmp_path / "src" / "source_tree_probe.egg-info"
    info.mkdir(parents=True)
    (info / "PKG-INFO").write_text("Metadata-Version: 2.1\nName: source-tree-probe\nVersion: 0.1.0\n")
    monkeypatch.setattr(env, "ROOT", tmp_path)
    monkeypatch.setenv("PYTHONPATH", str(tmp_path / "src"))

    found = env._installed_in(Path(sys.executable))

    assert "source-tree-probe" not in found
    assert "pytest" in found
