"""Reviewer tests: days that are no gapless run, and a range of days that holds no product."""

from __future__ import annotations

from datetime import date

import pytest

from hydro_fetch.failures import ConfigurationError
from hydro_fetch.normalization import command
from tests.normalization.test_command import DAYS, HOURS, arguments
from tests.normalization.test_normalize import World

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")


def test_days_with_a_gap_do_not_give_a_product_that_calls_the_gap_absent_in_the_source(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch)
    for day in DAYS:
        world.grib("mrms_v12", day, HOURS)
    request = world.request("mrms_v12", DAYS[0], DAYS[-1], world.listing("mrms_v12", DAYS[0], DAYS[-1]))

    # The source has the middle day and it was retrieved; it is only left out of `days`.
    with pytest.raises(ConfigurationError):
        world.make(request, [DAYS[0], DAYS[-1]], tmp_path / "p.zarr")
    assert not (tmp_path / "p.zarr").exists()


@pytest.mark.parametrize(
    "span",
    [("--first", "2024-01-03", "--last", "2024-01-01"), ("--first", f"{date(2025, 1, 1)}")],
    ids=["reversed", "after-the-entry"],
)
def test_the_command_does_not_succeed_silently_on_a_range_without_a_product(tmp_path, monkeypatch, span):
    world = World(tmp_path, monkeypatch)
    for day in DAYS:
        world.grib("mrms_v12", day, HOURS)

    assert command.main([*arguments(world, tmp_path), *span]) == 1
