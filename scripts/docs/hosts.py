#!/usr/bin/env python3
"""Upload the folder of all versions to its host, make it public, and try the host.

    hosts.py upload --result DIR                    upload with Wrangler; nobody is sent there
    hosts.py make-public --result DIR --version-id ID
    hosts.py damage --result DIR --kind KIND --output DIR
    hosts.py branch --result DIR --branch NAME      a branch that Read the Docs only copies
    hosts.py evidence                               are the trials complete?
    hosts.py live [--fingerprint F]                 is it public, and do the old addresses lead there?

`DIR` is a folder that `versions.py` wrote. `docs/host.yaml` names the ruled host, its limits, the
public address, the address of the site of before and the results of the trials. Under `trials`,
`cloudflare` and `readthedocs` each hold the output of `compare_served.py --output` for `sound`,
`altered-page`, `altered-map` and `missing-map`, and `forwarding` is `passed`. `make-public` refuses
until this evidence is complete.

`make-public` notes the public version, makes the given one public and asks the public address for
it. If that or the comparison of one page per version fails, it puts the noted version back and says
so only once the address shows it. Status 0 means done, 1 that the step is refused or failed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

import compare_served
import versions
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from release import output  # noqa: E402

CLOUDFLARE = Path(__file__).resolve().parent / "cloudflare"
WRANGLER = CLOUDFLARE / "node_modules" / ".bin" / "wrangler"
RULED = "cloudflare"
# The subject of the one commit of a trial branch; by it a later trial knows the branch as its own.
TRIAL_COMMIT = "The documentation for a trial of the host"
TRIAL_HOSTS = ("cloudflare", "readthedocs")
# Each damaged folder of a trial: the file that is damaged and what the comparison has to say of it.
DAMAGE = {
    "altered-page": ("dev/index.html", "altered"),
    "altered-map": (versions.TRIAL_PICTURE, "altered"),
    "missing-map": (versions.TRIAL_PICTURE, "missing"),
}
RTD_CONFIG = """version: 2
build:
  os: ubuntu-24.04
  tools:
    python: "3.13"
  commands:
    - mkdir -p "${READTHEDOCS_OUTPUT}/html"
    - cp -r site/. "${READTHEDOCS_OUTPUT}/html/"
