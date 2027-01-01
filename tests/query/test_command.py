"""The command: what it saves and prints, its statuses, and that a refused run leaves no file."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any

import geopandas
import pytest
import yaml
from shapely.geometry import Point

from hydro_fetch.query import command, request
from hydro_fetch.query.request import read_request

from .test_request import fetch, listing, registry_with

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")


def write_estate(folder: Path, data: Mapping[str, Any], *, point: tuple[float, float] = (-90.0, 35.0)) -> Path:
    """An estate whose one project is `data` and whose stores have roots that do not exist."""
    estate = folder / "estate"
    project = estate / "demo" / "demo"
    project.mkdir(parents=True)
    (project / "fetch.yaml").write_text(yaml.safe_dump(dict(data), sort_keys=False), encoding="utf-8")
    (project / "stores.yaml").write_text("stores: {mrms_raw: raw-retrieval}\n", encoding="utf-8")
    geopandas.GeoDataFrame(geometry=[Point(*point)], crs="EPSG:4326").to_file(
        project / "gages.geojson", driver="GeoJSON"
    )
    (estate / "machines").mkdir()
    (estate / "machines" / "desk.yaml").write_text(
        f"description: m\noutputs_root: /out\nstores: {{mrms_raw: {folder / 'absent'}}}\n", encoding="utf-8"
    )
    return estate


def coverage(folder: Path, **changes: Any) -> Path:
    path = folder / "radar.json"
    path.write_text(listing(**changes).model_dump_json(), encoding="utf-8")
    return path


def arguments(estate: Path, listed: Path, output: Path) -> list[str]:
    estate_args = ["--estate", str(estate), "--machine", "desk"]
    return ["demo", "demo", "--coverage", str(listed), "--output", str(output), *estate_args]


@pytest.fixture
def registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    found = registry_with(tmp_path / "registry")
    monkeypatch.setattr(request, "load_registry", lambda: found)
    return found


def with_stores(**changes: Any) -> dict[str, Any]:
    return fetch(raw_store="mrms_raw", stores_file="stores.yaml", **changes)


def test_the_request_is_saved_and_printed_although_no_store_exists(tmp_path: Path, registry, capsys):
    estate = write_estate(tmp_path, with_stores(lost_days=[{"dataset": "radar", "day": "2024-06-11"}]))
    output = tmp_path / "request.json"

    status = command.main(arguments(estate, coverage(tmp_path), output))

    assert status == 0
    saved = read_request(output)
    assert output.read_bytes() == saved.to_bytes()
    assert not (tmp_path / "request.json.tmp").exists()
    assert not (tmp_path / "absent").exists()
    printed = capsys.readouterr().out
    for expected in (
        "product rain: rain, rainfall, PT1H",
        "days: asked 2024-06-10 to 2024-06-12",
        "datasets: radar 1",
        "days not published: none",
        "listed days of radar left out: 2024-06-11",
        "wanted results: none",
        "sets: none",
        f"products digest: {saved.products_digest}",
        f"results digest: {saved.results_digest}",
    ):
        assert expected in printed


def test_steps_are_printed_with_every_setting_and_unpublished_days_as_runs(tmp_path: Path, registry, capsys):
    data = with_stores()
    data["products"]["rain"]["steps"] = [{"decision": "estimator", "option": "ratio", "settings": {"upper": 20}}]
    estate = write_estate(tmp_path, data)
    listed = coverage(tmp_path, published_to=date(2024, 6, 10))

    assert command.main(arguments(estate, listed, tmp_path / "request.json")) == 0

    printed = capsys.readouterr().out
    assert 'estimator=ratio {"count": 1, "upper": 20.0}' in printed
    assert "days not published: 2024-06-11 to 2024-06-12" in printed


def test_the_command_does_not_load_the_verdict(tmp_path: Path):
    estate = write_estate(tmp_path, with_stores())
    output = tmp_path / "request.json"
    registry_with(tmp_path / "registry")
    script = (
        "import sys\n"
        "from hydro_fetch.product.options import load_registry\n"
        "from hydro_fetch.query import command, request\n"
        "found = load_registry(sys.argv[1])\n"
        "request.load_registry = lambda: found\n"
        "status = command.main(sys.argv[2:])\n"
        "assert 'hydro_fetch.query.verdict' not in sys.modules\n"
        "raise SystemExit(status)\n"
    )
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            script,
            str(tmp_path / "registry" / "registry.yaml"),
            *arguments(estate, coverage(tmp_path), output),
        ],
        capture_output=True,
        text=True,
    )

    assert done.returncode == 0, done.stderr
    assert output.is_file()


@pytest.mark.parametrize(
    ("data", "listed", "point", "status", "said"),
    [
        ({"retain_raw": "yes"}, {}, (-90.0, 35.0), 1, "retain_raw"),
        ({}, {"last": date(2024, 6, 11)}, (-90.0, 35.0), 1, "2024-06-12"),
        ({}, {}, (0.0, 0.0), 3, "rain"),
    ],
    ids=["wrong-file", "listing-lacks-a-day", "region-outside-grid"],
)
def test_a_refused_run_names_the_fault_and_leaves_no_file(
    tmp_path: Path, registry, capsys, data, listed, point, status, said
):
    estate = write_estate(tmp_path, {**with_stores(), **data}, point=point)
    output = tmp_path / "request.json"

    assert command.main(arguments(estate, coverage(tmp_path, **listed), output)) == status

    assert said in capsys.readouterr().err
    assert not output.exists()
    assert not (tmp_path / "request.json.tmp").exists()


def test_a_listing_that_cannot_be_read_and_an_output_that_cannot_be_written(tmp_path: Path, registry, capsys):
    estate = write_estate(tmp_path, with_stores())
    broken = tmp_path / "broken.json"
    broken.write_text("{}", encoding="utf-8")

    assert command.main(arguments(estate, broken, tmp_path / "request.json")) == 1
    assert "broken.json" in capsys.readouterr().err
    assert not (tmp_path / "request.json").exists()

    taken = tmp_path / "taken"
    taken.mkdir()
    assert command.main(arguments(estate, coverage(tmp_path), taken)) == 1
    assert "cannot be saved" in capsys.readouterr().err
    assert not (tmp_path / "taken.tmp").exists()


def test_a_missing_argument_ends_with_the_status_of_configuration(capsys):
    with pytest.raises(SystemExit) as caught:
        command.main(["demo", "demo"])

    assert caught.value.code == 1
    assert "--coverage" in capsys.readouterr().err
