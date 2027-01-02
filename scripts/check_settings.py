#!/usr/bin/env python3
"""Compare `.github/settings.yaml` with GitHub, and set one entry of it.

Without an argument every difference between the file and GitHub is named, and the settings
outside GitHub are listed for a person to look at. `--apply NAME` sets the rule or the
environment NAME from the file. Both go through `gh`, signed in as an administrator of the
repositories.

Status 0 means no difference, or the entry was set. 1 means differences. 2 means GitHub could
not be read or written, or NAME is not in the file.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

SETTINGS = Path(__file__).resolve().parent.parent / ".github" / "settings.yaml"
RULE_FIELDS = ("target", "enforcement", "conditions", "bypass_actors", "rules")

# (method, path, body) -> the decoded answer
Api = Callable[..., Any]


class GitHubError(Exception):
    pass


def gh(method: str, path: str, body: dict | None = None) -> Any:
    command = ["gh", "api", "--method", method, path]
    if body is not None:
        command += ["--input", "-"]
    try:
        run = subprocess.run(command, input=None if body is None else json.dumps(body), capture_output=True, text=True)
    except FileNotFoundError as error:
        raise GitHubError("`gh` is not installed") from error
    if run.returncode:
        raise GitHubError(f"{method} {path}: {run.stderr.strip()}")
    return json.loads(run.stdout) if run.stdout.strip() else None


def rulesets(api: Api, repository: str) -> dict[str, int]:
    return {r["name"]: r["id"] for r in api("GET", f"repos/{repository}/rulesets?includes_parents=false")}


def rule_view(ruleset: dict, wanted: dict) -> dict:
    """A ruleset as compared: of a rule's parameters only those the file states, as GitHub adds its defaults."""
    stated = {rule["type"]: rule.get("parameters", {}) for rule in wanted["rules"]}
    view = {key: ruleset.get(key) for key in RULE_FIELDS}
    view["rules"] = {}
    for rule in ruleset["rules"]:
        parameters = rule.get("parameters", {})
        keys = stated.get(rule["type"], parameters)
        view["rules"][rule["type"]] = {key: parameters.get(key) for key in keys}
    return view


def environment_view(api: Api, repository: str, environment: dict) -> dict:
    reviewers, prevent_self_review = [], False
    for rule in environment["protection_rules"]:
        if rule["type"] == "required_reviewers":
            reviewers = [entry["reviewer"].get("login") or entry["reviewer"]["slug"] for entry in rule["reviewers"]]
            prevent_self_review = rule.get("prevent_self_review", False)
    policy = environment["deployment_branch_policy"]
    if policy is None:
        tags: Any = "every branch and tag"
    elif policy["protected_branches"]:
        tags = "protected branches"
    else:
        path = f"repos/{repository}/environments/{environment['name']}/deployment-branch-policies"
        entries = api("GET", path)["branch_policies"]
        tags = sorted(e["name"] if e.get("type") == "tag" else f"branch {e['name']}" for e in entries)
    return {"reviewers": sorted(reviewers), "prevent_self_review": prevent_self_review, "tags": tags}


def wanted_refs(entry: dict) -> list[tuple[str, str]]:
    """The refs that may deploy to an environment, each as its type and name."""
    return [("tag", name) for name in entry["tags"]] + [("branch", name) for name in entry.get("branches", [])]


def wanted_environment(entry: dict) -> dict:
    # The one reviewer also starts the release, so reviewing one's own run has to stay allowed.
    refs = sorted(name if kind == "tag" else f"branch {name}" for kind, name in wanted_refs(entry))
    return {"reviewers": sorted(entry["reviewers"]), "prevent_self_review": False, "tags": refs}


def differing(found: Any, wanted: Any, where: str) -> list[str]:
    if isinstance(found, dict) and isinstance(wanted, dict):
        lines = []
        for key in dict.fromkeys([*wanted, *found]):
            if key not in found:
                lines.append(f"{where}, {key}: missing on GitHub")
            elif key not in wanted:
                lines.append(f"{where}, {key}: on GitHub, not in the file")
            else:
                lines += differing(found[key], wanted[key], f"{where}, {key}")
        return lines
    if found == wanted:
        return []
    return [f"{where}: is {json.dumps(found)}, has to be {json.dumps(wanted)}"]


