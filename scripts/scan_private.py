#!/usr/bin/env python3
"""Look for references into private records, with `gitleaks` and the patterns of `.gitleaks.toml`.

It reads files, file names, commit messages, and the names and messages of branches and tags:

    scan_private.py              the working tree, its branch, the tags on its commit and its new commits
    scan_private.py --hook       what git is about to push, from the lines it gives a pre-push hook
    scan_private.py --daily      every branch and tag as `origin` has it
    scan_private.py --published  the same, with the whole history

Private patterns come from `--private-list FILE` or from the text in `PRIVATE_PATTERNS`; the hook
also takes `private-patterns.toml` from the folder `HYDRO_FETCH_PROJECTS` names. A finding is shown
by its rule and place, never by its text.

Exit 0 = nothing found. 1 = findings. 2 = no scan was made.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SETTINGS = REPO_ROOT / ".gitleaks.toml"

# The daily scan, the hook and the check command pass over the commits up to this one, whose
# findings are recorded elsewhere. Files and names are always scanned whole.
RECORDED_UNTIL = "c6359f6bd31e9d9203418e4b4fa3db6254fd2d0f"

# The release v0.1.0 and `main` as published, which cannot be unpublished. The scan takes
# them and the commits leading to them as seen: the daily scan does not report their files and
# names again, and no form but --published reports their messages. Later commits are scanned whole.
ALREADY_SEEN = ("9e3524c138e08f4af87bcc1a272dcae97208760e", "b83d398d24498228f07fdff62aefdbe4e65a01f6")

VERSION = "8.30.1"
ARCHIVE_SHA256 = {
    "darwin_arm64": "b40ab0ae55c505963e365f271a8d3846efbc170aa17f2607f13df610a9aeb6a5",
    "darwin_x64": "dfe101a4db2255fc85120ac7f3d25e4342c3c20cf749f2c20a18081af1952709",
    "linux_arm64": "e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080",
    "linux_x64": "551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb",
}
FINDINGS_STATUS = 7  # gitleaks ends with 1 on its own errors, so findings get a status of their own

# Names and messages are handed to gitleaks as text, one line for each. The rule for file names
# in the settings is restricted to the path of FILE_NAMES.
FILE_NAMES = "lists/file-names"
REF_NAMES = "lists/ref-names"
MESSAGES = "lists/messages"
# The one line of a commit message that is passed over: the commit tools add it, a fixed word
# pair and a code. Its first letter is bracketed so that the scan does not find itself.
TOOL_LINE = re.compile(r"^[S]eat-Binding: [0-9a-f]{64}\r?$", re.MULTILINE)


class ScanError(Exception):
    """Why no scan could be made."""


def git(root: Path, *args: str, stdin: bytes | None = None, check: bool = True) -> bytes:
    done = subprocess.run(["git", *args], cwd=root, input=stdin, capture_output=True)
    if done.returncode != 0:
        if check:
            raise ScanError(f"git {args[0]} failed: {done.stderr.decode(errors='replace').strip()}")
        return b""
    return done.stdout


def lines_of(data: bytes) -> list[str]:
    return [os.fsdecode(line) for line in data.split(b"\n") if line]


class Target:
    """Everything one run hands to gitleaks, each piece with the place to report for it."""

    def __init__(self) -> None:
        self.files: dict[tuple[str, bytes], str] = {}  # (path, content) -> commit
        # (line of text, what else tells entries apart) -> place
        self.lists: dict[str, dict[tuple[str, str], str]] = {FILE_NAMES: {}, REF_NAMES: {}, MESSAGES: {}}

    def add_file(self, commit: str, path: str, content: bytes) -> None:
        self.files.setdefault((path, content), commit)

    def add_name(self, listing: str, name: str, place: str) -> None:
        # A name is reported once; a message once for each commit that has it.
        key = (" ".join(name.splitlines()), place if listing == MESSAGES else "")
        self.lists[listing].setdefault(key, place)

    def add_path(self, commit: str, path: str) -> None:
        self.add_name(FILE_NAMES, path, f"file name {commit}")


def blobs(root: Path, shas: list[str]) -> dict[str, bytes]:
    out = io.BytesIO(git(root, "cat-file", "--batch", stdin="".join(f"{s}\n" for s in shas).encode()))
    found = {}
    for sha in shas:
        header = out.readline().split()
        if len(header) != 3:
            raise ScanError(f"git has no object {sha}")
        found[sha] = out.read(int(header[2]))
        out.read(1)
    return found


def add_trees(root: Path, target: Target, commits: list[str]) -> None:
    """The whole tree of each commit."""
    entries: dict[tuple[str, str], str] = {}  # (path, blob) -> first commit that holds it
    for commit in commits:
        for record in git(root, "ls-tree", "-r", "-z", "--full-tree", commit).split(b"\0"):
            if not record:
                continue
            meta, raw_path = record.split(b"\t", 1)
            _, kind, sha = meta.decode().split()
            path = os.fsdecode(raw_path)
            target.add_path(commit, path)
            if kind == "blob":  # a submodule has a name here and no content
                entries.setdefault((path, sha), commit)
    content = blobs(root, list({sha for _, sha in entries}))
    for (path, sha), commit in entries.items():
        target.add_file(commit, path, content[sha])


def add_history(root: Path, target: Target, tips: list[str], passed_over: tuple[str, ...]) -> None:
    """Message, new file names and added lines of every commit that leads to `tips`.

    The commits that lead to one in `passed_over` are left out.
    """
    if not tips:
        return
    known = [c for c in passed_over if git(root, "rev-parse", "-q", "--verify", f"{c}^{{commit}}", check=False)]
    revisions = [*tips, *(f"^{c}" for c in known)]
    fields = git(root, "log", "-z", "--format=%H%x00%B", *revisions, "--").split(b"\0")
    for commit, message in zip(fields[::2], fields[1::2], strict=False):
        sha = commit.decode().strip()
        text = TOOL_LINE.sub("", message.decode(errors="replace"))
        target.add_name(MESSAGES, text, f"{sha} message")

    # A merge shows only the files that differ from every parent.
    raw = git(
        root, "log", "-z", "-c", "--raw", "--no-abbrev", "--no-renames", "--root", "--format=%H", *revisions, "--"
    )
    changes: list[tuple[str, str, str, list[str]]] = []  # commit, path, new blob, old blobs
    tokens = iter(raw.split(b"\0"))
    commit = ""
    for token in tokens:
        token = token.strip()
        if not token.startswith(b":"):
            commit = token.decode() or commit
            continue
        parents = len(token) - len(token.lstrip(b":"))
        fields = token.decode().lstrip(":").split()
        modes, shas = fields[: parents + 1], fields[parents + 1 : 2 * parents + 2]
        path = os.fsdecode(next(tokens))
        if modes[-1] in ("000000", "160000"):
            continue  # removed, or a submodule
        if any(set(old) == {"0"} for old in shas[:-1]):
            target.add_path(commit, path)
        changes.append((commit, path, shas[-1], [old for old in shas[:-1] if set(old) != {"0"}]))

    wanted = {sha for _, _, new, olds in changes for sha in (new, *olds)}
    content = blobs(root, list(wanted))
    for commit, path, new, olds in reversed(changes):  # oldest first: report the commit that brought it
        data = content[new]
        if b"\0" not in data:
            # Only the added lines, each at its own line number.
            before = {line for old in olds for line in content[old].split(b"\n")}
            kept = [b"" if line in before else line for line in data.split(b"\n")]
            if not any(kept):
                continue
            data = b"\n".join(kept)
        target.add_file(commit, path, data)


def add_ref(root: Path, target: Target, kind: str, name: str, sha: str) -> str:
    """The name of a branch or tag, the message of an annotated tag, and the commit it leads to."""
    messages = []
    while git(root, "cat-file", "-t", sha).strip() == b"tag":
        header, _, message = git(root, "cat-file", "tag", sha).partition(b"\n\n")
        messages.append(message.decode(errors="replace").split("-----BEGIN ", 1)[0])
        sha = header.split(b"\n", 1)[0].split()[1].decode()
    if git(root, "cat-file", "-t", sha).strip() != b"commit":
        raise ScanError(f"a {kind} leads to something other than a commit")
    target.add_name(REF_NAMES, name, f"{kind} name {sha}")
    for message in messages:
        target.add_name(MESSAGES, message, f"{sha} tag message")
    return sha


def working_tree(root: Path) -> Target:
    target = Target()
    listed = git(root, "ls-files", "-co", "--exclude-standard", "-z").split(b"\0")
    for name in sorted({os.fsdecode(n) for n in listed if n}):
        path = root / name
        if path.is_symlink():
            data = os.fsencode(os.readlink(path))
        elif path.is_file():
            data = path.read_bytes()
        else:
            continue  # deleted in the working tree, or a submodule
        target.add_path("in the working tree", name)
        target.add_file("", name, data)
    if not target.files:
        raise ScanError("there is no file to scan")
    head = git(root, "rev-parse", "-q", "--verify", "HEAD", check=False).decode().strip()
    if head:
        branch = git(root, "symbolic-ref", "-q", "--short", "HEAD", check=False).decode().strip()
        if branch:
            target.add_name(REF_NAMES, branch, f"branch name {head}")
        for tag in lines_of(git(root, "tag", "--points-at", "HEAD")):
            add_ref(root, target, "tag", tag, git(root, "rev-parse", f"refs/tags/{tag}").decode().strip())
        add_history(root, target, [head], (RECORDED_UNTIL, *ALREADY_SEEN))
    return target


def pushed(root: Path, lines: list[str]) -> Target:
    """What the lines of a pre-push hook say is about to be sent."""
    target = Target()
    tips = []
    for line in lines:
        parts = line.split()
        if len(parts) != 4:
            raise ScanError("a line from git is not in the form of a pre-push hook")
        _, sha, remote_ref, _ = parts
        if set(sha) == {"0"}:
            continue  # a removal sends nothing
        kind = "tag" if remote_ref.startswith("refs/tags/") else "branch"
        name = remote_ref.removeprefix("refs/tags/").removeprefix("refs/heads/")
        tips.append(add_ref(root, target, kind, name, sha))
    add_trees(root, target, tips)
    add_history(root, target, tips, (RECORDED_UNTIL, *ALREADY_SEEN))
    return target


def published(root: Path, passed_over: tuple[str, ...] = (), seen: tuple[str, ...] = ()) -> Target:
    """Every branch and tag as `origin` has it now; of a commit in `seen` neither tree nor history."""
    refs = {}
    for line in lines_of(git(root, "ls-remote", "--heads", "--tags", "origin")):
        sha, ref = line.split("\t")
        if not ref.endswith("^{}"):
            refs[ref] = sha
    if not any(ref.startswith("refs/heads/") for ref in refs):
        raise ScanError("origin has no branch")
    git(root, "fetch", "--quiet", "--no-tags", "origin", *refs)
    target = Target()
    tips = []
    for ref, sha in refs.items():
        kind = "tag" if ref.startswith("refs/tags/") else "branch"
        name = ref.removeprefix("refs/tags/").removeprefix("refs/heads/")
        tips.append(add_ref(root, target, kind, name, sha))
    add_trees(root, target, [tip for tip in tips if tip not in seen])
    add_history(root, target, tips, (*passed_over, *seen))
    return target


def fetch_gitleaks(folder: Path) -> Path:
    """The fixed version of gitleaks, unpacked into `folder` from the archive kept in the user's cache."""
    machine = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(platform.machine().lower())
    system = f"{platform.system().lower()}_{machine}"
    if system not in ARCHIVE_SHA256:
        raise ScanError(f"no gitleaks is listed for {platform.system()} on {platform.machine()}")
    name = f"gitleaks_{VERSION}_{system}.tar.gz"
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "hydro-fetch"
    archive = cache / name
    if archive.is_file():
        data = archive.read_bytes()
    else:
        url = f"https://github.com/gitleaks/gitleaks/releases/download/v{VERSION}/{name}"
        with urllib.request.urlopen(url, timeout=120) as response:
            data = response.read()
    if hashlib.sha256(data).hexdigest() != ARCHIVE_SHA256[system]:
        raise ScanError(f"the checksum of {name} is not the expected one; remove {archive} and run again")
    if not archive.is_file():
        cache.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=cache, delete=False) as partial:
            partial.write(data)
        os.replace(partial.name, archive)
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        tar.extract("gitleaks", folder, filter="data")
    return folder / "gitleaks"


