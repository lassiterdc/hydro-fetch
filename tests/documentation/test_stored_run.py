"""A made-up page that retrieves stored files, run in a real environment."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "docs"))

import run_pages  # noqa: E402

PAGE = """# Rain

```python
from datetime import UTC, date, datetime

from hydro_fetch.acquisition.claim import claimed
from hydro_fetch.acquisition.look_up import look_up
from hydro_fetch.acquisition.retrieve import retrieve_unit
from hydro_fetch.acquisition.source import adapter_for

adapter = adapter_for("mrms_v12")
day = date(2023, 10, 10)
_, found = look_up(adapter, day, day, root="store", run="page", folder="found", now=datetime.now(UTC))
unit = {
    "dataset": "mrms_v12",
    "unit": adapter.unit_of(found.files[0]),
    "files": [item.to_data() for item in found.files],
    "most_bytes": sum(item.length for item in found.files),
}
with claimed("store", "page"):
    record = retrieve_unit(adapter, unit, root="store", run="page", job="page", keep=True)
print(len(record.files), record.files[0].address.partition(":")[0])
```
"""


def test_a_page_that_read_stored_files_says_that_its_results_are_a_trial(tmp_path: Path):
    wheels = tmp_path / "wheel"
    subprocess.run(["uv", "build", "--quiet", "--wheel", "--out-dir", str(wheels), str(ROOT)], check=True)
    (wheel,) = wheels.glob("*.whl")
    copy = tmp_path / "copy"
    copy.mkdir()
    (copy / "rain.md").write_text(PAGE, encoding="utf-8")
    # The root is this checkout, for its lock file; the page stands in the copy alone.
    _, origins = run_pages.run(ROOT, copy, [{"page": "rain.md"}], wheel, ROOT / "scripts" / "docs" / "stored")
    written = (copy / "rain.md").read_text(encoding="utf-8")
    assert "```text\n3 stored-files\n```" in written
    assert written.count(run_pages.TRIAL) == 1
    assert origins == {"rain.md": "stored"}