def compare(api: Api, settings: dict) -> list[str]:
    public = settings["public_repository"]
    repository = public["name"]
    lines = []

    found = rulesets(api, repository)
    for name, wanted in public["rules"].items():
        where = f"rule `{name}`"
        if name not in found:
            lines.append(f"{where}: missing on GitHub (set {wanted['set_when']})")
            continue
        ruleset = api("GET", f"repos/{repository}/rulesets/{found[name]}")
        lines += differing(rule_view(ruleset, wanted), rule_view(wanted, wanted), where)
    lines += [f"rule `{name}`: on GitHub, not in the file" for name in found if name not in public["rules"]]

    found = {e["name"]: e for e in api("GET", f"repos/{repository}/environments")["environments"]}
    for name, wanted in public["environments"].items():
        where = f"environment `{name}`"
        if name not in found:
            lines.append(f"{where}: missing on GitHub (set {wanted['set_when']})")
            continue
        lines += differing(environment_view(api, repository, found[name]), wanted_environment(wanted), where)
    lines += [f"environment `{n}`: on GitHub, not in the file" for n in found if n not in public["environments"]]

    private = settings["private_repository"]
    answer = api("GET", f"repos/{private['name']}")
    for key in ("visibility", "default_branch"):
        lines += differing(answer[key], private[key], f"repository {private['name']}, {key}")
    return lines


def apply_rule(api: Api, repository: str, name: str, wanted: dict) -> None:
    found = rulesets(api, repository)
    body = {"name": name, **{key: wanted[key] for key in RULE_FIELDS}}
    existing = found.get(name, found.get(wanted.get("replaces")))
    if existing is None:
        api("POST", f"repos/{repository}/rulesets", body)
    else:
        api("PUT", f"repos/{repository}/rulesets/{existing}", body)


def apply_environment(api: Api, repository: str, name: str, wanted: dict) -> None:
    path = f"repos/{repository}/environments/{name}"
    reviewers = [{"type": "User", "id": api("GET", f"users/{login}")["id"]} for login in wanted["reviewers"]]
    body = {
        "prevent_self_review": False,
        "reviewers": reviewers,
        "deployment_branch_policy": {"protected_branches": False, "custom_branch_policies": True},
    }
    api("PUT", path, body)
    missing = wanted_refs(wanted)
    for entry in api("GET", f"{path}/deployment-branch-policies")["branch_policies"]:
        found = (entry.get("type"), entry["name"])
        if found in missing:
            missing.remove(found)
        else:
            api("DELETE", f"{path}/deployment-branch-policies/{entry['id']}")
    for kind, name in missing:
        api("POST", f"{path}/deployment-branch-policies", {"name": name, "type": kind})


def main(argv: list[str] | None = None, api: Api = gh) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", metavar="NAME", help="set one rule or environment from the file")
    name = parser.parse_args(argv).apply
    settings = yaml.safe_load(SETTINGS.read_text(encoding="utf-8"))
    public = settings["public_repository"]

    try:
        if name is None:
            lines = compare(api, settings)
        elif name in public["rules"]:
            apply_rule(api, public["name"], name, public["rules"][name])
        elif name in public["environments"]:
            apply_environment(api, public["name"], name, public["environments"][name])
        else:
            names = ", ".join([*public["rules"], *public["environments"]])
            print(f"`{name}` is not in the file. It holds: {names}", file=sys.stderr)
            return 2
    except GitHubError as error:
        print(error, file=sys.stderr)
        return 2
    except Exception as error:  # an uncaught error would end with 1, which means differences
        print(f"an answer of GitHub could not be read: {type(error).__name__}: {error}", file=sys.stderr)
        return 2

    if name is not None:
        print(f"set `{name}`")
        return 0
    print("\n".join(lines) if lines else "GitHub holds what the file says.")
    print("\nOutside GitHub, to be looked at by a person:")
    for entry in settings["by_hand"]:
        print(f"- {entry['setting']}: {entry['has_to_be']} (set {entry['set_when']})")
    return 1 if lines else 0


if __name__ == "__main__":
    sys.exit(main())
