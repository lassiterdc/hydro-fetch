"""`--check-stores`: a verdict for each store and entry, beside a request that stays the same."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any

import geopandas
import pytest
import yaml
from shapely.geometry import Point, box, shape
from shapely.geometry.base import BaseGeometry

from hydro_fetch.product.record import SIDECAR_SUFFIX
from hydro_fetch.query import command
from hydro_fetch.query.span import CoverageListing

from .test_request import step
from .test_verdict import data, files_listing, registry, resolved, store  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")

ALL_DAYS = "2024-06-10 to 2024-06-14"
REGIONS = json.loads((Path(__file__).parent / "fill_threshold_requests.json").read_text(encoding="utf-8"))["regions"]


def project_data(retain_raw: bool = False, **changes: Any) -> dict[str, Any]:
    return {**data(), "raw_store": "raw", "retain_raw": retain_raw, "stores_file": "stores.yaml", **changes}


def write_estate(
    folder: Path,
    asked: Mapping[str, Any],
    stores: Mapping[str, tuple[str, Path]],
    geometry: BaseGeometry | None = None,
) -> Path:
    """An estate whose one project is `asked` and whose machine file gives each store its root."""
    estate = folder / "estate"
    project = estate / "demo" / "demo"
    project.mkdir(parents=True)
    (project / "fetch.yaml").write_text(yaml.safe_dump(dict(asked), sort_keys=False), encoding="utf-8")
    listed = {name: kind for name, (kind, _) in stores.items()}
    (project / "stores.yaml").write_text(yaml.safe_dump({"stores": listed}, sort_keys=False), encoding="utf-8")
    name = "gages.geojson" if geometry is None else "shape.geojson"
    frame = geopandas.GeoDataFrame(geometry=[geometry or Point(-90.0, 35.0)], crs="EPSG:4326")
    frame.to_file(project / name, driver="GeoJSON")
    (estate / "machines").mkdir()
    roots = {name: str(root) for name, (_, root) in stores.items()}
    (estate / "machines" / "desk.yaml").write_text(
        yaml.safe_dump({"description": "m", "outputs_root": "/out", "stores": roots}), encoding="utf-8"
    )
    return estate


def run(folder: Path, estate: Path, files: CoverageListing, *flags: str) -> tuple[int, Path]:
    folder.mkdir(parents=True, exist_ok=True)
    listed = folder / "radar.json"
    listed.write_text(files.model_dump_json(), encoding="utf-8")
    output = folder / "request.json"
    arguments = ["demo", "demo", "--coverage", str(listed), "--output", str(output)]
    return command.main([*arguments, "--estate", str(estate), "--machine", "desk", *flags]), output


def verdict_of(printed: str, name: str, label: str = "rain") -> str:
    """Return the printed verdict of one store and entry."""
    start = printed.index(f"store {name} (")
    start = printed.index(f"product {label}:", start)
    end = printed.find("\nstore ", start)
    return printed[start : None if end < 0 else end]


def test_each_store_gets_a_verdict_and_the_saved_bytes_are_the_same(tmp_path: Path, registry, capsys):  # noqa: F811
    files = files_listing()
    made = tmp_path / "made"
    product = store(made, resolved(tmp_path / "p", registry, data(), files), files)
    stores = {
        "raw": ("raw-retrieval", tmp_path / "absent"),
        "made": ("derived", made),
        "empty": ("derived", tmp_path / "none"),
    }
    estate = write_estate(tmp_path, project_data(), stores)

    status, plain = run(tmp_path / "plain", estate, files)
    assert status == 0
    assert "store made" not in capsys.readouterr().out
    status, checked = run(tmp_path / "checked", estate, files, "--check-stores")

    assert status == 0
    assert checked.read_bytes() == plain.read_bytes()
    printed = capsys.readouterr().out
    assert printed.index("results digest:") < printed.index("store raw (")
    held = verdict_of(printed, "made")
    assert f"days held: {ALL_DAYS}" in held and str(product) in held and "days missing: none" in held
    empty = verdict_of(printed, "empty")
    assert "days held: none" in empty and f"the store holds no finished product: {ALL_DAYS}" in empty
    assert f"pieces of work: {ALL_DAYS}" in empty
    assert not (tmp_path / "absent").exists() and not (tmp_path / "none").exists()


@pytest.mark.parametrize("full", [False, True], ids=["root-absent", "root-full"])
def test_a_raw_store_that_keeps_nothing_has_no_day_held(tmp_path: Path, registry, capsys, full):  # noqa: F811
    files = files_listing()
    root = tmp_path / "raw"
    if full:
        store(root, resolved(tmp_path / "p", registry, data(), files), files)
        (root / "2024-06-10.nc").write_bytes(b"source")
        (root / f"2024-06-10.nc{SIDECAR_SUFFIX}").write_text("not a record", encoding="utf-8")
    estate = write_estate(tmp_path, project_data(), {"raw": ("raw-retrieval", root)})

    assert run(tmp_path / "r", estate, files, "--check-stores")[0] == 0

    found = verdict_of(capsys.readouterr().out, "raw")
    assert "days held: none" in found and f"raw files are not kept: {ALL_DAYS}" in found
    assert root.exists() is full


def test_a_kept_raw_store_says_that_it_holds_no_product(tmp_path: Path, registry, capsys):  # noqa: F811
    estate = write_estate(tmp_path, project_data(retain_raw=True), {"raw": ("raw-retrieval", tmp_path / "raw")})

    assert run(tmp_path / "r", estate, files_listing(), "--check-stores")[0] == 0

    found = verdict_of(capsys.readouterr().out, "raw")
    assert "days held: none" in found
    assert "judge_raw with its records tells which source files are there" in found


def test_an_entry_that_is_read_is_judged_with_the_margin_of_its_reader(tmp_path: Path, registry, capsys):  # noqa: F811
    files = files_listing()
    made = tmp_path / "made"
    asked = project_data()
    asked["products"]["later"] = {
        "quantity": "rain",
        "input": "rain",
        "class": "grid",
        "timestep": "PT1H",
        "steps": [step("ahead")],
    }
    stores = {"raw": ("raw-retrieval", tmp_path / "raw"), "made": ("derived", made)}
    estate = write_estate(tmp_path, asked, stores)
    store(made, resolved(tmp_path / "p", registry, data(), files), files)

    assert run(tmp_path / "r", estate, files, "--check-stores")[0] == 0

    printed = capsys.readouterr().out
    assert "days held: none" in verdict_of(printed, "made", "rain")
    assert "differs in requested_span: extend the store" in verdict_of(printed, "made", "rain")
    assert verdict_of(printed, "made", "later")


def test_an_unreadable_record_is_reported_after_the_request_is_saved(tmp_path: Path, registry, capsys):  # noqa: F811
    files = files_listing()
    made = tmp_path / "made"
    product = store(made, resolved(tmp_path / "p", registry, data(), files), files)
    Path(f"{product}{SIDECAR_SUFFIX}").write_text("not a record", encoding="utf-8")
    stores = {"raw": ("raw-retrieval", tmp_path / "raw"), "made": ("derived", made)}
    estate = write_estate(tmp_path, project_data(), stores)

    status, output = run(tmp_path / "r", estate, files, "--check-stores")

    assert status == 3
    assert output.is_file()
    assert str(product) in capsys.readouterr().err


@pytest.mark.parametrize("stored", REGIONS, ids=[item["region"] for item in REGIONS])
def test_the_recorded_later_requests_against_a_store_of_each_kind(tmp_path: Path, registry, capsys, stored):  # noqa: F811
    """A verdict never accepts a request the record puts outside; any other difference is printed."""
    area = box(-130.0, 20.0, -60.0, 55.0).wkt
    files = files_listing(first=date.fromisoformat("2024-06-09"), last=date.fromisoformat("2024-06-12"), area=area)
    location: dict[str, Any] = {
        "location": {"polygon": "shape.geojson"},
        "time": {"first": "2024-06-10", "last": "2024-06-10"},
    }
    geometry = shape(stored["shape"])
    stores = {"raw": ("raw-retrieval", tmp_path / "raw")}
    for kind in ("shape", "rectangle"):
        stores[kind] = ("derived", tmp_path / kind)
        frame = geopandas.GeoDataFrame(geometry=[geometry], crs="EPSG:4326")
        asked = {**data(), **location, "extent": kind}
        made = resolved(tmp_path / f"made-{kind}", registry, asked, files, files={"shape.geojson": frame})
        store(tmp_path / kind, made, files)

    differences = []
    for later in stored["requests"]:
        folder = tmp_path / later["name"]
        estate = write_estate(folder, project_data(**location, extent="shape"), stores, shape(later["geometry"]))
        assert run(folder, estate, files, "--check-stores")[0] == 0
        printed = capsys.readouterr().out
        for kind, recorded in (("shape", later["in_shape"]), ("rectangle", later["in_rectangle"])):
            served = "days held: 2024-06-10\n" in verdict_of(printed, kind)
            if served is not recorded:
                differences.append(f"{stored['region']} {later['name']} from the {kind}: recorded {recorded}")
                assert not served, differences[-1]
    with capsys.disabled():
        print(*differences, sep="\n", end="\n" if differences else "")
