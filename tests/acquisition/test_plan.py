"""The plan: each needed file in one unit with its size, and equal bytes for equal inputs."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from hydro_fetch.acquisition.look_up import look_up
from hydro_fetch.acquisition.plan import make_plan, write_plan
from hydro_fetch.acquisition.transfer import LocalSource
from hydro_fetch.failures import ConfigurationError
from hydro_fetch.query.request import resolve_request
from tests.query.test_request import entry, fetch, project

from . import made_up

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")

DAYS = [date(2024, 6, 10), date(2024, 6, 11)]


def test_each_needed_file_is_in_one_unit_and_equal_inputs_give_equal_bytes(tmp_path: Path):
    registry = made_up.registry(tmp_path / "registry")
    for offset in range(-1, 4):
        folder = tmp_path / "source" / (DAYS[0] + timedelta(days=offset)).isoformat()
        folder.mkdir(parents=True)
        for hour in range(2):
            (folder / f"{hour:02}.bin").write_bytes(b"x" * (hour + 1))
    adapter = made_up.MadeUp(LocalSource(tmp_path / "source"))
    listing, found = look_up(
        adapter,
        date(2024, 6, 9),
        date(2024, 6, 12),
        root=tmp_path / "raw",
        run="one",
        folder=tmp_path / "out",
        now=datetime(2024, 7, 1, tzinfo=UTC),
        registry=registry,
    )
    two = {"rain": entry(datasets=["made_up"]), "again": entry(datasets=["made_up"])}
    data = fetch(time={"first": "2024-06-10", "last": "2024-06-11"}, products=two)
    request = resolve_request(project(tmp_path, data, registry), [listing], registry=registry)

    plan = make_plan(request, [found], {"rain": DAYS, "again": DAYS[:1]}, adapter_of=lambda _: adapter)

    assert [(unit["unit"], unit["days"], unit["most_bytes"]) for unit in plan["units"]] == [
        ("made_up-20240610", ["2024-06-10"], 3),
        ("made_up-20240611", ["2024-06-11"], 3),
        ("made_up-20240612", ["2024-06-12"], 3),
    ]
    names = [file["name"] for unit in plan["units"] for file in unit["files"]]
    assert names == [f"2024-06-{d}/{h:02}.bin" for d in (10, 11, 12) for h in range(2)]
    other = make_plan(request, [found], {"again": DAYS[:1], "rain": DAYS[::-1]}, adapter_of=lambda _: adapter)
    write_plan(plan, tmp_path / "one.json")
    write_plan(other, tmp_path / "two.json")
    assert (tmp_path / "one.json").read_bytes() == (tmp_path / "two.json").read_bytes()

    with pytest.raises(ConfigurationError, match="no look-up is given"):
        make_plan(request, [], {"rain": DAYS}, adapter_of=lambda _: adapter)
    with pytest.raises(ConfigurationError, match="outside the saved span"):
        make_plan(request, [found], {"rain": [date(2024, 6, 13)]}, adapter_of=lambda _: adapter)
