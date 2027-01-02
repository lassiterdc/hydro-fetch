"""Upload, the change of the public version and its refusals, with a stand-in for Wrangler."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "docs"))

import hosts  # noqa: E402

from .test_compare_served import forwarding, published, serve  # noqa: E402, F401 (the fixture)
from .test_versions import compare_served, make_result, versions  # noqa: E402

OLD, NEW = "old-version", "new-version"
# What a deployment does, one entry for each call: `ok`, `ignored`, `broken` or `gone`.
STAND_IN = """
import json, os, shutil, sys
from pathlib import Path
state = Path(os.environ["STAND_IN"])
data = json.loads((state / "state.json").read_text())
words = sys.argv[1:]
data["calls"].append(words[:words.index("--config")])
if words[:2] == ["versions", "upload"]:
    shutil.copytree(words[words.index("--assets") + 1], state / "uploads" / "new-version")
    entry = {"type": "version-upload", "version_id": "new-version", "preview_url": "http://preview.invalid/"}
    Path(os.environ["WRANGLER_OUTPUT_FILE_PATH"]).write_text(json.dumps(entry) + "\\n")
elif words[:2] == ["deployments", "status"]:
    print(json.dumps({"versions": [{"version_id": data["public"], "percentage": 100}]}))
else:
    wanted = words[2].removesuffix("@100%")
    does = data["deploys"].pop(0) if data["deploys"] else "ok"
    if does != "ignored":
        shutil.rmtree(state / "served")
        shutil.copytree(state / "uploads" / wanted, state / "served")
        data["public"] = wanted
        if does == "broken":
            (state / "served" / "dev" / "index.html").write_text("another page")
        if does == "gone":
            shutil.rmtree(state / "served")
            (state / "served").mkdir()
