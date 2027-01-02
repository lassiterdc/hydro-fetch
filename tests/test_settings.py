"""Tests of scripts/check_settings.py against stored answers of GitHub."""

from __future__ import annotations

import copy
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("check_settings", ROOT / "scripts" / "check_settings.py")
check_settings = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_settings)

REPO = "repos/lassiterdc/hydro-fetch"


def ruleset(name, target, ref, rules, bypass=()):
    return {
        "name": name,
        "target": target,
        "enforcement": "active",
        "conditions": {"ref_name": {"include": [ref], "exclude": []}},
        "bypass_actors": list(bypass),
        "rules": rules,
    }


BRANCH_RULES = [
    {"type": "deletion"},
    {"type": "non_fast_forward"},
    {
        "type": "pull_request",
        "parameters": {
            "required_approving_review_count": 0,
            "dismiss_stale_reviews_on_push": False,
            "require_code_owner_review": False,
            "require_last_push_approval": False,
            "required_review_thread_resolution": False,
            # GitHub adds this by itself.
            "allowed_merge_methods": ["merge", "squash", "rebase"],
        },
    },
    {
        "type": "required_status_checks",
        "parameters": {
            "strict_required_status_checks_policy": True,
            "do_not_enforce_on_create": False,
            "required_status_checks": [{"context": "checks-passed", "integration_id": 15368}],
        },
    },
]
ADMIN = {"actor_type": "RepositoryRole", "actor_id": 5, "bypass_mode": "always"}
RULESETS = [
    ruleset("main", "branch", "refs/heads/main", BRANCH_RULES),
    ruleset("develop", "branch", "refs/heads/develop", BRANCH_RULES),
    ruleset("version-tags-create", "tag", "refs/tags/v*", [{"type": "creation"}], [ADMIN]),
    ruleset("version-tags-fixed", "tag", "refs/tags/v*", [{"type": "update"}, {"type": "deletion"}]),
]
TAGS = {"testpypi": ["v*"], "pypi": ["v*.[0-9]", "v*.[0-9][0-9]"]}
REVIEWERS = {"type": "required_reviewers", "reviewers": [{"type": "User", "reviewer": {"login": "lassiterdc"}}]}


def answers():
    """What GitHub says when every setting is as the file has it."""
    environments = [
        {
            "name": name,
            "protection_rules": [REVIEWERS],
            "deployment_branch_policy": {"protected_branches": False, "custom_branch_policies": True},
        }
        for name in TAGS
    ]
    # No person approves a publication of the site.
    environments.append({**environments[0], "name": "documentation", "protection_rules": []})
    stored = {
        f"{REPO}/rulesets?includes_parents=false": [{"id": i, "name": r["name"]} for i, r in enumerate(RULESETS)],
        f"{REPO}/environments": {"environments": environments},
        "repos/lassiterdc/hydro-fetch_projects": {"visibility": "private", "default_branch": "main"},
        "users/lassiterdc": {"id": 7},
    }
    stored |= {f"{REPO}/rulesets/{i}": r for i, r in enumerate(RULESETS)}
    for name, tags in TAGS.items():
        stored[f"{REPO}/environments/{name}/deployment-branch-policies"] = {
            "branch_policies": [{"id": i, "name": tag, "type": "tag"} for i, tag in enumerate(tags)]
        }
    stored[f"{REPO}/environments/documentation/deployment-branch-policies"] = {
        "branch_policies": [{"id": 0, "name": "v*", "type": "tag"}, {"id": 1, "name": "develop", "type": "branch"}]
    }
    return copy.deepcopy(stored)


def stub(stored, written):
    def api(method, path, body=None):
        if method == "GET":
            return stored[path]
        written.append((method, path, body))

    return api


def test_no_difference_lists_what_a_person_looks_at(capsys):
    written = []
    assert check_settings.main([], stub(answers(), written)) == 0
    out = capsys.readouterr().out
    assert "GitHub holds what the file says." in out
    assert "link to Zenodo" in out and "publisher link" in out
    assert not written