def read_private_list(file: str | None) -> str | None:
    """The text of the private list, checked to build on the public settings."""
    text = os.environ.get("PRIVATE_PATTERNS", "") if file is None else Path(file).read_text(encoding="utf-8")
    if not text.strip():
        if file is not None:
            raise ScanError("the private list is empty")
        return None
    try:
        settings = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        raise ScanError("the private list is not a settings file") from None  # the error would quote it
    if settings.get("extend", {}).get("path") != SETTINGS.name:
        raise ScanError(f"the private list does not build on {SETTINGS.name}")
    return text


def run_gitleaks(target: Target, private: str | None) -> list[dict[str, str]]:
    """The findings in `target`, each as its rule and place."""
    if any(Path(path).name == ".gitleaksignore" for path, _ in target.files):
        raise ScanError("a file named .gitleaksignore is in the scanned files; gitleaks would obey it")
    with tempfile.TemporaryDirectory(prefix="scan-private-") as temporary:
        # gitleaks passes over its own settings file, so it gets a copy from outside the scanned folder.
        folder = Path(temporary)
        shutil.copyfile(SETTINGS, folder / SETTINGS.name)
        settings = SETTINGS.name
        if private is not None:
            settings = "private.toml"
            (folder / settings).write_text(private, encoding="utf-8")

        # gitleaks takes a file that begins like a program or an archive, `MZ` or `SQLi` for
        # example, for a binary one and does not read it. Text therefore gets an empty first line.
        written: dict[str, tuple[str, str, int]] = {}  # path under tree/ -> (commit, path, added lines)
        for number, ((path, content), commit) in enumerate(target.files.items()):
            # A folder for each: one path can be a file in one commit and a folder in another.
            relative = f"{number}/{path}"
            file = folder / "tree" / relative
            file.parent.mkdir(parents=True, exist_ok=True)
            added = 0 if b"\0" in content else 1
            file.write_bytes(b"\n" * added + content)
            written[relative] = (commit, path, added)
        for listing, entries in target.lists.items():
            file = folder / "tree" / listing
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b"".join(b"\n" + os.fsencode(text) for text, _ in entries))

        done = subprocess.run(
            [
                str(fetch_gitleaks(folder)),
                "dir",
                "tree",
                f"--config={settings}",
                "--redact",
                "--ignore-gitleaks-allow",
                "--max-decode-depth=0",
                "--no-banner",
                "--log-level=error",
                f"--exit-code={FINDINGS_STATUS}",
                "--report-format=json",
                "--report-path=report.json",
            ],
            cwd=folder,
            capture_output=True,
        )
        if done.returncode not in (0, FINDINGS_STATUS):
            raise ScanError(f"gitleaks ended with status {done.returncode}")
        report = json.loads((folder / "report.json").read_bytes())

    places = {listing: list(entries.values()) for listing, entries in target.lists.items()}
    names = [text for text, _ in target.lists[FILE_NAMES]]
    hits = []
    for found in report:
        relative = found["File"].removeprefix("tree/")
        hits.append((found["RuleID"], relative, found["StartLine"]))
    # Line 1 of a list is the empty one, so its entries start at line 2.
    named = {names[line - 2] for _, relative, line in hits if relative == FILE_NAMES}
    findings = set()
    for rule, relative, line in hits:
        if relative in places:
            place = places[relative][line - 2]
        else:
            commit, path, added = written[relative]
            if " ".join(path.splitlines()) in named:
                path = "(a file with a reference in its name)"
            place = f"{commit} {path}:{line - added}" if commit else f"{path}:{line - added}"
        findings.add((place, rule))
    return [{"rule": rule, "place": place} for place, rule in sorted(findings)]