(state / "state.json").write_text(json.dumps(data))
"""


def report(*findings: tuple[str, str], served: str = "d", failures: tuple = ()) -> dict:
    return {
        "findings": [{"address": name, "kind": kind, "served": served} for name, kind in findings],
        "failures": list(failures),
    }


def trial_of_a_host(everywhere: tuple = ()) -> dict:
    """The entries of one host at which each damaged folder was found out."""
    runs = {"sound": report(*everywhere)}
    for kind, (name, wanted) in hosts.DAMAGE.items():
        runs[kind] = report(*[entry for entry in everywhere if entry[0] != name], (name, wanted))
    return runs


def complete(public: str | None = None) -> dict:
    trials = {"cloudflare": trial_of_a_host(), "readthedocs": trial_of_a_host(), "forwarding": "passed"}
    return {"host": "cloudflare", "public": public, "trials": trials}


class Host:
    """The stand-in: what it serves, which version is public and what was asked of it."""

    def __init__(self, tmp_path: Path, monkeypatch, before: Path | None = None):
        self.state = tmp_path / "state"
        (self.state / "uploads" / OLD).mkdir(parents=True)
        # Without a version of before, the host holds the empty page of a new account.
        if before is None:
            (self.state / "uploads" / OLD / "index.html").write_text("")
        else:
            shutil.copytree(before / "site", self.state / "uploads" / OLD, dirs_exist_ok=True)
        shutil.copytree(self.state / "uploads" / OLD, self.state / "served")
        self.write({"public": OLD, "calls": [], "deploys": []})
        self.program = tmp_path / "wrangler"
        self.program.write_text(f"#!{sys.executable}\n{STAND_IN}")
        self.program.chmod(0o755)
        monkeypatch.setenv("STAND_IN", str(self.state))
        monkeypatch.delenv("GITHUB_OUTPUT", raising=False)

    def write(self, data: dict) -> None:
        (self.state / "state.json").write_text(json.dumps(data))

    def read(self) -> dict:
        return json.loads((self.state / "state.json").read_text())

    def will(self, *deploys: str) -> None:
        self.write(self.read() | {"deploys": list(deploys)})

    def deployed(self) -> list[str]:
        return [call[2] for call in self.read()["calls"] if call[:2] == ["versions", "deploy"]]


@pytest.fixture
def setup(tmp_path, monkeypatch, serve):  # noqa: F811
    """A host that serves an earlier folder, and a new folder that has been uploaded."""

    def start(first_publication: bool = False):
        before = None
        if not first_publication:
            earlier = make_result(tmp_path / "earlier", "dev", {"index.html": "earlier"})
            versions.assemble(earlier, {}, tmp_path / "before")
            before = tmp_path / "before"
        result = published(tmp_path)
        host = Host(tmp_path, monkeypatch, before)
        assert hosts.upload(result, host.program) == (NEW, "http://preview.invalid/")
        return host, result, complete(serve(host.state / "served"))

    return start


def change(host: Host, result: Path, entered: dict, said: list[str] | None = None) -> None:
    hosts.make_public(result, NEW, entered, host.program, seconds=0.3, pause=0.01, say=(said or []).append)


def test_the_compared_upload_becomes_public(setup):
    host, result, entered = setup()
    change(host, result, entered)
    assert host.read()["public"] == NEW and host.deployed() == [f"{NEW}@100%"]
    change(host, result, entered)  # both fingerprints are equal now
    assert host.deployed() == [f"{NEW}@100%"]


def test_an_altered_folder_is_not_uploaded(tmp_path, monkeypatch):
    result = published(tmp_path)
    (result / "site" / "extra.html").write_text("more")
    host = Host(tmp_path, monkeypatch)
    with pytest.raises(hosts.HostError, match="not in the list"):
        hosts.upload(result, host.program)
    assert host.read()["calls"] == []


@pytest.mark.parametrize(
    "spoil",
    [
        lambda entered: entered["trials"]["cloudflare"].update(sound=report(("dev/index.html", "altered"))),
        lambda entered: entered.update(host="readthedocs"),
        lambda entered: entered.update(public=None),
    ],
    ids=["failed trial at the ruled host", "another host ruled", "no public address"],
)
def test_nothing_is_made_public_without_the_ruled_host_and_its_evidence(setup, spoil):
    host, result, entered = setup()
    spoil(entered)
    with pytest.raises(hosts.HostError, match="nothing is made public"):
        change(host, result, entered)
    assert host.read()["public"] == OLD and host.deployed() == []


@pytest.mark.parametrize("first_publication", [False, True])
@pytest.mark.parametrize("does", ["broken", "gone", "ignored"])
def test_a_failed_change_puts_the_version_of_before_back(setup, does, first_publication):
    host, result, entered = setup(first_publication)
    host.will(does)
    with pytest.raises(hosts.HostError, match="is public again"):
        change(host, result, entered)
    assert host.read()["public"] == OLD
    assert host.deployed() == [f"{NEW}@100%", f"{OLD}@100%"]


@pytest.mark.parametrize("first_publication", [False, True])
def test_a_version_that_stays_new_is_not_reported_as_put_back(setup, first_publication):
    host, result, entered = setup(first_publication)
    host.will("broken", "ignored")
    said: list[str] = []
    with pytest.raises(hosts.HostError) as raised:
        change(host, result, entered, said)
    message = str(raised.value)
    assert "A PERSON HAS TO ACT" in message and NEW in message and OLD in message
    assert "public again" not in message


def test_the_command_fails_with_the_failed_change(setup, tmp_path, capsys):
    host, result, entered = setup()
    host.will("gone")
    entered_file = tmp_path / "host.yaml"
    entered_file.write_text(yaml.safe_dump(entered))
    arguments = ["--host-file", str(entered_file), "--wrangler", str(host.program), "make-public"]
    arguments += ["--result", str(result), "--version-id", NEW, "--wait", "0.3", "--pause", "0.01"]
    assert hosts.main(arguments) == 1
    assert "is public again" in capsys.readouterr().err


def test_complete_evidence_is_accepted_also_with_a_failed_sound_folder_at_read_the_docs():
    entered = complete()
    assert hosts.evidence_problems(entered) == []
    # Read the Docs alters every page of every folder: its sound folder fails, and the damage still shows.
    everywhere = (("0.0.1/index.html", "altered"), ("dev/index.html", "altered"))
    runs = trial_of_a_host(everywhere)
    runs["altered-page"]["findings"][-1]["served"] = "what the damaged page became"
    entered["trials"]["readthedocs"] = runs
    assert hosts.evidence_problems(entered) == []


@pytest.mark.parametrize(
    "spoil",
    [
        lambda trials: trials.pop("cloudflare"),
        lambda trials: trials.pop("readthedocs"),
        lambda trials: trials["readthedocs"].pop("missing-map"),
        lambda trials: trials["cloudflare"].pop("sound"),
        lambda trials: trials.update(forwarding=None),
        lambda trials: trials["cloudflare"]["sound"].update(failures=["an old address leads nowhere"]),
        # Four comparisons that fail for one common reason.
        lambda trials: trials["readthedocs"].update(
            {kind: report(("0.0.1/index.html", "altered")) for kind in ("sound", *hosts.DAMAGE)}
        ),
        lambda trials: trials["readthedocs"].update({"altered-map": report(("dev/index.html", "altered"))}),
        lambda trials: trials["readthedocs"].update({"missing-map": report((versions.TRIAL_PICTURE, "altered"))}),
        lambda trials: trials["cloudflare"].update(
            {"altered-page": report(("dev/index.html", "altered"), ("index.html", "altered"))}
        ),
    ],
)
def test_incomplete_or_common_cause_evidence_is_refused(tmp_path, spoil):
    entered = complete()
    spoil(entered["trials"])
    assert hosts.evidence_problems(entered)
    file = tmp_path / "host.yaml"
    file.write_text(yaml.safe_dump(entered))
    assert hosts.main(["--host-file", str(file), "evidence"]) == 1


def test_the_file_of_the_repository_holds_the_complete_evidence():
    assert hosts.evidence_problems(hosts.read_host(versions.HOST_FILE)) == []


@pytest.mark.parametrize("kind", hosts.DAMAGE)
def test_a_damaged_folder_is_found_out_and_can_be_uploaded(tmp_path, monkeypatch, serve, kind):  # noqa: F811
    checked = make_result(tmp_path / "checked", "dev")
    assert versions.main(["--trial", str(checked), "--output", str(tmp_path / "sound")]) == 0
    name = hosts.damage(tmp_path / "sound", kind, tmp_path / "damaged")
    host = Host(tmp_path, monkeypatch)
    hosts.upload(tmp_path / "damaged", host.program)
    found = compare_served.compare(tmp_path / "sound", serve(host.state / "uploads" / NEW))["findings"]
    assert [(entry["address"], entry["kind"]) for entry in found] == [(name, hosts.DAMAGE[kind][1])]


def test_the_branch_holds_the_folder_and_only_copies_it(tmp_path):
    result, repository = published(tmp_path), tmp_path / "repository"
    repository.mkdir()
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    environment |= {"GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@b", "GIT_COMMITTER_NAME": "a"}
    environment |= {"GIT_COMMITTER_EMAIL": "a@b"}

    def git(*arguments: str) -> str:
        done = subprocess.run(["git", *arguments], cwd=repository, env=environment, capture_output=True, check=True)
        return done.stdout.decode()

    git("init", "--quiet")
    with pytest.MonkeyPatch.context() as patch:
        for key, value in environment.items():
            patch.setenv(key, value)
        hosts.write_branch(result, "trial-docs", repository)
    names = git("ls-tree", "-r", "--name-only", "trial-docs").split()
    assert sorted(names) == sorted(
        [".readthedocs.yaml", *(f"site/{name}" for name in compare_served.listing(result / "site"))]
    )
    assert "cp -r site/." in git("show", "trial-docs:.readthedocs.yaml")
    assert git("status", "--porcelain") == ""


def test_live_passes_only_when_the_folder_is_public_and_the_old_addresses_lead_there(tmp_path, serve):  # noqa: F811
    result = published(tmp_path)
    new = serve(result / "site")
    moved = {"usage/": "guide/"}
    fingerprint = json.loads((result / "site" / "deployment.json").read_text())["fingerprint"]
    good = {"public": new, "old": f"{serve(tmp_path / 'old', forwarding(new))}en/latest/"}
    assert hosts.live_problems(good, fingerprint, moved) == []
    assert hosts.live_problems(good, "another", moved)
    # Forwarding that is absent: the old site still answers with its own pages.
    site_of_before = tmp_path / "before"
    (site_of_before / "en/latest/usage").mkdir(parents=True)
    (site_of_before / "en/latest/index.html").write_text("old")
    (site_of_before / "en/latest/usage/index.html").write_text("old")
    absent = {"public": new, "old": f"{serve(site_of_before)}en/latest/"}
    assert len(hosts.live_problems(absent, fingerprint, moved)) == 2
    # Forwarding that leads nowhere.
    nowhere = serve(tmp_path / "nowhere", lambda path: f"{new}no/such/page/" if "en/latest" in path else None)
    assert len(hosts.live_problems({"public": new, "old": f"{nowhere}en/latest/"}, fingerprint, moved)) == 2
    # The public address without the folder of versions.
    assert hosts.live_problems({"public": serve(tmp_path / "empty"), "old": good["old"]}, None, moved)