def test_an_answer_that_cannot_be_read_is_not_a_difference_or_agreement():
    stored = answers()
    del stored["repos/lassiterdc/hydro-fetch_projects"]["visibility"]
    assert check_settings.main([], stub(stored, [])) == 2


def test_each_difference_is_named(capsys):
    stored = answers()
    stored[f"{REPO}/rulesets?includes_parents=false"][1]["name"] = "old-guard"  # so `develop` is gone
    stored[f"{REPO}/rulesets/0"]["bypass_actors"] = [ADMIN]
    stored[f"{REPO}/rulesets/0"]["rules"][3]["parameters"]["strict_required_status_checks_policy"] = False
    del stored[f"{REPO}/rulesets/2"]["rules"][0]
    testpypi = stored[f"{REPO}/environments"]["environments"][0]
    testpypi["protection_rules"], testpypi["deployment_branch_policy"] = [], None
    stored[f"{REPO}/environments/pypi/deployment-branch-policies"]["branch_policies"][1]["type"] = "branch"
    stored["repos/lassiterdc/hydro-fetch_projects"]["visibility"] = "public"

    assert check_settings.main([], stub(stored, [])) == 1
    out = capsys.readouterr().out
    for named in (
        "rule `main`, bypass_actors: is",
        "rule `main`, rules, required_status_checks, strict_required_status_checks_policy: is false",
        "rule `develop`: missing on GitHub",
        "rule `old-guard`: on GitHub, not in the file",
        "rule `version-tags-create`, rules, creation: missing on GitHub",
        "environment `testpypi`, reviewers: is []",
        'environment `testpypi`, tags: is "every branch and tag"',
        'environment `pypi`, tags: is ["branch v*.[0-9][0-9]", "v*.[0-9]"]',
        'repository lassiterdc/hydro-fetch_projects, visibility: is "public"',
    ):
        assert named in out
    assert "version-tags-fixed" not in out


def test_apply_turns_the_earlier_rule_of_main_into_the_new_one():
    stored = answers()
    stored[f"{REPO}/rulesets?includes_parents=false"] = [{"id": 9, "name": "planning-reference-guard-required"}]
    written = []
    assert check_settings.main(["--apply", "main"], stub(stored, written)) == 0
    [(method, path, body)] = written
    assert (method, path) == ("PUT", f"{REPO}/rulesets/9")
    assert body["name"] == "main" and body["bypass_actors"] == []
    assert [rule["type"] for rule in body["rules"]] == [rule["type"] for rule in BRANCH_RULES]

    written.clear()
    assert check_settings.main(["--apply", "develop"], stub(stored, written)) == 0
    assert [(m, p) for m, p, _ in written] == [("POST", f"{REPO}/rulesets")]


def test_apply_sets_an_environment_and_only_its_tags():
    stored = answers()
    policies = f"{REPO}/environments/pypi/deployment-branch-policies"
    stored[policies]["branch_policies"][1] = {"id": 4, "name": "main", "type": "branch"}
    written = []
    assert check_settings.main(["--apply", "pypi"], stub(stored, written)) == 0
    assert written[0][2]["reviewers"] == [{"type": "User", "id": 7}]
    assert written[1:] == [
        ("DELETE", f"{policies}/4", None),
        ("POST", policies, {"name": "v*.[0-9][0-9]", "type": "tag"}),
    ]


def test_apply_sets_the_branches_of_an_environment_beside_its_tags():
    stored = answers()
    policies = f"{REPO}/environments/documentation/deployment-branch-policies"
    stored[policies]["branch_policies"] = [{"id": 5, "name": "develop", "type": "tag"}]
    written = []
    assert check_settings.main(["--apply", "documentation"], stub(stored, written)) == 0
    assert written[0][2]["reviewers"] == []
    assert written[1:] == [
        ("DELETE", f"{policies}/5", None),
        ("POST", policies, {"name": "v*", "type": "tag"}),
        ("POST", policies, {"name": "develop", "type": "branch"}),
    ]
