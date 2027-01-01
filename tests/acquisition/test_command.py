"""The commands from a look-up to a deletion over a recorded listing, and their exit statuses."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hydro_fetch.acquisition import command
from hydro_fetch.acquisition.claim import claim_store
from hydro_fetch.acquisition.sources.mrms_amazon import MrmsTwoMinute
from hydro_fetch.acquisition.transfer import S3Source
from hydro_fetch.product.options import load_registry
from hydro_fetch.query.request import resolve_request
from hydro_fetch.query.span import CoverageListing
from tests.query.test_request import entry, fetch, project

from ._server import S3View, Server

PREFIX = "CONUS/PrecipRate_00.00/20240610/MRMS_PrecipRate_00.00_20240610-"
KEYS = [f"{PREFIX}000000.grib2.gz", f"{PREFIX}000200.grib2.gz"]


@pytest.fixture
def bucket(monkeypatch):
    view = S3View("noaa-mrms-pds", {key: key.encode() for key in KEYS})
    with Server(view) as server:
        monkeypatch.setattr(
            MrmsTwoMinute,
            "make_source",
            lambda self: S3Source("noaa-mrms-pds", region="us-east-1", endpoint_url=server.url),
        )
        yield view


def test_look_up_plan_fetch_and_delete(tmp_path: Path, bucket, capsys):
    raw, out = str(tmp_path / "raw"), tmp_path / "out"
    store = ["--root", raw, "--run", "one"]
    look = ["look-up", "mrms_v12", "--first", "2024-06-10", "--last", "2024-06-10", "--output", str(out), *store]
    assert command.main(look) == 0

    registry = load_registry()
    coverage = CoverageListing.model_validate_json((out / "mrms_v12.coverage.json").read_bytes())
    data = fetch(
        time={"first": "2024-06-10", "last": "2024-06-10"},
        products={"rain": entry(quantity="rainfall_rate", datasets=["mrms_v12"], timestep="PT2M")},
    )
    resolve_request(project(tmp_path, data, registry), [coverage], registry=registry).save(out / "request.json")
    plan = out / "plan.json"
    assert (
        command.main(
            [
                "plan",
                "--request",
                str(out / "request.json"),
                "--found",
                str(out / "mrms_v12.found.json"),
                "--output",
                str(plan),
            ]
        )
        == 0
    )
    (unit,) = json.loads(plan.read_bytes())["units"]
    assert [item["name"] for item in unit["files"]] == KEYS

    fetching = ["fetch", "--plan", str(plan), *store]
    assert command.main(fetching) == 1  # the store is not claimed
    claim_store(raw, "one")
    gone = bucket.objects.pop(KEYS[1])
    capsys.readouterr()
    assert command.main(fetching) == 2
    said = capsys.readouterr().err
    assert KEYS[1] in said and "404" in said and KEYS[0] not in said

    bucket.objects[KEYS[1]] = gone
    assert command.main(fetching) == 0
    files = lambda: [path for path in (tmp_path / "raw" / "runs").rglob("*") if path.is_file()]  # noqa: E731
    assert len(files()) == 2
    assert command.main(["delete", "--plan", str(plan), "--unit", unit["unit"], *store]) == 0
    assert files() == []


@pytest.mark.parametrize(
    "arguments",
    [
        ["look-up", "nobody", "--first", "2024-06-10", "--last", "2024-06-10"],
        ["look-up", "mrms_v12", "--first", "June", "--last", "2024-06-10"],
        ["look-up", "mrms_v12"],
    ],
)
def test_a_failure_of_configuration_exits_with_1(tmp_path: Path, arguments: list[str]):
    rest = ["--output", str(tmp_path), "--root", str(tmp_path / "raw"), "--run", "one"]
    assert command.main([*arguments, *rest]) == 1
