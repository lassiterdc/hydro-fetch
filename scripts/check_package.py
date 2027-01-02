#!/usr/bin/env python3
"""Build the two package files and try them as a user would get them.

The contents of both files are compared with the list of kinds of files, and the imports of the
packaged modules with the declared libraries. Then both are installed on the oldest and the newest
supported Python with the locked versions, and the wheel once more on the oldest Python with the
oldest versions. In each environment `use_package.py` runs outside the checkout.

Without an option the pair is built in a temporary folder. `--output DIR` keeps the pair that
passed, with `SHA256SUMS`, in DIR. `--files DIR` tries a finished pair and builds nothing.

Status 0 means the pair passed. 1 means it did not, or could not be tried.
"""

from __future__ import annotations

import argparse
import ast
import email
import hashlib
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
USE_PACKAGE = ROOT / "scripts" / "use_package.py"

# The kinds of files: (state, where a released file belongs, pattern of the path in the repository).
# The first pattern that matches names the kind; a file that matches none is not allowed.
# "both": wheel and source file. "source": source file. "own": added by the build tool to either.
# "beside": released on the release page and in the archive, in neither package file.
# A private file cannot be told by its name, so it is one that matches no pattern.
KINDS = (
    ("kept out", None, r"src/hydro_fetch/equivalence/.*"),
    ("released", "both", r"src/hydro_fetch/(.*/)?[^/]+\.py"),
    ("released", "both", r"src/hydro_fetch/product/(profile|options|result)\.yaml"),
    ("released", "both", r"src/hydro_fetch/normalization/sources/[^/]+\.yaml"),
    ("released", "source", r"LICENSE|README\.md|pyproject\.toml|MANIFEST\.in"),
    ("released", "own", r"PKG-INFO|setup\.cfg|(src/)?[^/]+\.egg-info/.*|[^/]+\.dist-info/.*"),
    ("released", "beside", r"uv\.lock|CITATION\.cff"),
    ("kept out", None, r"tests/.*|_old_code_to_refactor/.*|THIRD_PARTY_NOTICES\.md"),
    ("kept out", None, r"openwiki/.*|docs/.*|.*\.md"),
    ("kept out", None, r"(scripts|container|styles|\.github|\.githooks)/.*|\.[^/]+|value_statements\.yaml"),
)
DATA_FILES = (
    *(f"src/hydro_fetch/product/{name}.yaml" for name in ("profile", "options", "result")),
    *(path.relative_to(ROOT).as_posix() for path in (ROOT / "src/hydro_fetch/normalization/sources").glob("*.yaml")),
)
SOURCE_FILES = ("LICENSE", "README.md", "pyproject.toml", "MANIFEST.in")
# Import names that differ from the name of their library.
LIBRARY_OF_IMPORT = {"yaml": "pyyaml"}


class CheckError(Exception):
    pass


def run(*command: str | Path, cwd: Path = ROOT) -> None:
    done = subprocess.run([str(part) for part in command], cwd=cwd, capture_output=True, text=True)
    if done.returncode:
        raise CheckError(f"{' '.join(map(str, command))}\n{done.stdout}{done.stderr}".rstrip())


def build(folder: Path, *options: str) -> None:
    run("uv", "build", "--quiet", *options, "--out-dir", folder, ROOT)


def pair(folder: Path) -> tuple[Path, Path]:
    """The one wheel and the one source file in `folder`."""
    found = []
    for pattern in ("*.whl", "*.tar.gz"):
        files = sorted(folder.glob(pattern))
        if len(files) != 1:
            raise CheckError(f"{folder}: {len(files)} files {pattern}, one is needed")
        found.append(files[0])
    return found[0], found[1]


def wheel_files(wheel: Path) -> dict[str, bytes]:
    """The files of a wheel under their paths in the repository."""
    with zipfile.ZipFile(wheel) as archive:
        return {
            f"src/{name}" if name.startswith("hydro_fetch/") else name: archive.read(name)
            for name in archive.namelist()
            if not name.endswith("/")
        }


def source_files(source: Path) -> set[str]:
    """The paths of a source file below its top folder."""
    with tarfile.open(source) as archive:
        return {member.name.partition("/")[2] for member in archive.getmembers() if not member.isdir()}


def modules_of_checkout() -> set[str]:
    found = (path.relative_to(ROOT).as_posix() for path in (ROOT / "src/hydro_fetch").rglob("*.py"))
    return {path for path in found if not path.startswith("src/hydro_fetch/equivalence/")}


def kind_problems(label: str, names: set[str], allowed: tuple[str, ...]) -> list[str]:
    problems = []
    for name in sorted(names):
        state, where = next(
            ((state, where) for state, where, pattern in KINDS if re.fullmatch(pattern, name)), (None, None)
        )
        if state is None:
            problems.append(f"{label}: {name}: of no listed kind")
        elif where not in allowed:
            reason = "kept out of the package" if state == "kept out" else "does not belong in this file"
            problems.append(f"{label}: {name}: {reason}")
    return problems


def missing_problems(label: str, names: set[str], required: set[str]) -> list[str]:
    if not any(name.startswith("src/hydro_fetch/") and name.endswith(".py") for name in names):
        return [f"{label}: the package is empty"]
    return [f"{label}: {name}: missing" for name in sorted(required - names)]


