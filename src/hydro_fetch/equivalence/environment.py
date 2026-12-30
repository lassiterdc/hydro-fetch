"""The locked environments the equivalence tests run in, and the settings they hold.

``environment create test|old`` builds one environment under ``.equivalence/``
from its lock in ``tests/equivalence/environment/``. ``environment run [--old]
-- ARGS`` starts that environment's Python with the process settings, building
the environment first when it is missing or its lock has changed.

The identity of an environment is four facts: lock digest, Python version,
machine type, settings digest. :func:`compare` reports every difference between
the running interpreter's installed packages, Python, machine and process
settings and the lock and ``settings.toml``, so a caller can fail with VOID and
name them.

Standard library only, so the module runs in either environment.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ENVIRONMENT_DIR = ROOT / "tests" / "equivalence" / "environment"
SETTINGS_PATH = ENVIRONMENT_DIR / "settings.toml"
LOCK_PATHS = {
    "test": ENVIRONMENT_DIR / "lock.txt",
    "old": ENVIRONMENT_DIR / "old-lock.txt",
}
BUILD_ROOT = ROOT / ".equivalence"
NAMES = ("test", "old")
ENVIRONMENT_VARIABLE = "HYDRO_FETCH_EQUIVALENCE_ENVIRONMENT"

_HEADER_RE = re.compile(r"^#\s*(python|machine):\s*(\S+)\s*$")
_PIN_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)")

CALCULATION_KEYS = ("xarray", "dask")
XARRAY_KEYS = ("use_flox", "use_bottleneck", "use_numbagg")
DASK_KEYS = ("scheduler",)
THREAD_VARIABLES = (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
    "NUMBA_NUM_THREADS",
    "BLOSC_NTHREADS",
    "GDAL_NUM_THREADS",
)
REQUIRED_PROCESS = (
    *THREAD_VARIABLES,
    "TZ",
    "PYTHONTZPATH",
    "PYTHONHASHSEED",
    "NPY_DISABLE_CPU_FEATURES",
    "OPENBLAS_CORETYPE",
    "NUMBA_CPU_NAME",
)

_READ_INSTALLED = (
    "import importlib.metadata, json, pathlib, sys\n"
    "source = pathlib.Path(sys.argv[1]).resolve()\n"
    "found = {}\n"
    "for distribution in importlib.metadata.distributions():\n"
    "    name = distribution.metadata['Name']\n"
    "    metadata = pathlib.Path(distribution.locate_file('')).resolve()\n"
    "    bundled = metadata.parts[-2:] == ('setuptools', '_vendor')\n"
    "    if name is not None and not bundled and not metadata.is_relative_to(source):\n"
    "        found.setdefault(name, distribution.version)\n"
    "print(json.dumps(found))\n"
)


class DefinitionError(ValueError):
    """A lock or settings file lacks a fact the environment needs."""


def canonical_name(name: str) -> str:
    """A package name with its case and separators folded (PEP 503)."""
    return re.sub(r"[-_.]+", "-", name).lower()


@dataclass(frozen=True)
class Lock:
    """One parsed lock: its digest, its target Python and machine, and its pins."""

    path: Path
    digest: str
    python: str
    machine: str
    pins: Mapping[str, str]


@dataclass(frozen=True)
class Settings:
    """The parsed ``settings.toml``: its digest, calculation settings and process settings.

    ``calculation`` holds one mapping per library: ``xarray`` (for
    ``xarray.set_options`` and ``xarray.get_options``) and ``dask`` (for
    ``dask.config.set`` and ``dask.config.get``). ``omitted`` names, per
    environment, the calculation settings that environment does not take.
    """

    path: Path
    digest: str
    calculation: Mapping[str, Mapping[str, object]]
    process: Mapping[str, str]
    omitted: Mapping[str, tuple[str, ...]]

    def calculation_for(self, name: str) -> dict[str, dict[str, object]]:
        """The calculation tables that apply to the named environment, as ``settings.toml`` declares."""
        omitted = set(self.omitted.get(name, ()))
        return {
            group: {key: value for key, value in values.items() if f"{group}.{key}" not in omitted}
            for group, values in self.calculation.items()
        }


@dataclass(frozen=True)
class Identity:
    """The four facts that identify an environment."""

    lock_digest: str
    python_version: str
    machine: str
    settings_digest: str

    def as_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass(frozen=True)
class Mismatch:
    """One difference between the running environment and its lock and settings."""

    fact: str
    expected: str
    actual: str

    def __str__(self) -> str:
        return f"{self.fact}: expected {self.expected}, found {self.actual}"


def lock_path(name: str) -> Path:
    """The lock file of the named environment."""
    if name not in LOCK_PATHS:
        raise DefinitionError(f"unknown environment {name!r}; choose one of {', '.join(NAMES)}")
    return LOCK_PATHS[name]


def environment_path(name: str) -> Path:
    """Where the named environment is built, under ``.equivalence/``."""
    return BUILD_ROOT / name


def state_path(name: str) -> Path:
    """Where the lock digest of the last build of the named environment is kept."""
    return BUILD_ROOT / f"{name}.json"


def current_name() -> str:
    """The environment this process was started in by ``environment run``, test by default."""
    name = os.environ.get(ENVIRONMENT_VARIABLE, "test")
    return name if name in LOCK_PATHS else "test"


def read_lock(path: str | Path) -> Lock:
    """Parse a lock file written by uv.

    The header carries the two facts the lock pins beyond its packages:
    ``# python: <version>`` and ``# machine: <type>``.
    """
    lock_file = Path(path)
    raw = lock_file.read_bytes()
    python: str | None = None
    machine: str | None = None
    pins: dict[str, str] = {}
    for line in raw.decode("utf-8").splitlines():
        header = _HEADER_RE.match(line)
        if header:
            key, value = header.groups()
            if key == "python":
                python = value
            else:
                machine = value
            continue
        pin = _PIN_RE.match(line)
        if pin:
            pins[canonical_name(pin.group(1))] = pin.group(2)
    if python is None or machine is None:
        raise DefinitionError(f"{lock_file} must carry '# python: <version>' and '# machine: <type>'")
    if not pins:
        raise DefinitionError(f"{lock_file} pins no package")
    return Lock(
        path=lock_file,
        digest=hashlib.sha256(raw).hexdigest(),
        python=python,
        machine=machine,
        pins=pins,
    )


def read_settings(path: str | Path | None = None) -> Settings:
    """Parse ``settings.toml`` and require every recorded setting it must hold."""
    settings_file = SETTINGS_PATH if path is None else Path(path)
    raw = settings_file.read_bytes()
    data = tomllib.loads(raw.decode("utf-8"))
    calculation = data.get("calculation")
    process = data.get("process")
    if not isinstance(calculation, dict) or not isinstance(process, dict):
        raise DefinitionError(f"{settings_file} must hold [calculation] and [process] tables")
    for group in CALCULATION_KEYS:
        if not isinstance(calculation.get(group), dict):
            raise DefinitionError(f"{settings_file} lacks the [calculation.{group}] table")
    for key in XARRAY_KEYS:
        if not isinstance(calculation["xarray"].get(key), bool):
            raise DefinitionError(f"{settings_file} [calculation.xarray] {key} must be true or false")
    for key in DASK_KEYS:
        if not isinstance(calculation["dask"].get(key), str):
            raise DefinitionError(f"{settings_file} [calculation.dask] {key} must be a string")
    for key in REQUIRED_PROCESS:
        if key not in process:
            raise DefinitionError(f"{settings_file} [process] lacks {key}")
    for key, value in process.items():
        if not isinstance(value, str):
            raise DefinitionError(f"{settings_file} [process] {key} must be a string")
    recorded = {f"{group}.{key}" for group in CALCULATION_KEYS for key in calculation[group]}
    environments = data.get("environment", {})
    if not isinstance(environments, dict):
        raise DefinitionError(f"{settings_file} [environment] must be a table")
    omitted: dict[str, tuple[str, ...]] = {}
    for name, table in environments.items():
        if not isinstance(table, dict):
            raise DefinitionError(f"{settings_file} [environment.{name}] must be a table")
        entries = table.get("omit_calculation", [])
        if not isinstance(entries, list) or not all(isinstance(entry, str) for entry in entries):
            raise DefinitionError(f"{settings_file} [environment.{name}] omit_calculation must be a list of names")
        unknown = sorted(set(entries) - recorded)
        if unknown:
            raise DefinitionError(f"{settings_file} [environment.{name}] omits unknown calculation settings {unknown}")
        omitted[str(name)] = tuple(entries)
    return Settings(
        path=settings_file,
        digest=hashlib.sha256(raw).hexdigest(),
        calculation={group: dict(values) for group, values in calculation.items()},
        process=dict(process),
        omitted=omitted,
    )


def identity(name: str | None = None) -> Identity:
    """The four facts identifying the running interpreter against the named lock and settings."""
    chosen = current_name() if name is None else name
    lock = read_lock(lock_path(chosen))
    settings = read_settings()
    return Identity(
        lock_digest=lock.digest,
        python_version=platform.python_version(),
        machine=platform.machine(),
        settings_digest=settings.digest,
    )


def _in_project_source(distribution: importlib.metadata.Distribution, source: Path) -> bool:
    """Whether a distribution's metadata sits under ``source``, as an editable install's does.

    ``environment run`` puts ``ROOT/src`` on ``PYTHONPATH``, so the project's own
    source metadata is discovered there. It is what is under test, not a package
    the lock installs.
    """
    return Path(str(distribution.locate_file(""))).resolve().is_relative_to(source)


def installed_packages() -> dict[str, str]:
    """Versions of the distributions installed in the running interpreter.

    The first distribution on ``sys.path`` wins, as it does for an import.
    Metadata under ``ROOT/src`` is the project's own source and is left out.
    """
    source = (ROOT / "src").resolve()
    packages: dict[str, str] = {}
    for distribution in importlib.metadata.distributions():
        name = distribution.metadata["Name"]
        bundled = Path(str(distribution.locate_file(""))).parts[-2:] == ("setuptools", "_vendor")
        if name is not None and not bundled and not _in_project_source(distribution, source):
            packages.setdefault(canonical_name(name), distribution.version)
    return packages


def compare_packages(lock: Lock, packages: Mapping[str, str]) -> list[Mismatch]:
    """Every pinned package whose installed version differs, is missing, or is unlisted."""
    found: list[Mismatch] = []
    normalized = {canonical_name(name): version for name, version in packages.items()}
    for name in sorted(lock.pins):
        expected = lock.pins[name]
        actual = normalized.get(name)
        if actual is None:
            found.append(Mismatch(f"package {name}", expected, "absent"))
        elif actual != expected:
            found.append(Mismatch(f"package {name}", expected, actual))
    for name in sorted(set(normalized) - set(lock.pins)):
        found.append(Mismatch(f"unlisted package {name}", "absent", normalized[name]))
    return found


def compare_process(settings: Settings, environ: Mapping[str, str]) -> list[Mismatch]:
    """Every recorded process setting the environment does not hold."""
    found: list[Mismatch] = []
    for key in sorted(settings.process):
        expected = settings.process[key]
        actual = environ.get(key)
        if actual != expected:
            found.append(Mismatch(f"process setting {key}", expected, "unset" if actual is None else actual))
    return found


def compare_calculation(
    settings: Settings,
    observed: Mapping[str, Mapping[str, object]],
    name: str | None = None,
) -> list[Mismatch]:
    """Every recorded calculation setting that did not read back as recorded.

    ``observed`` maps each library (``xarray``, ``dask``) to what the running
    process read back for it. With ``name``, the settings that apply to that
    environment are compared (:meth:`Settings.calculation_for`).
    """
    expected_tables = settings.calculation if name is None else settings.calculation_for(name)
    found: list[Mismatch] = []
    for group in sorted(expected_tables):
        recorded = expected_tables[group]
        read_back = observed.get(group, {})
        for key in sorted(recorded):
            expected = recorded[key]
            fact = f"calculation setting {group}.{key}"
            if key not in read_back:
                found.append(Mismatch(fact, repr(expected), "unset"))
            elif read_back[key] != expected:
                found.append(Mismatch(fact, repr(expected), repr(read_back[key])))
    return found


def compare(
    name: str | None = None,
    *,
    lock: Lock | None = None,
    settings: Settings | None = None,
    packages: Mapping[str, str] | None = None,
    python_version: str | None = None,
    machine: str | None = None,
    environ: Mapping[str, str] | None = None,
    calculation: Mapping[str, Mapping[str, object]] | None = None,
) -> list[Mismatch]:
    """Every difference between the running environment and its lock and settings.

    An empty list means the running one is the locked one. Each argument a
    caller supplies replaces what ``compare`` would observe, so a caller can
    name a changed package, Python version, machine type or process setting
    without touching the running one.
    """
    chosen = current_name() if name is None else name
    lock = read_lock(lock_path(chosen)) if lock is None else lock
    settings = read_settings() if settings is None else settings
    packages = installed_packages() if packages is None else packages
    python_version = platform.python_version() if python_version is None else python_version
    machine = platform.machine() if machine is None else machine
    environ = os.environ if environ is None else environ
    found = compare_packages(lock, packages)
    if python_version != lock.python:
        found.append(Mismatch("python version", lock.python, python_version))
    if machine != lock.machine:
        found.append(Mismatch("machine type", lock.machine, machine))
    found.extend(compare_process(settings, environ))
    if calculation is not None:
        found.extend(compare_calculation(settings, calculation, chosen))
    return found


def _uv() -> str:
    found = shutil.which("uv")
    if found is None:
        raise DefinitionError("uv is needed to build an environment, and it is not on PATH")
    return found


def _uv_command(arguments: Sequence[str]) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(list(arguments), capture_output=True, text=True)
    if completed.returncode != 0:
        raise DefinitionError(
            f"{' '.join(arguments)} failed with exit {completed.returncode}:\n{completed.stderr.strip()}"
        )
    return completed


def _python_version(python: Path) -> str:
    output = subprocess.run(
        [str(python), "-c", "import platform; print(platform.python_version())"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return output.strip()


def _installed_in(python: Path) -> dict[str, str]:
    output = subprocess.run(
        [str(python), "-c", _READ_INSTALLED, str(ROOT / "src")],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    found: dict[str, str] = {}
    for name, version in json.loads(output).items():
        found.setdefault(canonical_name(name), version)
    return found


def _venv_python(name: str) -> Path:
    return environment_path(name) / "bin" / "python"


def _read_state(name: str) -> dict[str, str] | None:
    try:
        data = json.loads(state_path(name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def needs_build(name: str) -> bool:
    """Whether the named environment is missing or its lock has changed since its last build."""
    if not _venv_python(name).exists():
        return True
    state = _read_state(name)
    if state is None:
        return True
    lock = read_lock(lock_path(name))
    return (
        state.get("lock_digest") != lock.digest
        or state.get("python_version") != lock.python
        or state.get("machine") != lock.machine
    )


def create(name: str) -> Path:
    """Build the named environment under ``.equivalence/`` from its lock."""
    lock = read_lock(lock_path(name))
    machine = platform.machine()
    if machine != lock.machine:
        raise DefinitionError(f"{lock.path} is for machine type {lock.machine}, not {machine}")
    uv = _uv()
    destination = environment_path(name)
    BUILD_ROOT.mkdir(parents=True, exist_ok=True)
    # A rebuild that stops after `uv venv --clear` must not leave the earlier
    # build's record standing, or the half-built environment counts as built.
    state_path(name).unlink(missing_ok=True)
    _uv_command([uv, "venv", "--python", lock.python, "--clear", str(destination)])
    _uv_command([uv, "pip", "sync", "--require-hashes", "--python", str(_venv_python(name)), str(lock.path)])
    built_python = _python_version(_venv_python(name))
    if built_python != lock.python:
        raise DefinitionError(f"built Python {built_python} for {name}, but {lock.path} requires {lock.python}")
    found = compare_packages(lock, _installed_in(_venv_python(name)))
    if found:
        raise DefinitionError("built environment does not match its lock: " + "; ".join(str(m) for m in found))
    state = {"lock_digest": lock.digest, "python_version": built_python, "machine": machine}
    state_path(name).write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return destination


def ensure(name: str) -> Path:
    """Build the named environment when it is missing or its lock has changed."""
    if needs_build(name):
        return create(name)
    return environment_path(name)


def process_environment(
    name: str,
    *,
    settings: Settings | None = None,
    base: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """The environment for ``run``: the caller's, with the process settings applied."""
    settings = read_settings() if settings is None else settings
    destination = environment_path(name)
    environment = dict(os.environ if base is None else base)
    environment.update(settings.process)
    path_entries = [str(destination / "bin")]
    path_entries += [entry for entry in environment.get("PATH", "").split(os.pathsep) if entry]
    environment["PATH"] = os.pathsep.join(path_entries)
    pythonpath = [str(ROOT / "src")]
    pythonpath += [
        entry for entry in environment.get("PYTHONPATH", "").split(os.pathsep) if entry and entry != pythonpath[0]
    ]
    environment["PYTHONPATH"] = os.pathsep.join(pythonpath)
    environment["VIRTUAL_ENV"] = str(destination)
    environment[ENVIRONMENT_VARIABLE] = name
    return environment