def kept() -> list[str]:
    """The matches the settings keep on purpose."""
    settings = tomllib.loads(SETTINGS.read_text(encoding="utf-8"))
    return [
        f"{rule['id']}: {allow['description']}" for rule in settings["rules"] for allow in rule.get("allowlists", [])
    ]


def scan(args: argparse.Namespace, root: Path) -> int:
    file = args.private_list
    folder = os.environ.get("HYDRO_FETCH_PROJECTS")
    if args.hook and not file and folder and (Path(folder) / "private-patterns.toml").is_file():
        file = str(Path(folder) / "private-patterns.toml")
    private = read_private_list(file)
    if private is None:
        if args.require_private:
            raise ScanError("there is no private list")
        print("private patterns were not checked")
    else:
        commit = re.search(r"\b[0-9a-f]{40}\b", private.split("\n", 1)[0])
        print(f"private list commit: {commit.group()}" if commit else "the private list names no commit")

    if git(root, "rev-parse", "--is-shallow-repository").strip() == b"true":
        raise ScanError("the repository is shallow; fetch its whole history")
    if args.hook:
        target = pushed(root, sys.stdin.read().splitlines())
    elif args.daily:
        target = published(root, (RECORDED_UNTIL,), ALREADY_SEEN)
    elif args.published:
        target = published(root)
    else:
        target = working_tree(root)
    findings = run_gitleaks(target, private)

    for line in kept():
        print(f"kept on purpose, {line}")
    for finding in findings:
        print(f"{finding['rule']}: {finding['place']}")
    print(f"scanned {len(target.files)} files and their names: {len(findings)} finding(s)")
    if args.report:
        Path(args.report).write_text(json.dumps(findings, indent=2) + "\n", encoding="utf-8")
    return 1 if findings else 0


def main(argv: list[str] | None = None, root: Path = REPO_ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    form = parser.add_mutually_exclusive_group()
    form.add_argument("--hook", action="store_true", help="scan what a pre-push hook is given")
    form.add_argument("--daily", action="store_true", help="scan every branch and tag of origin")
    form.add_argument("--published", action="store_true", help="the same, with the whole history")
    parser.add_argument("--private-list", metavar="FILE", help="settings file with the private patterns")
    parser.add_argument("--require-private", action="store_true", help="end with 2 without a private list")
    parser.add_argument("--report", metavar="FILE", help="write the findings there as JSON")
    args = parser.parse_args(argv)
    try:
        return scan(args, root)
    except ScanError as error:
        print(f"no scan was made: {error}", file=sys.stderr)
    except Exception as error:  # an uncaught error would end with 1, which means findings
        print(f"no scan was made: {type(error).__name__}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
