"""The reviewer's case: what a failed download left on disk is removed by the deletion."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.orchestration.stand_ins import Bench


@pytest.mark.parametrize("broken", [False, True], ids=["deletion", "control: no deletion"])
def test_the_deletion_removes_what_a_failed_download_left(tmp_path: Path, broken: bool):
    bench = Bench(tmp_path, {"pair": 10000})
    # The first file, of 6,000 bytes, is whole on disk when the second one is refused.
    bench.prepare([bench.unit("pair", size=8000, fail_delete=broken)], [bench.task("t", ["pair"])]).run()
    states = bench.states()
    assert states["fetch-pair"] == "failed" and states["make-t"] == "not_possible" and bench.records() == 0
    assert states["delete-pair"] == ("failed" if broken else "done")
    assert bench.peak >= 6000 and len(bench.raw()) == int(broken)
