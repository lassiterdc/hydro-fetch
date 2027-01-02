#!/usr/bin/env python3
"""Build the site and look at its links to other sites, over the network, and at the stored lists
of names of other libraries.

Status 0 means every link answered and no stored list has fallen behind, 1 that one did not, that
one has or that the site was refused.
"""

from __future__ import annotations

import subprocess
import sys
import urllib.request

import build
import reference
import tools


def stale_inventories() -> list[str]:
    """The stored lists of names whose library has published another version since."""
    stale = []
    for library, base in reference.INVENTORIES.items():
        # The third line of a list states the version of its library.
        stored = (reference.INVENTORY_FOLDER / f"{library}.inv").read_bytes().split(b"\n", 3)[2]
        try:
            with urllib.request.urlopen(f"{base}objects.inv", timeout=60) as response:
                current = response.read().split(b"\n", 3)[2]
        except OSError as reason:
            stale.append(f"{library}: its list cannot be fetched: {reason}")
            continue
        if current != stored:
            stale.append(f"{library}: the stored list says `{stored.decode()}`, {base}objects.inv `{current.decode()}`")
    return stale


def main() -> int:
    try:
        site = build.build(steps=False)
        lychee = tools.program("lychee")
    except (build.BuildError, tools.ToolError) as reason:
        print(reason, file=sys.stderr)
        return 1
    done = subprocess.run(
        [
            str(lychee),
            "--no-progress",
            "--include-fragments=anchor-only",
            "--index-files",
            "index.html",
            "--root-dir",
            str(site),
            str(site),
        ]
    )
    stale = stale_inventories()
    if stale:
        print("\n".join(stale), file=sys.stderr)
    return 1 if done.returncode or stale else 0


if __name__ == "__main__":
    sys.exit(main())
