"""Tests of the locked-environment module over its committed files and made-up ones."""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

from hydro_fetch.equivalence import environment as env

LOCK_TEXT = """\
# python: 3.13.5
# machine: x86_64
numpy==2.5.5 \\
    --hash=sha256:aa
Typing_Extensions==4.3.0 \\
    --hash=sha256:bb
"""


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    lock_file = tmp_path / "lock.txt"
    lock_file.write_text(LOCK_TEXT)
    settings_file = tmp_path / "settings.toml"
    settings_file.write_text(env.SETTINGS_PATH.read_text())
    monkeypatch.setattr(env, "SETTINGS_PATH", settings_file)
    monkeypatch.setattr(env, "LOCK_PATHS", {"test": lock_file, "old": lock_file})
    monkeypatch.setattr(env, "BUILD_ROOT", tmp_path / ".equivalence")
    return lock_file, settings_file


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_committed_files_load():
    test_lock = env.read_lock(env.lock_path("test"))
    assert test_lock.python == "3.13.5"
    assert test_lock.machine == "x86_64"
    assert {"numpy", "xarray", "dask", "pytest", "tzdata"} <= set(test_lock.pins)
    assert env.lock_path("test").read_text().count("--hash=sha256:") >= len(test_lock.pins)

    old_lock = env.read_lock(env.lock_path("old"))
    assert old_lock.python.startswith("3.11")
    assert old_lock.machine == "x86_64"
    assert old_lock.pins["xarray"] == "2022.9.0"
    assert old_lock.pins["numpy"] == "1.23.5"
    assert old_lock.pins["tzdata"] == test_lock.pins["tzdata"]
    assert env.lock_path("old").read_text().count("--hash=sha256:") >= len(old_lock.pins)

    settings = env.read_settings()
    assert settings.calculation["dask"]["scheduler"] == "synchronous"
    assert settings.calculation["xarray"] == {"use_flox": True, "use_bottleneck": True, "use_numbagg": True}
    assert settings.process["TZ"] == "UTC"
    assert settings.process["PYTHONTZPATH"] == ""


def test_read_lock_normalizes_names_and_refuses_missing_facts(tmp_path: Path):
    path = tmp_path / "lock.txt"
    path.write_text(LOCK_TEXT)
    lock = env.read_lock(path)
    assert lock.pins == {"numpy": "2.5.5", "typing-extensions": "4.3.0"}
    assert lock.digest == digest(path)

    path.write_text("numpy==2.5.5\n")
    with pytest.raises(env.DefinitionError):
        env.read_lock(path)
    path.write_text("# python: 3.13.5\n# machine: x86_64\n")
    with pytest.raises(env.DefinitionError):
        env.read_lock(path)


def test_read_settings_refuses_an_incomplete_file(fake):
    _, settings_file = fake
    original = settings_file.read_text()

    settings_file.write_text(original.replace('TZ = "UTC"\n', ""))
    with pytest.raises(env.DefinitionError):
        env.read_settings()

    settings_file.write_text(original.replace('PYTHONTZPATH = ""\n', ""))
    with pytest.raises(env.DefinitionError):
        env.read_settings()

    settings_file.write_text(original.replace('OMP_NUM_THREADS = "1"', "OMP_NUM_THREADS = 1"))
    with pytest.raises(env.DefinitionError):
        env.read_settings()


def test_metadata_bundled_in_setuptools_vendor_is_left_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """setuptools puts its vendored distributions on the search path; they are not packages of the lock."""
    vendor = tmp_path / "setuptools" / "_vendor"
    info = vendor / "vendored_probe-1.0.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: vendored-probe\nVersion: 1.0\n")
    monkeypatch.setattr(sys, "path", [str(vendor), *sys.path])

    assert "vendored-probe" not in env.installed_packages()


def test_changed_packages_are_named(fake):
    lock = env.read_lock(env.lock_path("test"))
    settings = env.read_settings()
    packages = {"numpy": "9.9.9", "requests": "2.0.0"}
    found = env.compare(
        lock=lock,
        settings=settings,
        packages=packages,
        python_version=lock.python,
        machine=lock.machine,
        environ=settings.process,
    )
    assert [m.fact for m in found] == ["package numpy", "package typing-extensions", "unlisted package requests"]
    assert "9.9.9" in str(found[0])
    assert "absent" in str(found[1])


