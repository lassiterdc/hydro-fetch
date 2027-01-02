"""Review of the gate for a release: which steps count for the pages of a version."""

from __future__ import annotations

from .test_ready import INDEX, Stored


def test_a_step_of_the_readme_does_not_stand_for_a_step_of_the_pages(tmp_path):
    stored = Stored(tmp_path, "0.2.0")
    (stored.root / "docs" / "index.md").write_text(INDEX.partition("```")[0] + "No step.\n", encoding="utf-8")
    readme = "# Readme\n\n```python\nprint(3)\n```\n"
    (stored.root / "README.md").write_text(readme, encoding="utf-8")
    line = readme.split("\n").index("```python") + 1
    step = {"page": "README.md", "name": f"line {line}", "outcome": "passed", "by": "run"}
    stored.write(stored.record() | {"steps": [step], "pages": {"index.md": "none", "plain.md": "none"}})
    # No page of the version has a step that the run carried out.
    assert "the run carried out no step" in stored.problems()
