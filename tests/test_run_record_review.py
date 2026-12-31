"""Review cases for the record of a run."""

from __future__ import annotations

from pathlib import Path

from tests.test_run_record import PASSING, Checkout


def test_a_rerun_of_the_last_failures_is_not_whole(tmp_path: Path) -> None:
    """A run that pytest narrows without reporting a deselection must not read ``whole: yes``.

    Class: options that keep a file from being collected, here ``--lf``. pytest skips a file that had
    no failure, so its tests are in neither ``tests`` nor ``left_out``. The record would claim the run
    ranged over every test after running only the earlier failures.
    Killed by: dropping the check of the last-failed option from ``ranges_over_all_tests``.
    """
    checkout = Checkout(tmp_path)
    checkout.write(test_a=PASSING, test_b="def test_b(): assert False\n")
    # The settings turn the cache off; -o addopts= brings it, and --lf, back.
    assert checkout.run("-o", "addopts=")[0] == 1
    checkout.write(test_b="def test_b(): pass\n")

    status, _, record = checkout.run("-o", "addopts=", "--lf")

    assert status == 0
    assert record["tests"].splitlines() == ["tests/test_b.py::test_b"]
    assert record["whole"] == "no"