"""


class HostError(Exception):
    """Why the step is refused or failed."""


def read_host(path: Path) -> dict:
    try:
        host = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise HostError(f"{path}: {error}") from error
    if not isinstance(host, dict):
        raise HostError(f"{path}: names nothing")
    return host


def _entries(run: object) -> dict[str, tuple] | None:
    """The findings of one comparison by address; `None` when the run is not entered."""
    if not isinstance(run, dict) or not isinstance(run.get("findings"), list):
        return None
    return {entry["address"]: (entry.get("kind"), entry.get("served")) for entry in run["findings"]}


def evidence_problems(host: dict) -> list[str]:
    """What the entered trials lack; nothing when the evidence for the move is complete."""
    trials = host.get("trials") or {}
    problems = []
    for name in TRIAL_HOSTS:
        runs = trials.get(name) or {}
        sound = _entries(runs.get("sound"))
        if sound is None:
            problems.append(f"{name}: the sound folder is not entered")
            continue
        # The sound folder may fail at a host that is not the ruled one.
        if name == RULED and (sound or runs["sound"].get("failures") != []):
            problems.append(f"{name}: the sound folder did not pass")
        for kind, (damaged, wanted) in DAMAGE.items():
            found = _entries(runs.get(kind))
            if found is None:
                problems.append(f"{name}: the folder `{kind}` is not entered")
                continue
            differing = {address for address in sound.keys() | found.keys() if sound.get(address) != found.get(address)}
            if differing != {damaged} or found.get(damaged, (None,))[0] != wanted:
                problems.append(
                    f"{name}: `{kind}` was not found out: its list differs from that of the sound folder in "
                    f"{sorted(differing) or 'no address'}, and it has to differ in {damaged} alone, as {wanted}"
                )
    if trials.get("forwarding") != "passed":
        problems.append("the rehearsal of the forwarding has not passed")
    return problems


def _wrangler(program: Path, *arguments: str, events: Path | None = None) -> str:
    command = [str(program), *arguments, "--config", str(CLOUDFLARE / "wrangler.jsonc")]
    environment = os.environ | ({"WRANGLER_OUTPUT_FILE_PATH": str(events)} if events else {})
    try:
        done = subprocess.run(command, cwd=CLOUDFLARE, env=environment, capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise HostError(f"Wrangler could not run (`npm ci` in {CLOUDFLARE} installs it): {error}") from error
    if done.returncode:
        raise HostError(f"`wrangler {' '.join(arguments)}` failed:\n{done.stdout}{done.stderr}".rstrip())
    return done.stdout


def upload(result: Path, wrangler: Path = WRANGLER) -> tuple[str, str]:
    """Upload the folder as a new version that nobody is sent to; return its identifier and address."""
    site = (result / "site").resolve()
    if problems := compare_served.differences(site, compare_served.read_json(result / "files.json")):
        raise HostError("the folder differs from its list, so nothing is uploaded\n" + "\n".join(problems))
    with tempfile.TemporaryDirectory(prefix="hydro-fetch-wrangler-") as scratch:
        events = Path(scratch) / "events.ndjson"
        _wrangler(wrangler, "versions", "upload", "--assets", str(site), events=events)
        lines = events.read_text(encoding="utf-8").splitlines() if events.is_file() else []
    for line in reversed(lines):
        entry = json.loads(line)
        if entry.get("type") == "version-upload" and entry.get("version_id") and entry.get("preview_url"):
            return entry["version_id"], entry["preview_url"]
    raise HostError("Wrangler named no version and address; are addresses for versions switched on?")


def public_version(wrangler: Path) -> str:
    """The identifier of the one version that the host sends everybody to."""
    text = _wrangler(wrangler, "deployments", "status", "--json")
    try:
        shares = json.loads(text)["versions"]
        (found,) = [share["version_id"] for share in shares if share["percentage"] == 100]
    except (ValueError, KeyError, TypeError) as error:
        raise HostError(f"the host names no one public version: {text[:500]}") from error
    return found


def served_fingerprint(address: str) -> str | None:
    """The fingerprint that `address` gives; `None` when it has no `deployment.json`."""
    status, body, _ = compare_served.fetch(f"{compare_served.with_slash(address)}deployment.json")
    if status == 404:
        return None
    if status != 200:
        raise HostError(f"{address}: answered {status} for deployment.json")
    try:
        return json.loads(body)["fingerprint"]
    except (ValueError, KeyError, TypeError) as error:
        raise HostError(f"{address}: deployment.json holds no fingerprint") from error


def wait_for(address: str, wanted: str | None, seconds: float, pause: float) -> bool:
    """Ask until the address has given `wanted` three times in a row, for `seconds` at most."""
    end, in_a_row = time.monotonic() + seconds, 0
    while True:
        try:
            in_a_row = in_a_row + 1 if served_fingerprint(address) == wanted else 0
        except (HostError, compare_served.CompareError):
            in_a_row = 0
        if in_a_row == 3:
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(pause)


def start_page_problems(result: Path, address: str) -> list[str]:
    """The start page and one page of each version, compared with the list."""
    listed = compare_served.read_json(result / "files.json")
    entries = compare_served.read_json(result / "site" / "versions.json")
    problems = []
    for name in ["index.html", *(f"{entry['version']}/index.html" for entry in entries)]:
        status, body, _ = compare_served.fetch(compare_served.address_of(address, name))
        if status != 200 or hashlib.sha256(body).hexdigest() != listed.get(name, {}).get("sha256"):
            problems.append(f"{name}: the public address does not serve the listed page (status {status})")
    return problems


def make_public(
    result: Path,
    version_id: str,
    host: dict,
    wrangler: Path = WRANGLER,
    seconds: float = 120.0,
    pause: float = 2.0,
    say: Callable[[str], None] = print,
) -> None:
    """Make the compared upload public, and put the version of before back if that does not show."""
    if host.get("host") != RULED:
        raise HostError(f"the ruled host is {host.get('host')}, not {RULED}: nothing is made public")
    if problems := evidence_problems(host):
        raise HostError("the trials are not complete: nothing is made public\n" + "\n".join(problems))
    if not (address := host.get("public")):
        raise HostError("no public address is entered: nothing is made public")
    new = compare_served.read_json(result / "site" / "deployment.json")["fingerprint"]
    noted, before = public_version(wrangler), served_fingerprint(address)
    if before == new:
        say("the public address already gives this folder: nothing to do")
        return

    def deploy(identifier: str) -> None:
        _wrangler(wrangler, "versions", "deploy", f"{identifier}@100%", "-y")

    try:
        deploy(version_id)
        if not wait_for(address, new, seconds, pause):
            raise HostError(f"{address} did not give the fingerprint of the new version within {seconds:g} s")
        if problems := start_page_problems(result, address):
            raise HostError("\n".join(problems))
    except (HostError, compare_served.CompareError, OSError) as failure:
        say(f"the change failed: {failure}")
        try:
            deploy(noted)
            restored = wait_for(address, before, seconds, pause)
        except HostError as error:
            say(str(error))
            restored = False
        if restored:
            raise HostError(f"the version of before ({noted}) is public again; {version_id} is not") from failure
        raise HostError(
            f"A PERSON HAS TO ACT: {address} was to change from version {noted} to version {version_id}, that "
            f"failed, and {noted} is not seen to be back"
        ) from failure
    say(f"version {version_id} is public at {address}")


def damage(result: Path, kind: str, target: Path) -> str:
    """A copy of the folder with one file damaged; its list matches the copy, so it can be uploaded."""
    name, wanted = DAMAGE[kind]
    shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(result, target)
    path = target / "site" / name
    if not path.is_file():
        raise HostError(f"{name}: the folder has no such file; `versions.py --trial` makes one that has")
    if wanted == "missing":
        path.unlink()
    else:
        path.write_bytes(path.read_bytes() + b"<!-- damaged -->")
    listed = compare_served.listing(target / "site")
    (target / "files.json").write_text(json.dumps(listed, indent=2) + "\n", encoding="utf-8")
    return name


def _git(repository: Path, *arguments: str, env: dict[str, str] | None = None) -> str:
    done = subprocess.run(["git", *arguments], cwd=repository, env=env, capture_output=True, text=True)
    if done.returncode:
        raise HostError(f"`git {' '.join(arguments)}` failed:\n{done.stderr}".rstrip())
    return done.stdout.strip()


def _refuse_other_work(repository: Path, branch: str) -> None:
    """Refuse a branch that is there and is checked out, or that no trial wrote."""
    ref = f"refs/heads/{branch}"
    found = _git(repository, "for-each-ref", "--format=%(refname)%00%(worktreepath)%00%(parent)%00%(subject)", ref)
    # The pattern also finds the branches below `ref/`.
    for line in found.splitlines():
        name, checked_out, parents, subject = line.split("\0")
        if name != ref:
            continue
        if checked_out:
            raise HostError(f"the branch {branch} is checked out in {checked_out}: it is left as it is")
        if parents or subject != TRIAL_COMMIT:
            raise HostError(f"the branch {branch} holds work that no trial wrote: it is left as it is")


def write_branch(result: Path, branch: str, repository: Path = ROOT) -> str:
    """Write `branch` with the finished folder and a configuration that only copies it.

    A branch that is there is written anew only if it is a trial branch and not checked out. The
    checkout and its index are left as they are, and nothing is pushed.
    """
    _refuse_other_work(repository, branch)
    with tempfile.TemporaryDirectory(prefix="hydro-fetch-branch-") as scratch:
        tree = Path(scratch) / "tree"
        shutil.copytree(result / "site", tree / "site")
        (tree / ".readthedocs.yaml").write_text(RTD_CONFIG, encoding="utf-8")
        git_dir = _git(repository, "rev-parse", "--absolute-git-dir")
        env = os.environ | {
            "GIT_DIR": git_dir,
            "GIT_WORK_TREE": str(tree),
            "GIT_INDEX_FILE": str(Path(scratch) / "index"),
        }
        _git(tree, "add", "--all", "--force", ".", env=env)
        written = _git(tree, "write-tree", env=env)
        commit = _git(tree, "commit-tree", written, "-m", TRIAL_COMMIT, env=env)
        _git(tree, "update-ref", f"refs/heads/{branch}", commit, env=env)
    return commit


def live_problems(host: dict, fingerprint: str | None, moved: dict) -> list[str]:
    """Does the public address give the folder, and does each old address lead to its new page?"""
    if not (address := host.get("public")) or not (old := host.get("old")):
        return ["docs/host.yaml lacks the public address or the address of the site of before"]
    found = served_fingerprint(address)
    if found is None:
        return [f"{address}: gives no deployment.json, so no folder of versions is public there"]
    if fingerprint is not None and found != fingerprint:
        return [f"{address}: gives the fingerprint {found}, not {fingerprint}"]
    return compare_served.forwarded(old, address, list({"": ""} | moved))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("--host-file", type=Path, default=versions.HOST_FILE)
    parser.add_argument("--wrangler", type=Path, default=WRANGLER)
    steps = parser.add_subparsers(dest="step", required=True)
    commands = {name: steps.add_parser(name) for name in ("upload", "make-public", "damage", "branch")}
    for command in commands.values():
        command.add_argument("--result", type=Path, required=True)
    commands["make-public"].add_argument("--version-id", required=True)
    commands["make-public"].add_argument("--wait", type=float, default=120.0, help="seconds to wait for the change")
    commands["make-public"].add_argument("--pause", type=float, default=2.0, help="seconds between two questions")
    commands["damage"].add_argument("--kind", required=True, choices=DAMAGE)
    commands["damage"].add_argument("--output", type=Path, required=True)
    commands["branch"].add_argument("--branch", required=True)
    commands["branch"].add_argument("--repository", type=Path, default=ROOT)
    steps.add_parser("evidence")
    steps.add_parser("live").add_argument("--fingerprint", help="the fingerprint the public address has to give")
    given = parser.parse_args(argv)
    try:
        if given.step == "upload":
            version_id, preview = upload(given.result, given.wrangler)
            output("version_id", version_id)
            output("preview_url", preview)
        elif given.step == "make-public":
            host = read_host(given.host_file)
            make_public(given.result, given.version_id, host, given.wrangler, given.wait, given.pause)
        elif given.step == "damage":
            output("damaged", damage(given.result, given.kind, given.output))
        elif given.step == "branch":
            print(f"{given.branch}: {write_branch(given.result, given.branch, given.repository)}")
        elif given.step == "evidence":
            if problems := evidence_problems(read_host(given.host_file)):
                raise HostError("the evidence is not complete\n" + "\n".join(problems))
            print("the evidence is complete")
        else:
            moved = yaml.safe_load((ROOT / "docs" / "moved.yaml").read_text(encoding="utf-8")) or {}
            if problems := live_problems(read_host(given.host_file), given.fingerprint, moved):
                raise HostError("\n".join(problems))
            print("the new site is public, and the old addresses lead to it")
    except (HostError, compare_served.CompareError, OSError, ValueError) as error:
        print(f"hosts: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
