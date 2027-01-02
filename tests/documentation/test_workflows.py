"""What the workflows and the configuration of Read the Docs do with the site."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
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


def test_the_lines_of_read_the_docs_build_the_site(tmp_path):
    """The lines of the file, in a copy of the checkout with one small page in place of its pages."""
    copy = tmp_path / "checkout"
    tracked = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, check=True, capture_output=True, text=True).stdout
    for name in filter(None, tracked.split("\0")):
        if name.startswith("docs/") and name.endswith(".md") or not (ROOT / name).is_file():
            continue
        (copy / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, copy / name)
    (copy / "docs" / "by_hand.yaml").unlink(missing_ok=True)
    (copy / "docs" / "index.md").write_text(
        "# Start\n\n<!-- passage: start\nsystem: product\nrelies: nothing\nbecause: a test\n-->\n\n"
        "```python\nimport hydro_fetch\n```\n",
        encoding="utf-8",
    )
    (copy / "docs" / "pages.yaml").write_text("- {page: index.md, title: Home}\n", encoding="utf-8")
    (copy / "docs" / "moved.yaml").write_text("{}\n", encoding="utf-8")
    for name in ("README.md", "CONTRIBUTING.md"):
        (copy / name).write_text("# Text\n", encoding="utf-8")
    git = ["git", "-C", str(copy), "-c", "user.name=a", "-c", "user.email=a@b", "-c", "commit.gpgsign=false"]
    for command in (["init", "-q"], ["add", "-A"], ["commit", "-q", "--no-verify", "-m", "one"]):
        subprocess.run([*git, *command], check=True)

    jobs = yaml.safe_load((ROOT / ".readthedocs.yaml").read_text(encoding="utf-8"))["build"]["jobs"]
    lines = [*jobs["create_environment"], *jobs["install"], *jobs["build"]["html"]]
    env = {name: value for name, value in os.environ.items() if name != "VIRTUAL_ENV"}
    env |= {"READTHEDOCS_VIRTUALENV_PATH": str(tmp_path / "env"), "READTHEDOCS_OUTPUT": str(tmp_path / "out")}
    subprocess.run(["bash", "-e", "-c", "\n".join(lines)], cwd=copy, env=env, check=True)

    assert (tmp_path / "out" / "html" / "index.html").is_file()
    record = json.loads((copy / "build" / "docs" / "record.json").read_text(encoding="utf-8"))
    assert record["wheel"] and [step["outcome"] for step in record["steps"]] == ["passed"]
