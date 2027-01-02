"""What the workflows do with the site."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"


def workflow(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


CHECKS = workflow("checks.yml")["jobs"]
PUBLISH = workflow("publish.yml")["jobs"]
SITE = workflow("publish-docs.yml")


def commands(job: dict) -> str:
    return "\n".join(step.get("run", "") for step in job.get("steps", []))


def artifacts(job: dict, action: str) -> list[dict]:
    return [step["with"] for step in job["steps"] if f"{action}-artifact" in step.get("uses", "")]


def test_the_site_is_built_with_the_stored_wheel_and_stored_only_when_it_passed():
    job = CHECKS["docs"]
    assert job["needs"] == ["package"] and "docs" in CHECKS["checks-passed"]["needs"]
    assert artifacts(job, "download") == [{"name": "package-files", "path": "dist/"}]
    assert "python3 scripts/check.py docs --files dist" in commands(job)
    (stored,) = artifacts(job, "upload")
    assert stored["name"] == "documentation" and stored["path"] == "build/docs/"
    # The list of files names hidden ones too.
    assert stored["include-hidden-files"] is True and stored["if-no-files-found"] == "error"
    assert all("if" not in step for step in job["steps"])


def test_no_job_after_the_checks_builds_a_site():
    later = [*PUBLISH.values(), *SITE["jobs"].values()]
    for job in later:
        assert "build.py" not in commands(job) and "check.py docs" not in commands(job)
    assert [name for name, job in CHECKS.items() if "check.py docs" in commands(job)] == ["docs"]
    assert "docs" not in CHECKS["check"]["strategy"]["matrix"]["step"]


def test_the_gate_asks_about_the_stored_folder_and_the_stored_wheel():
    job = PUBLISH["documentation"]
    assert job["needs"] == ["checks"] and "if" not in job
    assert {taken["name"] for taken in artifacts(job, "download")} == {"package-files", "documentation"}
    asked = commands(job)
    for part in ("ready.py", '--commit "$GITHUB_SHA"', '--version "$GITHUB_REF_NAME"', "--files dist"):
        assert part in asked
    assert 'reading.py check --tag "$GITHUB_REF_NAME"' in commands(PUBLISH["conditions"])


def test_every_job_that_publishes_waits_for_the_gate():
    for name, job in PUBLISH.items():
        if name not in ("conditions", "checks", "equivalence", "documentation"):
            assert {"conditions", "checks", "documentation"} <= set(job["needs"]), name


@pytest.mark.parametrize("name", ["release", "trial-release"])
def test_a_release_carries_the_checked_folder(name):
    job = PUBLISH[name]
    assert {"name": "documentation", "path": "documentation/"} in artifacts(job, "download")
    assert 'tar -czf "documentation-${GITHUB_REF_NAME#v}.tar.gz" -C documentation .' in commands(job)
    assert "documentation-*.tar.gz" in commands(job).partition("gh release create")[2]


def test_the_site_is_published_after_either_kind_of_release():
    for name, before in (("site", "release"), ("trial-site", "trial-release")):
        assert PUBLISH[name]["uses"] == "./.github/workflows/publish-docs.yml"
        assert before in PUBLISH[name]["needs"] and PUBLISH[name]["secrets"] == "inherit"


def test_the_publication_compares_the_upload_before_it_is_made_public():
    triggers = SITE.get("on", SITE.get(True))
    assert triggers["workflow_run"] == {"workflows": ["checks"], "types": ["completed"], "branches": ["develop"]}
    assert {"workflow_call", "workflow_dispatch"} <= set(triggers)
    publish = SITE["jobs"]["publish"]
    assert "conclusion == 'success'" in publish["if"] and publish["environment"] == "documentation"
    for job in SITE["jobs"].values():
        assert job["concurrency"] == {"group": "publish-docs", "cancel-in-progress": False}
    run = commands(publish)
    order = ["npm ci", "versions.py --dev", "hosts.py upload", "compare_served.py", "hosts.py make-public"]
    assert [run.index(word) for word in order] == sorted(run.index(word) for word in order)


def test_the_trial_damages_three_uploads_and_wants_each_found_out():
    trial = SITE["jobs"]["trial"]
    assert trial["if"] == "github.event_name == 'workflow_dispatch'"
    run = commands(trial)
    assert "versions.py --trial" in run and "make-public" not in run
    assert "altered-page altered-map missing-map" in run
