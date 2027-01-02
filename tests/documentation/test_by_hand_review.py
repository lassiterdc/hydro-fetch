"""Reviewer tests of the record of the steps run by hand."""

from __future__ import annotations

import pytest

from tests.documentation.test_by_hand import BOTH, by_hand, check, root, run, run_pages  # noqa: F401

# The run of the pages reads README.md without its passage marks, so the mark `by-hand` above one counts.
README = """# Tool

<!-- by-hand: third, needs: cluster -->
<!-- passage: container
     system: query
     relies: nothing
     because: it shows a command
-->
```bash
apptainer version
```
"""


def test_a_step_of_the_readme_that_the_run_counts_as_by_hand_needs_a_record(root):  # noqa: F811
    run(root, BOTH)
    (root / "README.md").write_text(README, encoding="utf-8")
    (root / "copy").mkdir()
    records, _ = run_pages.run(root, root / "copy", [], None, None)
    assert {"page": "README.md", "name": "third", "outcome": "not run", "by": "person"} in records
    with pytest.raises(by_hand.RefusedError, match="`third` has no run by hand"):
        check(root)
