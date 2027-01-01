"""The comment that the workflow of changes makes from a list too long for one comment."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "reference-changes.yml"


def comment_of(root: Path, report: str) -> str:
    """Run the step that makes the comment on a list, and give what it made."""
    steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["reference-changes"]["steps"]
    [script] = [step["run"] for step in steps if "GITHUB_STEP_SUMMARY" in step.get("run", "")]
    reports = root / "build" / "reports"
    reports.mkdir(parents=True)
    (reports / "reference-changes-a-b.md").write_text(report, encoding="utf-8")
    env = os.environ | {"GITHUB_STEP_SUMMARY": str(root / "summary")}
    subprocess.run(["bash", "-e", "-c", script], cwd=root, env=env, check=True)
    return (reports / "comment.md").read_bytes().decode("utf-8")


def test_a_list_too_long_for_a_comment_says_that_it_is_cut(tmp_path):
    short = "- reference/record.md: `1` → `2`\n"
    assert comment_of(tmp_path / "short", short) == short

    lines = [f"- reference/record.md, record:field-{number}: `old` → `new`" for number in range(3000)]
    comment = comment_of(tmp_path / "long", "\n".join(lines) + "\n")

    assert len(comment) <= 65536
    last = comment.rstrip().splitlines()[-1]
    assert last not in lines and not any(line.startswith(last) for line in lines), "the cut list ends without a word"
