#!/usr/bin/env python3
"""Put all versions of the site side by side in one folder, and build nothing.

    versions.py --dev DIR --output OUT [--releases DIR]
    versions.py --trial DIR --output OUT

A `DIR` of one version is what `build.py` leaves: `site/`, `files.json`, `record.json` and
`contents.json`. Each release carries it as `documentation-{version}.tar.gz`, attached on GitHub;
`--releases` is a folder of these files, and without it they are fetched with `gh`. A folder that
differs from its `files.json` is refused. `--trial` makes two releases and the development copy of
one checked folder and adds a picture, for the trial of a host.

`OUT/site` gets `/{version}/`, `/dev/`, `versions.json`, the table `/versions/`, the leading pages
`/` and `/en/latest/…`, and `deployment.json`; `OUT/files.json` lists every file of it and
`OUT/contents.json` the old addresses. A trial release (`rc`) is listed and never the newest.

Status 0 means the folder is written; 1 that it is refused.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import zlib
from pathlib import Path
from urllib.parse import quote

import compare_served
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from release import is_trial  # noqa: E402

HOST_FILE = ROOT / "docs" / "host.yaml"
ATTACHED = re.compile(r"documentation-(\d+\.\d+\.\d+(?:rc\d+)?)\.tar\.gz")
TRIAL_VERSIONS = ("0.0.1", "0.0.2")
TRIAL_PICTURE = "trial-map.png"


class VersionsError(Exception):
    """Why the folder is refused."""


def order(version: str) -> tuple[int, ...]:
    """What sorts versions: a trial `rc` comes before its release."""
    numbers, _, trial = version.partition("rc")
    return (*map(int, numbers.split(".")), 0 if trial else 1, int(trial or 0))


def newest(versions: list[str]) -> str | None:
    """The newest release; a trial is never it."""
    return max((version for version in versions if not is_trial(version)), key=order, default=None)


def checked(folder: Path) -> Path:
    """The folder of one version, once its site is seen to be the listed one."""
    listed = compare_served.read_json(folder / "files.json")
    if problems := compare_served.differences(folder / "site", listed):
        raise VersionsError(f"{folder}: the folder differs from its files.json\n" + "\n".join(problems))
    return folder


def _leading_page(target: str) -> str:
    """A small page that leads on, by an address relative to itself so that no host is bound."""
    shown = html.escape(target, quote=True)
    return (
        '<!doctype html>\n<html lang="en">\n<meta charset="utf-8">\n<title>Hydro Fetch</title>\n'
        f'<meta http-equiv="refresh" content="0; url={shown}">\n'
        f'<p><a href="{shown}">The documentation is here.</a></p>\n</html>\n'
    )


def _table(records: dict[str, dict]) -> str:
    columns = ("version", "commit", "python", "lock_digest", "site_program")
    heads = "".join(f"<th>{name}</th>" for name in ("Version", "Commit", "Python", "Lock file", "Site program"))
    rows = "".join(
        f'<tr><td><a href="../{quote(version)}/">{html.escape(version)}</a></td>'
        + "".join(f"<td>{html.escape(str(record.get(name)))}</td>" for name in columns[1:])
        + "</tr>\n"
        for version, record in records.items()
    )
    return (
        '<!doctype html>\n<html lang="en">\n<meta charset="utf-8">\n<title>Versions of Hydro Fetch</title>\n'
        f"<h1>Versions</h1>\n<table>\n<tr>{heads}</tr>\n{rows}</table>\n</html>\n"
    )


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def picture() -> bytes:
    """A small PNG, which stands in the trial for a map."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = b"".join(b"\x00" + bytes((x * 16 + y) % 256 for x in range(16)) for y in range(16))
    header = struct.pack(">IIBBBBB", 16, 16, 8, 0, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def fingerprint(files: dict) -> str:
    """One value over the list of all files of the folder."""
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def assemble(dev: Path, releases: dict[str, Path], output: Path, extra: dict[str, bytes] | None = None) -> dict:
    """Write the folder of all versions into `output`; return its list of files."""
    folders = {"dev": checked(dev)} | {name: checked(releases[name]) for name in sorted(releases, key=order)[::-1]}
    shutil.rmtree(output, ignore_errors=True)
    site = output / "site"
    for name, folder in folders.items():
        shutil.copytree(folder / "site", site / name)
    latest = newest(list(releases))
    target = latest or "dev"
    entries = [{"version": name, "name": name, "url": f"/{name}/", "preferred": name == latest} for name in folders]
    _write(site / "versions.json", json.dumps(entries, indent=2) + "\n")
    records = {name: compare_served.read_json(folder / "record.json") for name, folder in folders.items()}
    _write(site / "versions" / "index.html", _table(records))
    moved = compare_served.read_json(folders[target] / "contents.json")["moved"]
    _write(site / "index.html", _leading_page(f"{target}/"))
    for old, new in ({"": ""} | moved).items():
        page = site / "en" / "latest" / old / "index.html"
        up = "../" * len(page.parent.relative_to(site).parts)
        _write(page, _leading_page(f"{up}{target}/{new}"))
    for name, content in (extra or {}).items():
        (site / name).write_bytes(content)
    _write(site / "deployment.json", json.dumps({"fingerprint": fingerprint(compare_served.listing(site))}) + "\n")
    files = compare_served.listing(site)
    _write(output / "files.json", json.dumps(files, indent=2) + "\n")
    _write(output / "contents.json", json.dumps({"moved": {"": ""} | moved}, indent=2) + "\n")
    return files


def size_report(files: dict, limits: dict) -> tuple[list[str], list[str]]:
    """The number and size of the files; what is past half of a limit, and past nine tenths of it."""
    sizes = [entry["size"] for entry in files.values()]
    notes = [f"{len(sizes)} files, {sum(sizes)} bytes, the largest {max(sizes, default=0)} bytes"]
    refused = []
    for label, found, limit in (
        ("number of files", len(sizes), limits["files"]),
        ("size of the largest file", max(sizes, default=0), limits["file_bytes"]),
    ):
        if found * 10 >= limit * 9:
            refused.append(f"the {label} is {found}, nine tenths or more of the limit of {limit}")
        elif found * 2 >= limit:
            notes.append(f"note: the {label} is {found}, half or more of the limit of {limit}")
    return notes, refused


def _gh(*arguments: str) -> str:
    done = subprocess.run(["gh", *arguments], cwd=ROOT, capture_output=True, text=True)
    if done.returncode:
        raise VersionsError(f"`gh {' '.join(arguments)}` failed:\n{done.stderr}".rstrip())
    return done.stdout


def fetch_releases(target: Path) -> None:
    """Download the attached documentation of every release that has one."""
    query = (
        ".[] | select(.draft | not) | .tag_name as $tag | .assets[] "
        '| select(.name | startswith("documentation-")) | [$tag, .name] | @tsv'
    )
    for line in _gh("api", "--paginate", "repos/{owner}/{repo}/releases", "--jq", query).splitlines():
        tag, name = line.split("\t")
        if name != f"documentation-{tag.removeprefix('v')}.tar.gz":
            raise VersionsError(f"the release {tag} carries {name}, which is not its documentation")
        _gh("release", "download", tag, "--pattern", name, "--dir", str(target))


def unpack(attached: Path, target: Path) -> dict[str, Path]:
    """The folder of each release, unpacked from the files attached to the releases."""
    found = {}
    for archive in sorted(attached.glob("documentation-*.tar.gz")):
        if not (match := ATTACHED.fullmatch(archive.name)):
            raise VersionsError(f"{archive.name}: the name holds no version")
        folder = target / match[1]
        with tarfile.open(archive) as packed:
            packed.extractall(folder, filter="data")
        found[match[1]] = folder
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--dev", type=Path, help="the built development copy")
    source.add_argument("--trial", type=Path, help="one checked folder to try a host with")
    parser.add_argument("--releases", type=Path, help="the attached files of the releases; fetched without it")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--host-file", type=Path, default=HOST_FILE)
    given = parser.parse_args(argv)
    try:
        limits = yaml.safe_load(given.host_file.read_text(encoding="utf-8"))["limits"]
        with tempfile.TemporaryDirectory(prefix="hydro-fetch-versions-") as scratch:
            if given.trial:
                releases = dict.fromkeys(TRIAL_VERSIONS, given.trial)
                files = assemble(given.trial, releases, given.output, {TRIAL_PICTURE: picture()})
            else:
                attached = given.releases
                if attached is None:
                    attached = Path(scratch) / "attached"
                    attached.mkdir()
                    fetch_releases(attached)
                files = assemble(given.dev, unpack(attached, Path(scratch) / "releases"), given.output)
        notes, refused = size_report(files, limits)
        print("\n".join(notes))
        if refused:
            shutil.rmtree(given.output, ignore_errors=True)
            raise VersionsError("\n".join(refused))
    except (VersionsError, compare_served.CompareError, OSError, tarfile.TarError, yaml.YAMLError) as error:
        print(f"versions: {error}", file=sys.stderr)
        return 1
    print(f"the folder of all versions is in {given.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