def library_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def import_problems(files: dict[str, bytes], declared: set[str]) -> list[str]:
    """Every library a packaged module imports has to be declared."""
    problems = []
    for name, content in sorted(files.items()):
        if not name.endswith(".py"):
            continue
        for node in ast.walk(ast.parse(content, name)):
            if isinstance(node, ast.Import):
                imported = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                imported = [node.module]
            else:
                continue
            for module in imported:
                top = module.partition(".")[0]
                if top == "hydro_fetch" or top in sys.stdlib_module_names:
                    continue
                if library_name(LIBRARY_OF_IMPORT.get(top, top)) not in declared:
                    problems.append(f"{name}: imports {top}, which is not a declared library")
    return problems


def content_problems(wheel: Path, source: Path) -> list[str]:
    files, sources = wheel_files(wheel), source_files(source)
    metadata_name = next((name for name in files if name.endswith(".dist-info/METADATA")), None)
    if metadata_name is None:
        raise CheckError(f"{wheel.name}: holds no METADATA")
    metadata = email.message_from_bytes(files[metadata_name])
    declared = {
        library_name(re.match(r"[A-Za-z0-9._-]+", requirement)[0])
        for requirement in metadata.get_all("Requires-Dist", [])
        if "extra ==" not in requirement
    }
    required = modules_of_checkout() | set(DATA_FILES)
    licence = metadata_name.replace("METADATA", "licenses/LICENSE")
    problems = [
        *kind_problems("wheel", set(files), ("both", "own")),
        *kind_problems("source file", sources, ("both", "source", "own")),
        *missing_problems("wheel", set(files), required | {licence}),
        *missing_problems("source file", sources, required | set(SOURCE_FILES)),
        *import_problems(files, declared),
    ]
    if not metadata.get_payload().strip():
        problems.append("wheel: holds no description")
    return problems


def python_versions(project: dict) -> list[str]:
    """The oldest and the newest Python version the classifiers name."""
    pattern = re.compile(r"Programming Language :: Python :: (3\.\d+)")
    found = [match[1] for line in project.get("classifiers", []) if (match := pattern.fullmatch(line))]
    if not found:
        raise CheckError("pyproject.toml: no classifier names a Python version")
    found.sort(key=lambda version: int(version.partition(".")[2]))
    return [found[0], found[-1]]


def try_pair(wheel: Path, source: Path, work: Path) -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    oldest, newest = python_versions(project)
    locked, lowest = work / "locked.txt", work / "oldest.txt"
    run("uv", "export", "--quiet", "--locked", "--no-dev", "--no-emit-project", "--no-hashes", "--output-file", locked)
    # Only the libraries the package declares are held at their oldest version, not what they need.
    run(
        "uv", "pip", "compile", "--quiet", "--resolution", "lowest-direct", "--python-version", oldest,
        "--output-file", lowest, ROOT / "pyproject.toml",
    )  # fmt: skip
    trials = [(file, python, locked) for python in (oldest, newest) for file in (wheel, source)]
    trials.append((wheel, oldest, lowest))
    for number, (file, python, versions) in enumerate(trials):
        label = f"{file.name} on Python {python} with the {'locked' if versions == locked else 'oldest'} versions"
        folder = work / str(number)
        folder.mkdir()
        interpreter = folder / "env/bin/python"
        try:
            run("uv", "venv", "--quiet", "--python", python, folder / "env", cwd=folder)
            run("uv", "pip", "install", "--quiet", "--python", interpreter, "--constraint", versions, file, cwd=folder)
            run(interpreter, "-I", USE_PACKAGE, cwd=folder)
        except CheckError as error:
            raise CheckError(f"{label}:\n{error}") from error
        print(f"passed: {label}", flush=True)


def keep(files: tuple[Path, Path], output: Path) -> None:
    """Put the pair and its checksums into `output`, in place of an earlier pair."""
    output.mkdir(parents=True, exist_ok=True)
    for pattern in ("hydro_fetch-*.whl", "hydro_fetch-*.tar.gz"):
        for earlier in output.glob(pattern):
            earlier.unlink()
    sums = []
    for file in files:
        shutil.copyfile(file, output / file.name)
        sums.append(f"{hashlib.sha256(file.read_bytes()).hexdigest()}  {file.name}\n")
    (output / "SHA256SUMS").write_text("".join(sums), encoding="utf-8")


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    where = parser.add_mutually_exclusive_group()
    where.add_argument("--output", type=Path, metavar="DIR", help="keep the pair and its checksums in DIR")
    where.add_argument("--files", type=Path, metavar="DIR", help="try the pair in DIR and build nothing")
    options = parser.parse_args(arguments)
    try:
        with tempfile.TemporaryDirectory(prefix="hydro-fetch-package-") as scratch:
            work = Path(scratch)
            if options.files is None:
                build(work / "dist")
                folder = work / "dist"
            else:
                folder = options.files.resolve()
            files = pair(folder)
            if problems := content_problems(*files):
                raise CheckError("\n".join(problems))
            try_pair(*files, work)
            if options.output is not None:
                keep(files, options.output)
    except CheckError as error:
        print(f"package check failed:\n{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