def test_changed_python_and_machine_are_named(fake):
    lock = env.read_lock(env.lock_path("test"))
    settings = env.read_settings()
    found = env.compare(
        lock=lock,
        settings=settings,
        packages=lock.pins,
        python_version="3.11.15",
        machine="aarch64",
        environ=settings.process,
    )
    assert [m.fact for m in found] == ["python version", "machine type"]
    assert "3.11.15" in str(found[0])
    assert "aarch64" in str(found[1])

    assert (
        env.compare(
            lock=lock,
            settings=settings,
            packages=lock.pins,
            python_version=lock.python,
            machine=lock.machine,
            environ=settings.process,
        )
        == []
    )


def test_changed_process_setting_is_named(fake):
    lock = env.read_lock(env.lock_path("test"))
    settings = env.read_settings()
    environ = dict(settings.process, TZ="America/New_York")
    del environ["OMP_NUM_THREADS"]
    found = env.compare(
        lock=lock,
        settings=settings,
        packages=lock.pins,
        python_version=lock.python,
        machine=lock.machine,
        environ=environ,
    )
    assert [m.fact for m in found] == ["process setting OMP_NUM_THREADS", "process setting TZ"]
    assert "unset" in str(found[0])
    assert "America/New_York" in str(found[1])


def test_calculation_setting_that_does_not_read_back_is_named(fake):
    settings = env.read_settings()
    observed = {
        "xarray": dict(settings.calculation["xarray"], use_numbagg=False),
        "dask": dict(settings.calculation["dask"]),
    }
    del observed["xarray"]["use_flox"]
    found = env.compare_calculation(settings, observed)
    assert [m.fact for m in found] == ["calculation setting xarray.use_flox", "calculation setting xarray.use_numbagg"]
    assert env.compare_calculation(settings, settings.calculation) == []


def test_identity_is_four_facts(fake, monkeypatch: pytest.MonkeyPatch):
    lock_file, settings_file = fake
    monkeypatch.setattr(env.platform, "python_version", lambda: "3.13.5")
    monkeypatch.setattr(env.platform, "machine", lambda: "x86_64")
    got = env.identity("test")
    assert got == env.Identity(
        lock_digest=digest(lock_file),
        python_version="3.13.5",
        machine="x86_64",
        settings_digest=digest(settings_file),
    )
    assert set(got.as_dict()) == {"lock_digest", "python_version", "machine", "settings_digest"}

    settings_file.write_text(settings_file.read_text() + "\n# note\n")
    assert env.identity("test").settings_digest != got.settings_digest


def test_process_environment_applies_settings_and_paths(fake):
    settings = env.read_settings()
    got = env.process_environment("old", base={"PATH": "/usr/bin", "PYTHONPATH": "other", "TZ": "America/New_York"})
    assert got["TZ"] == "UTC"
    assert got["OMP_NUM_THREADS"] == "1"
    assert got["OPENBLAS_CORETYPE"] == settings.process["OPENBLAS_CORETYPE"]
    assert str(env.ROOT / "src") == got["PYTHONPATH"].split(os.pathsep)[0]
    assert "other" in got["PYTHONPATH"].split(os.pathsep)
    assert got["VIRTUAL_ENV"] == str(env.environment_path("old"))
    assert got["PATH"].split(os.pathsep)[0] == str(env.environment_path("old") / "bin")
    assert got[env.ENVIRONMENT_VARIABLE] == "old"


def test_needs_build_on_missing_environment_or_changed_lock(fake):
    lock_file, _ = fake
    assert env.needs_build("test")

    venv_python = env.environment_path("test") / "bin" / "python"
    venv_python.parent.mkdir(parents=True)
    venv_python.write_text("")

    def record() -> None:
        state = {"lock_digest": digest(lock_file), "python_version": "3.13.5", "machine": "x86_64"}
        env.state_path("test").write_text(json.dumps(state))

    record()
    assert not env.needs_build("test")

    lock_file.write_text(lock_file.read_text() + "requests==2.0.0\n")
    assert env.needs_build("test")

    record()
    assert not env.needs_build("test")
    venv_python.unlink()
    assert env.needs_build("test")


def test_cli_dispatches_create_and_run(monkeypatch: pytest.MonkeyPatch):
    calls: list[tuple] = []
    monkeypatch.setattr(env, "create", lambda name: calls.append(("create", name)) or Path("/x"))
    monkeypatch.setattr(env, "run", lambda name, args, **kw: calls.append(("run", name, list(args))) or 7)

    assert env.main(["create", "old"]) == 0
    assert env.main(["run", "--", "-m", "pytest", "a.py"]) == 7
    assert env.main(["run", "--old", "--", "-m", "pytest", "b.py"]) == 7
    assert calls == [
        ("create", "old"),
        ("run", "test", ["-m", "pytest", "a.py"]),
        ("run", "old", ["-m", "pytest", "b.py"]),
    ]