def run(name: str, args: Sequence[str], *, cwd: str | Path | None = None) -> int:
    """Ensure the named environment is built and start its Python with ``args``."""
    if not args:
        raise DefinitionError("run needs a command after --")
    ensure(name)
    completed = subprocess.run(
        [str(_venv_python(name)), *args],
        env=process_environment(name),
        cwd=None if cwd is None else str(cwd),
    )
    return completed.returncode


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m hydro_fetch.equivalence.environment",
        description="The locked environments of the equivalence tests.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    create_parser = commands.add_parser("create", help="build one environment from its lock")
    create_parser.add_argument("name", choices=NAMES)

    run_parser = commands.add_parser("run", help="run a command in one environment")
    run_parser.add_argument("--old", action="store_true", help="use the old environment")
    run_parser.add_argument("args", nargs=argparse.REMAINDER, help="the command, after --")

    parsed = parser.parse_args(argv)
    if parsed.command == "create":
        destination = create(parsed.name)
        print(f"built {parsed.name} environment at {destination}")
        return 0
    name = "old" if parsed.old else "test"
    args = list(parsed.args)
    if args and args[0] == "--":
        args = args[1:]
    if not args:
        parser.error("run needs a command after --")
    return run(name, args)


if __name__ == "__main__":
    sys.exit(main())
