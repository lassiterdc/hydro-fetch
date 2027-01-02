#!/usr/bin/env python3
"""Hold the stored files to their list, and compare them with the files at their sources.

    stored.py check [--folder DIR]
    stored.py compare [--folder DIR]

The folder holds files of the real sources under their names there, and `files.yaml`, which gives
each its dataset, address, version, terms, size and SHA-256.

`check` holds the folder and the list to each other. `compare` fetches each file of the list again
and reports a difference in bytes and in form; an outage is warned of and passes.

Status 0 means that nothing is refused, 1 that something is.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

FOLDER = Path(__file__).resolve().parent / "stored"
LIST = "files.yaml"
FACTS = ("file", "dataset", "address", "version", "terms", "size", "sha256")


def check(folder: Path) -> list[str]:
    """Return one line for each thing that is refused."""
    try:
        rows = yaml.safe_load((folder / LIST).read_text(encoding="utf-8"))["files"]
    except (OSError, yaml.YAMLError, KeyError, TypeError) as error:
        return [f"{LIST}: cannot be read: {error}"]
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        return [f"{LIST}: `files` is not a list of rows"]
    there = {path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file()} - {LIST}
    refused = []
    listed = set()
    for number, row in enumerate(rows, start=1):
        name = row.get("file")
        where = name or f"row {number}"
        lacking = [fact for fact in FACTS if row.get(fact) in (None, "")]
        if lacking:
            refused.append(f"{where}: the row lacks {', '.join(lacking)}")
        if not name:
            continue
        if name in listed:
            refused.append(f"{where}: the file has two rows")
        listed.add(name)
        if name not in there:
            refused.append(f"{where}: the row has no file")
            continue
        data = (folder / name).read_bytes()
        changed = (("size", len(data)), ("sha256", hashlib.sha256(data).hexdigest()))
        refused += [
            f"{where}: the file is changed: its {fact} is {value}, not {row[fact]}"
            for fact, value in changed
            if fact not in lacking and row.get(fact) != value
        ]
    refused += [f"{name}: the file has no row" for name in sorted(there - listed)]
    return refused


def compare(folder: Path, sources: Callable[[str], Any] | None = None) -> list:
    """Fetch each stored file again and return one `watch_sources.Look` for each.

    `sources` gives the source of a dataset; without it, that of its adapter.
    """
    # Only this command needs the package.
    import watch_sources

    from hydro_fetch.acquisition.source import adapter_for
    from hydro_fetch.product.options import load_registry

    sources = sources or (lambda dataset: adapter_for(dataset).make_source())
    looks = []
    for row in yaml.safe_load((folder / LIST).read_text(encoding="utf-8"))["files"]:
        name, dataset = row["file"], row["dataset"]
        source = watch_sources.Noting(sources(dataset))
        try:
            with tempfile.TemporaryDirectory(prefix="hydro-fetch-compare-") as scratch:
                listed = next((item for item in source.list(name) if item.name == name), None)
                if listed is None:
                    looks.append(watch_sources.Look(name, "broken", "the source does not hold the file"))
                    continue
                there = watch_sources.fetch(source, listed, Path(scratch)).read_bytes()
        except Exception as error:  # one file that fails does not hide the others
            looks.append(watch_sources.Look(name, source.state_of([str(error)]), str(error)))
            continue
        here = (folder / name).read_bytes()
        if there == here:
            looks.append(watch_sources.Look(name, "sound", "the file at the source is the stored one"))
            continue
        try:
            watch_sources.grib_form(there, name, load_registry().datasets[dataset].grid)
            form = "its form is the expected one"
        except watch_sources.LookError as error:
            form = f"its form differs: {error}"
        bytes_there = f"{len(there)} bytes, SHA-256 {hashlib.sha256(there).hexdigest()}"
        bytes_here = f"{len(here)} bytes, SHA-256 {hashlib.sha256(here).hexdigest()}"
        looks.append(
            watch_sources.Look(
                name, "broken", f"the file at the source has {bytes_there}, the stored one {bytes_here}; {form}"
            )
        )
    return looks


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("command", choices=("check", "compare"))
    parser.add_argument("--folder", type=Path, default=FOLDER, metavar="DIR")
    args = parser.parse_args(argv)
    if args.command == "compare":
        import watch_sources

        return watch_sources.report(compare(args.folder))
    refused = check(args.folder)
    for line in refused:
        print(line, file=sys.stderr)
    return 1 if refused else 0


if __name__ == "__main__":
    sys.exit(main())
