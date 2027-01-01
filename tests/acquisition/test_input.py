"""The description of an input, opening it through a reader, and the exact cut to a rectangle."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest
import xarray as xr
from xarray.backends.netCDF4_ import NetCDF4ArrayWrapper
from xarray.backends.zarr import ZarrArrayWrapper

from hydro_fetch.acquisition.input import (
    Input,
    InputDescription,
    InputError,
    InputFile,
    OutsideGrid,
    cut,
    open_input,
    touched_cells,
)
from hydro_fetch.acquisition.records import RetrievalRecord, RetrievedFile, append
from hydro_fetch.product.grid import Grid

LIMIT = 1_000_000
DAY = "2026-12-29"
SRC = Path(__file__).resolve().parents[2] / "src"


def exact_edge(first: float, step: float, k: int) -> float:
    """The double nearest to the exact grid edge a half cell before cell index ``k``."""
    f = Fraction(first).limit_denominator(LIMIT)
    s = Fraction(step).limit_denominator(LIMIT)
    return float(f + (Fraction(k) - Fraction(1, 2)) * s)


def rising(first: float, step: float, n: int) -> np.ndarray:
    return first + step * np.arange(n, dtype=np.float64)


def coordinates_only(
    x: np.ndarray,
    y: np.ndarray,
    *,
    x_name: str = "longitude",
    y_name: str = "latitude",
    crs: str | None = "EPSG:4326",
) -> xr.Dataset:
    ds = xr.Dataset(coords={y_name: y, x_name: x})
    if crs is not None:
        ds = ds.rio.write_crs(crs)
    return ds


def with_rain(x: np.ndarray, y: np.ndarray) -> xr.Dataset:
    rain = np.arange(x.size * y.size, dtype=np.float64).reshape(y.size, x.size)
    ds = xr.Dataset(
        {"rain": (("latitude", "longitude"), rain)},
        coords={"latitude": y, "longitude": x},
    )
    return ds.rio.write_crs("EPSG:4326")


def make_facts(rel: str, data: bytes = b"", *, days: tuple[str, ...] = (DAY,)) -> RetrievedFile:
    return RetrievedFile(
        name=Path(rel).name,
        address=f"https://example.invalid/{Path(rel).name}",
        retrieved_at="2026-12-29T20:00:00Z",
        length=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        mark='"m1"',
        days=days,
        area="conus",
        path=rel,
    )


def write_record(
    root: Path, archive: str, number: int, files: tuple[RetrievedFile, ...], unit: str = "u1"
) -> RetrievalRecord:
    entry = RetrievalRecord(
        archive=archive,
        unit=unit,
        claim=1,
        run="run-a",
        job="job-a",
        kept=True,
        previous=None,
        files=files,
    )
    append(root, archive, entry, number)
    return entry


def test_rectangle_inside_one_cell_and_outer_part_keeps_that_cell():
    x = rising(0.0, 1.0, 10)
    y = rising(0.0, 1.0, 10)
    full = with_rain(x, y)

    inside = cut(full, (1.6, 2.6, 2.4, 3.4))
    assert inside.longitude.values.tolist() == [2.0]
    assert inside.latitude.values.tolist() == [3.0]
    assert inside.rain.values.tolist() == [[full.rain.values[3, 2]]]

    outer_part = cut(full, (1.51, 2.51, 1.52, 2.52))
    assert outer_part.rain.values.tolist() == [[full.rain.values[3, 2]]]


GRIDS = [
    ("whole", 0.0, 1.0, 200, 10.0, 1.0, 150),
    ("mrms_west", -130.0, 0.01, 700, 35.0, 0.01, 500),
    ("mrms_230", 230.0, 0.01, 700, 35.0, 0.01, 500),
    ("aorc", 20.0, 1 / 120, 700, 40.0, 1 / 120, 500),
]


@pytest.mark.parametrize(
    ("_name", "x_first", "x_step", "nx", "y_first", "y_step", "ny"),
    GRIDS,
    ids=[grid[0] for grid in GRIDS],
)
@pytest.mark.parametrize("falling", [False, True], ids=["rising", "falling"])
def test_cell_edges_add_no_cell_and_next_double_keeps_or_drops_the_beyond_cell(
    _name, x_first, x_step, nx, y_first, y_step, ny, falling
):
    x_rising = rising(x_first, x_step, nx)
    y_rising = rising(y_first, y_step, ny)
    x = x_rising[::-1].copy() if falling else x_rising
    y = y_rising[::-1].copy() if falling else y_rising
    ds = coordinates_only(x, y)

    i0, i1 = nx // 4, (3 * nx) // 4
    j0, j1 = ny // 5, (4 * ny) // 5
    west = exact_edge(x_first, x_step, i0)
    east = exact_edge(x_first, x_step, i1)
    south = exact_edge(y_first, y_step, j0)
    north = exact_edge(y_first, y_step, j1)

    def expected_x(start: int, stop: int) -> list[float]:
        values = x_rising[start:stop]
        return (values[::-1] if falling else values).tolist()

    def expected_y(start: int, stop: int) -> list[float]:
        values = y_rising[start:stop]
        return (values[::-1] if falling else values).tolist()

    cases = [
        ("edges", west, east, i0, i1),
        ("right_next_double_beyond", west, np.nextafter(east, np.inf), i0, i1 + 1),
        ("right_next_double_before", west, np.nextafter(east, -np.inf), i0, i1),
        ("left_next_double_beyond", np.nextafter(west, -np.inf), east, i0 - 1, i1),
        ("left_next_double_before", np.nextafter(west, np.inf), east, i0, i1),
    ]
    for label, w, e, x_start, x_stop in cases:
        out = cut(ds, (w, south, e, north))
        assert out.longitude.values.tolist() == expected_x(x_start, x_stop), label
        assert out.latitude.values.tolist() == expected_y(j0, j1), label


def test_overlap_of_one_over_268435456_of_a_cell_on_whole_grid_keeps_the_cell():
    x = rising(0.0, 1.0, 1000)
    y = rising(0.0, 1.0, 1000)
    ds = coordinates_only(x, y)
    sliver = 1.0 / 268_435_456

    east = exact_edge(0.0, 1.0, 600)
    west = exact_edge(0.0, 1.0, 100)
    south = exact_edge(0.0, 1.0, 200)
    north = exact_edge(0.0, 1.0, 300)

    out = cut(ds, (west, south, east + sliver, north))
    assert out.longitude.values.tolist() == x[100:601].tolist()

    out = cut(ds, (west - sliver, south, east, north))
    assert out.longitude.values.tolist() == x[99:600].tolist()


def test_rounded_six_decimal_and_single_precision_coordinates_are_refused():
    x = rising(20.0, 1 / 120, 500)
    y = rising(40.0, 0.01, 50)

    rounded = coordinates_only(np.round(x, 6), y)
    with pytest.raises(InputError, match="registered grid"):
        cut(rounded, (20.02, 40.05, 20.05, 40.08))

    single = coordinates_only(x.astype(np.float32), y)
    with pytest.raises(InputError, match="double precision"):
        cut(single, (20.02, 40.05, 20.05, 40.08))


def test_equal_step_tolerance_is_one_billionth_of_a_cell():
    x = rising(20.0, 1 / 120, 500)
    y = rising(40.0, 0.01, 50)
    step = 1 / 120

    too_far = x.copy()
    too_far[100] += 1e-8 * step
    with pytest.raises(InputError, match="registered grid"):
        cut(coordinates_only(too_far, y), (20.02, 40.05, 20.05, 40.08))

    close = x.copy()
    close[100] += 1e-10 * step
    out = cut(coordinates_only(close, y), (20.02, 40.05, 20.05, 40.08))
    assert out.sizes["longitude"] > 0


def test_cut_refuses_dataset_that_lacks_one_of_the_grid_marks_with_a_text_that_says_which():
    x = rising(0.0, 1.0, 10)
    y = rising(0.0, 1.0, 10)
    rect = (1.6, 2.6, 2.4, 3.4)

    with pytest.raises(InputError, match="coordinate system"):
        cut(coordinates_only(x, y, crs=None), rect)

    plain = xr.Dataset(
        {"rain": (("lat", "lon"), np.zeros((10, 10)))},
        coords={"lat": y, "lon": x},
    ).rio.write_crs("EPSG:4326")
    with pytest.raises(InputError, match="dimensions"):
        cut(plain, rect)

    with pytest.raises(InputError, match="double precision"):
        cut(coordinates_only(x.astype(np.float32), y), rect)

    missing_coords = xr.Dataset({"rain": (("latitude", "longitude"), np.zeros((10, 10)))}).rio.write_crs("EPSG:4326")
    with pytest.raises(InputError, match="coordinates"):
        cut(missing_coords, rect)


def test_rectangle_beside_grid_or_sharing_only_an_edge_raises_outside_grid_and_partly_beside_returns_touched():
    x = rising(0.0, 1.0, 10)
    y = rising(0.0, 1.0, 10)
    ds = coordinates_only(x, y)

    for rect in [
        (-5.0, 0.0, -1.0, 5.0),
        (-5.0, 0.0, -0.5, 5.0),
        (9.5, 0.0, 12.0, 5.0),
        (0.0, 9.5, 5.0, 12.0),
        (0.0, -5.0, 5.0, -0.5),
    ]:
        with pytest.raises(OutsideGrid):
            cut(ds, rect)

    partly = cut(ds, (-2.0, 1.6, 1.5, 2.4))
    assert partly.longitude.values.tolist() == [0.0, 1.0]
    assert partly.latitude.values.tolist() == [2.0]

    full = cut(ds, (-0.5, -0.5, 9.5, 9.5))
    assert full.longitude.values.tolist() == x.tolist()
    assert full.latitude.values.tolist() == y.tolist()


def test_cut_accepts_a_coordinates_only_dataset():
    x = rising(20.0, 1 / 120, 100)
    y = rising(40.0, 1 / 120, 80)
    ds = coordinates_only(x, y)
    west = exact_edge(20.0, 1 / 120, 10)
    east = exact_edge(20.0, 1 / 120, 20)
    south = exact_edge(40.0, 1 / 120, 5)
    north = exact_edge(40.0, 1 / 120, 15)
    out = cut(ds, (west, south, east, north))
    assert not out.data_vars
    assert out.longitude.values.tolist() == x[10:20].tolist()
    assert out.latitude.values.tolist() == y[5:15].tolist()


def write_store(root: Path, engine: str, falling: bool) -> tuple[Path, xr.Dataset]:
    x = rising(20.0, 1 / 120, 40)
    y = rising(35.0, 0.01, 25)
    if falling:
        x = x[::-1].copy()
        y = y[::-1].copy()
    base = with_rain(x, y)
    path = root / "products" / "x.zarr" if engine == "zarr" else root / "files" / "x.nc"
    path.parent.mkdir(parents=True, exist_ok=True)
    if engine == "zarr":
        base.to_zarr(path)
    else:
        base.to_netcdf(path)
    return path, base


def open_store(root: Path, path: Path, engine: str, rectangle) -> tuple[InputDescription, object]:
    """Write a record (netCDF) or product sidecar (zarr) and return the description and its facts."""
    rel = path.relative_to(root).as_posix()
    if engine == "zarr":
        sidecar = {"@id": "./"}
        path.with_name(path.name + ".provenance.json").write_text(json.dumps(sidecar), encoding="utf-8")
        return InputDescription(store="raw", product=rel, days=(DAY,), rectangle=rectangle), sidecar
    entry = write_record(root, "aorc", 1, (file_facts_for(root, rel),))
    return InputDescription(store="raw", archive="aorc", records=(1,), days=(DAY,), rectangle=rectangle), entry


def store_reader(engine: str):
    def reader(arg):
        path = arg if isinstance(arg, Path) else arg[0].path
        ds = xr.open_dataset(path, engine="zarr" if engine == "zarr" else "netcdf4")
        return ds.rio.write_crs("EPSG:4326")

    return reader


def file_facts_for(root: Path, rel: str) -> RetrievedFile:
    path = root / rel
    data = path.read_bytes()
    return RetrievedFile(
        name=path.name,
        address=f"https://example.invalid/{path.name}",
        retrieved_at="2026-12-29T20:00:00Z",
        length=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        mark='"m1"',
        days=(DAY,),
        area="conus",
        path=rel,
    )


@pytest.mark.parametrize("engine", ["netcdf", "zarr"])
@pytest.mark.parametrize("falling", [False, True], ids=["rising", "falling"])
def test_open_input_opens_netcdf_record_and_zarr_product_cut_and_keeps_values(tmp_path, engine, falling):
    root = tmp_path / "store"
    path, base = write_store(root, engine, falling)

    i0, i1 = 5, 9
    j0, j1 = 3, 7
    rect = (
        exact_edge(20.0, 1 / 120, i0),
        exact_edge(35.0, 0.01, j0),
        exact_edge(20.0, 1 / 120, i1),
        exact_edge(35.0, 0.01, j1),
    )
    description, expected_facts = open_store(root, path, engine, rect)
    result = open_input(description, stores={"raw": root}, reader=store_reader(engine))
    try:
        assert isinstance(result, Input)
        assert result.facts == (expected_facts if engine == "zarr" else [expected_facts])
        nx = base.sizes["longitude"]
        ny = base.sizes["latitude"]
        x_pos = np.arange(nx - i1, nx - i0) if falling else np.arange(i0, i1)
        y_pos = np.arange(ny - j1, ny - j0) if falling else np.arange(j0, j1)
        assert result.data["rain"].values.tolist() == base["rain"].values[np.ix_(y_pos, x_pos)].tolist()
        assert result.data.longitude.values.tolist() == base.longitude.values[x_pos].tolist()
        assert result.data.latitude.values.tolist() == base.latitude.values[y_pos].tolist()
    finally:
        result.data.close()


@pytest.mark.parametrize("engine", ["netcdf", "zarr"])
def test_opening_and_cutting_read_no_rainfall_value(tmp_path, monkeypatch, engine):
    root = tmp_path / "store"
    path, base = write_store(root, engine, falling=False)
    rect = (
        exact_edge(20.0, 1 / 120, 5),
        exact_edge(35.0, 0.01, 3),
        exact_edge(20.0, 1 / 120, 9),
        exact_edge(35.0, 0.01, 7),
    )
    description, _facts = open_store(root, path, engine, rect)

    reads: list[tuple[object, tuple[int, ...]]] = []
    if engine == "netcdf":
        original = NetCDF4ArrayWrapper.__getitem__

        def recording(self, key):
            reads.append((getattr(self, "variable_name", None), tuple(self.shape)))
            return original(self, key)

        monkeypatch.setattr(NetCDF4ArrayWrapper, "__getitem__", recording)
    else:
        original = ZarrArrayWrapper.__getitem__

        def recording(self, key):
            reads.append((getattr(self._array, "name", None), tuple(self.shape)))
            return original(self, key)

        monkeypatch.setattr(ZarrArrayWrapper, "__getitem__", recording)

    result = open_input(description, stores={"raw": root}, reader=store_reader(engine))
    try:
        rain_shape = tuple(base["rain"].shape)
        assert reads  # the recorder saw the coordinate reads
        assert [entry for entry in reads if entry[1] == rain_shape] == []
        assert result.data["rain"].shape == (4, 4)
        assert float(result.data["rain"].sum()) == float(base["rain"].values[3:7, 5:9].sum())
    finally:
        result.data.close()


def test_open_input_record_selects_files_of_the_days_and_gives_facts_and_local_path(tmp_path):
    root = tmp_path / "store"
    first_rel = "files/a/a.nc"
    second_rel = "files/b/b.nc"
    for rel in (first_rel, second_rel):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"content-" + rel.encode())
    first = make_facts(first_rel, (root / first_rel).read_bytes(), days=(DAY,))
    second = make_facts(second_rel, (root / second_rel).read_bytes(), days=("2026-12-30",))
    entry = write_record(root, "mrms", 1, (first, second))

    (root / first_rel).unlink()
    seen: list[tuple[InputFile, ...]] = []
    sentinel = object()

    def reader(files):
        seen.append(files)
        return sentinel

    description = InputDescription(store="raw", archive="mrms", records=(1,), days=("2026-12-30",))
    result = open_input(description, stores={"raw": root}, reader=reader)
    assert result.data is sentinel
    assert result.facts == [entry]
    assert len(seen) == 1
    assert len(seen[0]) == 1
    item = seen[0][0]
    assert isinstance(item, InputFile)
    assert item.facts == second
    assert item.path == root / second_rel


def test_open_input_record_refuses_first_missing_file_by_name(tmp_path):
    root = tmp_path / "store"
    rels = ["files/a/first.nc", "files/b/second.nc", "files/c/third.nc"]
    files = []
    for rel in rels:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"bytes")
        files.append(make_facts(rel, b"bytes"))
    write_record(root, "mrms", 1, tuple(files))

    for rel in rels:
        (root / rel).unlink()

    called = []
    description = InputDescription(store="raw", archive="mrms", records=(1,), days=(DAY,))

    def reader(arg):
        called.append(arg)
        return None

    with pytest.raises(InputError) as caught:
        open_input(description, stores={"raw": root}, reader=reader)
    assert "first.nc" in str(caught.value)
    assert called == []

    (root / rels[0]).write_bytes(b"bytes")
    with pytest.raises(InputError) as caught:
        open_input(description, stores={"raw": root}, reader=reader)
    assert "second.nc" in str(caught.value)
    assert called == []


def test_table_without_grid_is_handed_on_unchanged_and_refused_with_rectangle(tmp_path):
    root = tmp_path / "store"
    rel = "files/table.txt"
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"station,level\n")
    write_record(root, "tides", 1, (make_facts(rel, b"station,level\n"),))
    table = xr.Dataset({"level": ("station", np.arange(4, dtype=np.float64))})

    def reader(_files):
        return table

    description = InputDescription(store="raw", archive="tides", records=(1,), days=(DAY,))
    result = open_input(description, stores={"raw": root}, reader=reader)
    assert result.data is table

    with_rect = InputDescription(
        store="raw", archive="tides", records=(1,), days=(DAY,), rectangle=(0.0, 0.0, 1.0, 1.0)
    )
    with pytest.raises(InputError, match="dimensions"):
        open_input(with_rect, stores={"raw": root}, reader=reader)

    def flat_reader(_files):
        return [[1, 2], [3, 4]]

    with pytest.raises(InputError, match="Dataset"):
        open_input(with_rect, stores={"raw": root}, reader=flat_reader)


def test_open_input_product_calls_reader_with_local_path_and_returns_sidecar_facts(tmp_path):
    root = tmp_path / "store"
    x = rising(0.0, 1.0, 10)
    y = rising(0.0, 1.0, 10)
    product_rel = "products/p.nc"
    path = root / product_rel
    path.parent.mkdir(parents=True, exist_ok=True)
    with_rain(x, y).to_netcdf(path)
    sidecar = {"@id": "./", "@graph": [{"@id": "./"}]}
    path.with_name(path.name + ".provenance.json").write_text(json.dumps(sidecar), encoding="utf-8")

    seen = []

    def reader(arg):
        seen.append(arg)
        return xr.open_dataset(path).rio.write_crs("EPSG:4326")

    description = InputDescription(store="raw", product=product_rel, rectangle=(1.6, 2.6, 2.4, 3.4))
    result = open_input(description, stores={"raw": root}, reader=reader)
    try:
        assert seen == [path]
        assert result.facts == sidecar
        assert result.data.longitude.values.tolist() == [2.0]
        assert result.data.latitude.values.tolist() == [3.0]
    finally:
        result.data.close()


def test_description_round_trips_json_without_a_machine_path():
    description = InputDescription(
        store="raw",
        archive="mrms",
        records=(2,),
        days=(DAY, "2026-12-30"),
        rectangle=(-130.0, 35.0, -129.5, 35.5),
    )
    text = description.to_json()
    assert "/tmp" not in text
    assert str(Path.cwd()) not in text
    assert InputDescription.from_json(text) == description
    assert InputDescription.from_json(text).days == (DAY, "2026-12-30")
    assert InputDescription.from_json(text).rectangle == (-130.0, 35.0, -129.5, 35.5)

    product = InputDescription(store="raw", product="products/a.nc")
    assert "products/a.nc" in product.to_json()
    assert InputDescription.from_json(product.to_json()) == product


@pytest.mark.parametrize(
    "bad",
    [
        "/absolute/file.nc",
        "../outside.nc",
        "a/../../b.nc",
        "..",
        "",
    ],
)
def test_description_refuses_absolute_or_escaping_product_paths(bad):
    with pytest.raises(InputError):
        InputDescription(store="raw", product=bad)


@pytest.mark.parametrize(
    "rectangle",
    [
        (0.0, 0.0, 0.0, 1.0),
        (0.0, 0.0, 1.0, 0.0),
        (2.0, 0.0, 1.0, 1.0),
        (0.0, 2.0, 1.0, 1.0),
        (0.0, 0.0, 1.0),
        (0.0, float("nan"), 1.0, 1.0),
    ],
)
def test_description_refuses_a_rectangle_without_width_or_height(rectangle):
    with pytest.raises(InputError):
        InputDescription(store="raw", archive="mrms", records=(1,), days=(DAY,), rectangle=rectangle)


def test_description_requires_exactly_one_of_record_and_product():
    with pytest.raises(InputError):
        InputDescription(store="raw")
    with pytest.raises(InputError):
        InputDescription(store="raw", archive="mrms")
    with pytest.raises(InputError):
        InputDescription(store="raw", records=(1,))
    with pytest.raises(InputError):
        InputDescription(store="raw", archive="mrms", records=(1,), product="products/a.nc")
    with pytest.raises(InputError):
        InputDescription(store="raw", archive="mrms", records=(0,))
    with pytest.raises(InputError):
        InputDescription(store="raw", archive="mrms", records=(True,))
    with pytest.raises(InputError):
        InputDescription(store="", archive="mrms", records=(1,))
    with pytest.raises(InputError):
        InputDescription(store="/tmp/store", archive="mrms", records=(1,))


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[]",
        '{"store": "raw", "unknown": 1}',
        '{"archive": "mrms", "records": [1]}',
        '{"store": "raw", "product": "/absolute/x.nc"}',
        '{"store": "raw", "archive": "mrms", "records": [1], "days": "2026-12-29"}',
    ],
)
def test_from_json_refuses_malformed_or_unknown_content(text):
    with pytest.raises(InputError):
        InputDescription.from_json(text)


def test_open_input_refuses_unknown_store_and_withdrawal(tmp_path):
    root = tmp_path / "store"
    description = InputDescription(store="missing", product="p.nc")
    with pytest.raises(InputError, match="missing"):
        open_input(description, stores={"raw": root}, reader=lambda _arg: None)

    from hydro_fetch.acquisition.records import Withdrawal

    withdrawal = Withdrawal(
        archive="mrms",
        claim=1,
        run="run-a",
        name="a.nc",
        previous=1,
        state="a" * 64,
        list="c" * 64,
    )
    append(root, "mrms", withdrawal, 1)
    record_description = InputDescription(store="raw", archive="mrms", records=(1,), days=(DAY,))
    with pytest.raises(InputError, match="retrieval record"):
        open_input(record_description, stores={"raw": root}, reader=lambda _arg: None)


def test_description_opens_in_another_process(tmp_path):
    root = tmp_path / "store"
    x = rising(0.0, 1.0, 10)
    y = rising(0.0, 1.0, 10)
    product_rel = "products/p.nc"
    path = root / product_rel
    path.parent.mkdir(parents=True, exist_ok=True)
    with_rain(x, y).to_netcdf(path)
    path.with_name(path.name + ".provenance.json").write_text(json.dumps({"@id": "./"}), encoding="utf-8")

    description = InputDescription(store="raw", product=product_rel, rectangle=(1.6, 2.6, 2.4, 3.4))
    text = description.to_json()
    assert str(root) not in text

    code = (
        "import json, sys\n"
        "import xarray as xr\n"
        "from hydro_fetch.acquisition.input import InputDescription, open_input\n"
        "description = InputDescription.from_json(sys.stdin.read())\n"
        "def reader(arg):\n"
        "    return xr.open_dataset(arg).rio.write_crs('EPSG:4326')\n"
        "result = open_input(description, stores={'raw': sys.argv[1]}, reader=reader)\n"
        "print(json.dumps({'shape': list(result.data['rain'].shape), 'value': float(result.data['rain'].values[0, 0])}))\n"
        "result.data.close()\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code, str(root)],
        input=text,
        text=True,
        capture_output=True,
        check=True,
        env={**os.environ, "PYTHONPATH": str(SRC)},
    )
    assert json.loads(proc.stdout) == {"shape": [1, 1], "value": 32.0}


def test_records_of_one_archive_are_read_together_and_a_differing_file_is_refused(tmp_path):
    root = tmp_path / "store"
    rels = ["files/a/a.nc", "files/b/b.nc", "files/c/a.nc"]
    for rel in rels:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(rel.encode())
    first, second, other = (make_facts(rel, rel.encode()) for rel in rels)
    one = write_record(root, "aorc", 1, (first,), unit="u1")
    two = write_record(root, "aorc", 2, (second, first), unit="u2")
    write_record(root, "aorc", 3, (other,), unit="u3")

    result = open_input(
        InputDescription(store="raw", archive="aorc", records=[1, 2], days=(DAY,)),
        stores={"raw": root},
        reader=lambda files: [item.facts for item in files],
    )

    assert result.data == [first, second]
    assert result.facts == [one, two]
    with pytest.raises(InputError, match=r"a\.nc"):
        open_input(
            InputDescription(store="raw", archive="aorc", records=(1, 3), days=(DAY,)),
            stores={"raw": root},
            reader=list,
        )


@pytest.mark.parametrize("records", [(), (1, 1), 1, "1"])
def test_description_refuses_record_numbers_that_are_no_list_of_distinct_numbers(records):
    with pytest.raises(InputError):
        InputDescription(store="raw", archive="mrms", records=records)


@pytest.mark.parametrize(
    ("rectangle", "columns", "rows"),
    [
        ((-100.0, 30.0, -99.99, 30.01), (3600, 3601), (1200, 1201)),
        ((-100 - 1 / 240, 30 - 1 / 240, -100 + 1 / 240, 30 + 1 / 240), (3600, 3600), (1200, 1200)),
        ((-200.0, 54.999, -129.999, 60.0), (0, 0), (4200, 4200)),
    ],
)
def test_touched_cells_of_a_registered_grid_add_no_cell_at_an_edge(rectangle, columns, rows):
    grid = Grid("EPSG:4326", (-130 - 1 / 240, -60 + 1 / 240), (20 - 1 / 240, 55 + 1 / 240), 8401, 4201)
    assert touched_cells(grid, rectangle) == (columns, rows)
    with pytest.raises(OutsideGrid):
        touched_cells(grid, (10.0, 30.0, 11.0, 31.0))
