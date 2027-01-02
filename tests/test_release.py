"""The gate of `publish.yml`, and the steps of it that scripts/release.py takes."""

from __future__ import annotations

import hashlib
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
_spec = importlib.util.spec_from_file_location("release", ROOT / "scripts/release.py")
assert _spec is not None and _spec.loader is not None
release = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(release)

CONDITIONS = ("conditions", "checks", "equivalence", "documentation", "files")
UPLOADS = {"testpypi", "pypi", "release", "trial-release"}


def workflow(name: str) -> dict:
    return yaml.safe_load((ROOT / ".github/workflows" / name).read_text(encoding="utf-8"))["jobs"]


JOBS = workflow("publish.yml")


def commands(job: dict) -> str:
    return "\n".join(step.get("run", "") for step in job.get("steps", []))


def started(trial: bool, broken: str | None = None, result: str = "failure") -> set[str]:
    """The jobs GitHub starts and finishes: one starts when all it needs passed and its `if` holds."""
    results: dict[str, str] = {}
    while len(results) < len(JOBS):
        for name, job in JOBS.items():
            needs = job.get("needs", [])
            if name in results or any(need not in results for need in needs):
                continue
            wanted = job.get("if")
            holds = {
                None: True,
                "needs.conditions.outputs.trial == 'false'": not trial,
                "needs.conditions.outputs.trial == 'true'": trial,
            }[wanted]
            if any(results[need] != "success" for need in needs) or not holds:
                results[name] = "skipped"
            else:
                results[name] = result if name == broken else "success"
    return {name for name, outcome in results.items() if outcome == "success"}


def test_a_trial_and_a_release_take_their_own_way():
    assert started(trial=True) == {*CONDITIONS, "testpypi", "install", "trial-release", "trial-site"}
    assert started(trial=False) == {*CONDITIONS, "testpypi", "install", "pypi", "release", "site"}


@pytest.mark.parametrize("result", ["failure", "skipped"])
@pytest.mark.parametrize("condition", CONDITIONS)
def test_no_upload_and_no_approval_without_every_condition(condition, result):
    for trial in (True, False):
        reached = started(trial, broken=condition, result=result)
        assert not reached & UPLOADS
        assert not any(JOBS[name].get("environment") for name in reached)


def test_every_job_states_what_it_waits_for_and_runs_only_after_success():
    for name, job in JOBS.items():
        assert "continue-on-error" not in str(job) and "always()" not in str(job), name
        if name not in CONDITIONS:
            assert set(CONDITIONS) <= set(job["needs"]), name
    assert not JOBS["conditions"].get("needs") and "download-artifact" not in str(JOBS["conditions"])
    assert {"conditions", "checks"} <= set(JOBS["files"]["needs"])
    assert JOBS["checks"]["uses"] == "./.github/workflows/checks.yml"
    assert 'check_statements.py --tag "$GITHUB_REF_NAME" --files dist' in commands(JOBS["files"])


def test_the_reading_of_the_pages_stands_before_any_approval():
    assert 'reading.py check --tag "$GITHUB_REF_NAME"' in commands(JOBS["conditions"])


def test_one_job_builds_the_files_and_every_later_job_takes_them():
    every = {**JOBS, **{f"checks/{name}": job for name, job in workflow("checks.yml").items()}}
    builds = ("check.py package", "check_package.py", "uv build", "-m build")
    assert [name for name, job in every.items() if any(word in commands(job) for word in builds)] == ["checks/package"]
    for name in ("files", "testpypi", "install", "pypi", "release", "trial-release"):
        taken = [step.get("with", {}) for step in JOBS[name]["steps"] if "download-artifact" in step.get("uses", "")]
        assert {"name": "package-files", "path": "dist/"} in taken, name
    for name in ("testpypi", "pypi"):
        upload = JOBS[name]["steps"][-1]
        assert upload["with"]["packages-dir"] == "upload/" and "release.py compare" in commands(JOBS[name])
    for name in ("release", "trial-release"):
        assert "dist/*.whl dist/*.tar.gz dist/SHA256SUMS uv.lock" in commands(JOBS[name])


def test_a_second_start_can_store_its_test_reports_but_not_other_package_files():
    """A stored name is taken once, so a second start of a failed test job has to replace its report."""
    uploads = {
        step["with"]["name"]: step["with"].get("overwrite", False)
        for job in workflow("checks.yml").values()
        for step in job.get("steps", [])
        if "upload-artifact" in step.get("uses", "")
    }
    assert uploads.pop("package-files") is False
    assert uploads and all(uploads.values()), uploads


def git(root: Path, *args: str) -> None:
    command = ["git", "-c", "user.name=t", "-c", "user.email=t@example.org", "-c", "commit.gpgsign=false", *args]
    subprocess.run(command, cwd=root, check=True, capture_output=True)


