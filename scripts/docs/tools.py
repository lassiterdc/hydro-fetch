#!/usr/bin/env python3
"""Fetch and run the locked programs of `tools.yaml`.

    tools.py NAME [ARGUMENT ...]

A release file is fetched once into `build/tools/`. A file with another checksum, and a platform
without a row, fail.
"""

from __future__ import annotations

import hashlib
import platform
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
TABLE = Path(__file__).with_name("tools.yaml")
CACHE = ROOT / "build" / "tools"
MACHINES = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "arm64", "arm64": "arm64"}


class ToolError(Exception):
    """Why a program cannot be run."""


def platform_name() -> str:
    machine = platform.machine().lower()
    return f"{platform.system().lower()}-{MACHINES.get(machine, machine)}"


def _write_atomically(target: Path, data: bytes, mode: int = 0o644) -> None:
    with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".tmp", delete=False) as part:
        part.write(data)
    Path(part.name).chmod(mode)
    Path(part.name).replace(target)


def _member(archive: Path, name: str) -> bytes:
    """The content of the one file called `name` in a release file."""
    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as packed:
            found = [item for item in packed.namelist() if Path(item).name == name]
            if len(found) == 1:
                return packed.read(found[0])
    else:
        with tarfile.open(archive) as packed:
            found = [item for item in packed.getmembers() if item.isfile() and Path(item.name).name == name]
            if len(found) == 1:
                content = packed.extractfile(found[0])
                assert content is not None, "a file member has content"
                return content.read()
    raise ToolError(f"{archive.name}: does not hold one file `{name}`")


def program(name: str, table: Path = TABLE, cache: Path = CACHE) -> Path:
    """The path of the program `name` at its locked version, fetched if it is not there yet."""
    row = yaml.safe_load(table.read_text(encoding="utf-8")).get(name)
    if row is None:
        raise ToolError(f"{table.name} has no program `{name}`")
    here = platform_name()
    release = row["platforms"].get(here)
    if release is None:
        raise ToolError(f"{table.name} has no row of `{name}` for the platform {here}")
    folder = cache / f"{name}-{row['version']}-{here}"
    folder.mkdir(parents=True, exist_ok=True)
    archive = folder / release["url"].rsplit("/", 1)[1]
    if not archive.is_file():
        with urllib.request.urlopen(release["url"], timeout=300) as response:
            _write_atomically(archive, response.read())
    found = hashlib.sha256(archive.read_bytes()).hexdigest()
    if found != release["sha256"]:
        archive.unlink()
        raise ToolError(f"{archive.name}: the checksum is {found}, and {table.name} names {release['sha256']}")
    binary = f"{name}.exe" if here.startswith("windows") else name
    _write_atomically(folder / binary, _member(archive, binary), 0o755)
    return folder / binary


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if not arguments:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        path = program(arguments[0])
    except ToolError as reason:
        print(reason, file=sys.stderr)
        return 1
    return subprocess.run([path, *arguments[1:]]).returncode


if __name__ == "__main__":
    sys.exit(main())
