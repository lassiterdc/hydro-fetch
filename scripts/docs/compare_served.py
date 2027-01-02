#!/usr/bin/env python3
"""Compare what a host serves with the folder that was put there.

    compare_served.py RESULT --address URL [--output FILE]
    compare_served.py RESULT --address URL --forwarded OLD_ADDRESS

`RESULT` is a folder that `versions.py` wrote: `site/`, `files.json` and `contents.json`. Every
listed file is fetched and compared; then every old address, every address of `versions.json` and
every link into an older release has to lead to a page, and two addresses that must not exist have
to be absent. With `--forwarded`, only the old addresses below `OLD_ADDRESS` are followed, and each
has to end at the page that the leading page below `--address` leads to.

`--output` writes `{"findings": [...], "failures": [...]}`: a finding is a listed file that is not
served as listed, with its address, the kind (`altered` or `missing`) and the digest of what was
served. A host gives no list of what it serves, so a file that is additionally there is not seen.

It needs only Python. Status 0 means all is as listed, 1 that it is not.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import sys
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, unquote, urldefrag, urljoin, urlsplit, urlunsplit

ABSENT = ("no-such-version/", "dev/no-such-page/")


class CompareError(Exception):
    """Why no comparison can be made."""


def listing(site: Path) -> dict[str, dict]:
    """Every file of a folder with its SHA-256 and size, as `files.json` holds it."""
    files = {}
    for path in sorted(site.rglob("*")):
        if path.is_file():
            with path.open("rb") as file:
                digest = hashlib.file_digest(file, "sha256").hexdigest()
            files[path.relative_to(site).as_posix()] = {"sha256": digest, "size": path.stat().st_size}
    return files


def read_json(path: Path) -> dict | list:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise CompareError(f"{path}: {error}") from error


def differences(folder: Path, listed: dict) -> list[str]:
    """How the files of `folder` differ from the list; nothing if they are the listed ones."""
    found = listing(folder)
    return (
        [f"{name}: the file is absent" for name in sorted(listed.keys() - found.keys())]
        + [f"{name}: the file is not in the list" for name in sorted(found.keys() - listed.keys())]
        + [
            f"{name}: the file is altered"
            for name in sorted(listed.keys() & found.keys())
            if listed[name] != found[name]
        ]
    )


def with_slash(address: str) -> str:
    return address if address.endswith("/") else f"{address}/"


def address_of(base: str, name: str) -> str:
    """The address of a listed file; a host serves an `index.html` at its folder."""
    if name == "index.html" or name.endswith("/index.html"):
        name = name.removesuffix("index.html")
    return with_slash(base) + quote(name)


def fetch(address: str, tries: int = 3, pause: float = 1.0) -> tuple[int, bytes, str]:
    """The status, body and final address of `address`, asked past every cache."""
    parts = urlsplit(address)
    nocache = f"nocache={uuid.uuid4().hex}"
    asked = urlunsplit(parts._replace(query=f"{parts.query}&{nocache}" if parts.query else nocache))
    # Some hosts refuse the name that `urllib` gives itself.
    headers = {"Cache-Control": "no-cache", "Pragma": "no-cache", "User-Agent": "hydro-fetch-docs"}
    for attempt in range(1, tries + 1):
        try:
            with urllib.request.urlopen(urllib.request.Request(asked, headers=headers), timeout=30) as response:
                return response.status, response.read(), response.url
        except urllib.error.HTTPError as error:
            if error.code < 500 or attempt == tries:
                return error.code, b"", error.url
        except (OSError, http.client.HTTPException) as error:  # no answer, or a broken one
            if attempt == tries:
                raise CompareError(f"{address}: {error}") from error
        time.sleep(pause)
    raise AssertionError("the last attempt returns or raises")


class _Page(HTMLParser):
    """The links of a page, and where it leads the reader on to."""

    def __init__(self, body: bytes) -> None:
        super().__init__()
        self.links: list[str] = []
        self.refresh: str | None = None
        self.feed(body.decode("utf-8", errors="replace"))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = dict(attrs)
        if tag == "a" and given.get("href"):
            self.links.append(given["href"])
        if tag == "meta" and (given.get("http-equiv") or "").lower() == "refresh":
            _, mark, target = (given.get("content") or "").partition("url=")
            self.refresh = target.strip() if mark else None


def follow(address: str) -> tuple[int, str]:
    """The status of the page that a reader of `address` ends at, and its address."""
    for _ in range(10):
        status, body, final = fetch(address)
        plain = urldefrag(urlunsplit(urlsplit(final)._replace(query="")))[0]
        if status != 200 or (target := _Page(body).refresh) is None:
            return status, plain
        address = urljoin(plain, target)
    return 310, address  # more leading pages than any real chain has


def links_into_releases(site: Path, releases: set[str]) -> set[str]:
    """The targets, below the root, of links that lead from a page into another release."""
    found = set()
    root = "http://folder.invalid/"
    for page in site.rglob("*.html"):
        name = page.relative_to(site).as_posix()
        for link in _Page(page.read_bytes()).links:
            target = urlsplit(urljoin(root + quote(name), link))
            if target.netloc != "folder.invalid":
                continue
            wanted = unquote(target.path).lstrip("/")
            version = wanted.partition("/")[0]
            if version in releases and version != name.partition("/")[0]:
                found.add(wanted)
    return found


def _finding(base: str, name: str, digest: str) -> tuple[dict | None, str | None]:
    try:
        status, body, _ = fetch(address_of(base, name))
    except CompareError as error:
        return None, str(error)
    if status == 404:
        return {"address": name, "kind": "missing", "served": None}, None
    if status != 200:
        return None, f"{name}: the host answered {status}"
    served = hashlib.sha256(body).hexdigest()
    return (None if served == digest else {"address": name, "kind": "altered", "served": served}), None


def _leads_to_a_page(address: str, base: str) -> str | None:
    try:
        status, final = follow(address)
    except CompareError as error:
        return str(error)
    if status != 200:
        return f"{address}: ends at {final} with {status}"
    if not final.startswith(base):
        return f"{address}: leads away from {base}, to {final}"
    return None


def compare(result: Path, address: str) -> dict:
    """The findings and failures of what `address` serves against the folder of `result`."""
    base, site = with_slash(address), result / "site"
    listed = read_json(result / "files.json")
    with ThreadPoolExecutor(max_workers=8) as pool:
        compared = list(pool.map(lambda item: _finding(base, item[0], item[1]["sha256"]), listed.items()))
    findings = [finding for finding, _ in compared if finding]
    failures = [failure for _, failure in compared if failure]
    versions = read_json(site / "versions.json")
    releases = {entry["version"] for entry in versions if entry["version"] != "dev"}
    wanted = [f"{base}en/latest/{quote(old)}" for old in read_json(result / "contents.json")["moved"]]
    wanted += [base + entry["url"].lstrip("/") for entry in versions]
    wanted += [address_of(base, name) for name in sorted(links_into_releases(site, releases))]
    failures += [failure for failure in (_leads_to_a_page(entry, base) for entry in wanted) if failure]
    for name in ABSENT:
        try:
            status = fetch(base + name)[0]
        except CompareError as error:
            failures.append(str(error))
        else:
            if status != 404:
                failures.append(f"{base + name}: must not exist, and the host answered {status}")
    return {"findings": findings, "failures": failures}


def forwarded(old_base: str, address: str, olds: list[str]) -> list[str]:
    """Each old address below `old_base` has to end where its leading page below `address` does."""
    base, problems = with_slash(address), []
    for old in olds:
        source = with_slash(old_base) + quote(old)
        try:
            status, expected = follow(f"{base}en/latest/{quote(old)}")
            if status != 200:
                problems.append(f"{base}en/latest/{old}: ends at {expected} with {status}")
                continue
            status, final = follow(source)
        except CompareError as error:
            problems.append(str(error))
            continue
        if status != 200 or final != expected:
            problems.append(f"{source}: ends at {final} with {status}, not at {expected}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("result", type=Path, help="the folder that versions.py wrote")
    parser.add_argument("--address", required=True, help="where the host serves the folder")
    parser.add_argument("--forwarded", metavar="OLD_ADDRESS", help="only follow the old addresses from there")
    parser.add_argument("--output", type=Path, help="write the findings and failures here, as JSON")
    given = parser.parse_args(argv)
    try:
        if given.forwarded:
            olds = list(read_json(given.result / "contents.json")["moved"])
            report = {"findings": [], "failures": forwarded(given.forwarded, given.address, olds)}
        else:
            report = compare(given.result, given.address)
        if given.output:
            given.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    except (CompareError, OSError) as error:
        print(f"compare_served: {error}", file=sys.stderr)
        return 1
    for finding in report["findings"]:
        print(f"{finding['kind']}: {finding['address']}")
    for failure in report["failures"]:
        print(failure)
    if report["findings"] or report["failures"]:
        print("compare_served: what is served is not the folder", file=sys.stderr)
        return 1
    print(f"{given.address}: as listed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