def test_only_a_version_tag_on_main_passes(tmp_path, monkeypatch, capsys):
    for name in list(os.environ):
        if name.startswith(("GIT_", "GITHUB_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setattr(release, "ROOT", tmp_path)
    git(tmp_path, "init", "-q")
    git(tmp_path, "commit", "-q", "--allow-empty", "-m", "main")
    git(tmp_path, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(tmp_path, "tag", "v0.2.0rc1")
    git(tmp_path, "tag", "v0.2")
    git(tmp_path, "commit", "-q", "--allow-empty", "-m", "elsewhere")
    git(tmp_path, "tag", "v0.3.0")
    assert release.main(["conditions", "--tag", "v0.2.0rc1"]) == 0
    assert "trial=true" in capsys.readouterr().out
    assert release.main(["conditions", "--tag", "v0.3.0"]) == 1
    assert release.main(["conditions", "--tag", "v0.2"]) == 1


def stored(folder: Path) -> dict[str, str]:
    folder.mkdir()
    sums = {}
    for name in ("hydro_fetch-0.2.0-py3-none-any.whl", "hydro_fetch-0.2.0.tar.gz"):
        (folder / name).write_text(name, encoding="utf-8")
        sums[name] = hashlib.sha256(name.encode()).hexdigest()
    (folder / "SHA256SUMS").write_text("".join(f"{digest}  {name}\n" for name, digest in sums.items()))
    return sums


def test_a_second_start_passes_over_equal_files_and_stops_at_another(tmp_path, monkeypatch):
    sums = stored(tmp_path / "dist")
    wheel, source = sums
    listed: dict[str, str] = {}
    monkeypatch.setattr(release, "listed_files", lambda site, version: listed)

    def compare(upload: str) -> tuple[int, list[str]]:
        arguments = ["compare", "--site", "pypi", "--tag", "v0.2.0", "--files", str(tmp_path / "dist")]
        status = release.main([*arguments, "--upload", str(tmp_path / upload)])
        return status, sorted(path.name for path in (tmp_path / upload).glob("*"))

    assert compare("first") == (0, sorted(sums))
    listed[wheel] = sums[wheel]
    assert compare("second") == (0, [source])
    listed[source] = sums[source]
    assert compare("third") == (0, [])
    listed[source] = "0" * 64
    assert compare("other")[0] == 1
    listed.clear()
    listed["hydro_fetch-0.2.0-py2-none-any.whl"] = "0" * 64
    assert compare("foreign")[0] == 1


@pytest.mark.parametrize("damage", ["changed", "file gone", "all gone"])
def test_stored_files_that_are_changed_or_gone_are_refused(tmp_path, damage):
    folder = tmp_path / "dist"
    wheel, source = stored(folder)
    assert release.main(["checksums", "--files", str(folder)]) == 0
    if damage == "changed":
        (folder / wheel).write_text("another", encoding="utf-8")
    else:
        for name in [source] if damage == "file gone" else [wheel, source, "SHA256SUMS"]:
            (folder / name).unlink()
    assert release.main(["checksums", "--files", str(folder)]) == 1


def report(folder: Path, verdict: str, whole: str) -> None:
    folder.mkdir(parents=True)
    properties = {"verdict": verdict, "whole": whole, "skipped": "tests/a.py::test_b: no&#10;tests/a.py::test_c: why"}
    entries = "".join(f'<property name="{name}" value="{value}"/>' for name, value in properties.items())
    (folder / "tests.xml").write_text(
        f"<testsuites><testsuite><properties>{entries}</properties></testsuite></testsuites>"
    )


def test_the_notes_name_what_is_left_out_and_need_a_whole_run_that_passed(tmp_path):
    report(tmp_path / "good/test-report-3.11", "pass", "yes")
    (tmp_path / "good/test-report-corpus").mkdir()
    (tmp_path / "good/test-report-corpus/locked.xml").write_text(
        '<testsuites><testsuite><testcase classname="tests.d" name="test_e"><skipped message="no data"/>'
        "</testcase></testsuite></testsuites>"
    )
    target = tmp_path / "notes.md"
    arguments = ["notes", "--tag", "v0.2.0rc1", "--output", str(target), "--reports"]
    assert release.main([*arguments, str(tmp_path / "good")]) == 0
    text = target.read_text(encoding="utf-8")
    assert "trial" in text and "- acquisition: " in text and "- `tests/a.py::test_c: why`" in text
    assert "- estate: " not in text
    assert "- `tests/d.py::test_e - no data`" in text
    for verdict, whole in (("fail", "yes"), ("pass", "no")):
        report(tmp_path / f"{verdict}-{whole}", verdict, whole)
        assert release.main([*arguments, str(tmp_path / f"{verdict}-{whole}")]) == 1
    assert release.main(["record", "--reports", str(tmp_path / "absent")]) == 1
