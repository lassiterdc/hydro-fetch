"""The first method pair: what its two ledger rows state is what the code does, and the check is on."""

from __future__ import annotations

import ast
import json
import shutil
import textwrap
import tomllib
from pathlib import Path

import geopandas
import pytest
from shapely.geometry import box

from hydro_fetch.equivalence import ledger_check
from hydro_fetch.equivalence.method_pairs import activation_gaps, pairs_text, scan_pairs
from hydro_fetch.product.grid import Grid
from hydro_fetch.query.region import Buffer, location_from, region_on

ROOT = Path(__file__).resolve().parents[2]
PAIR = "transposition_domain_rectangle"
GRID = Grid(crs="EPSG:4326", x=(277.5, 282.5), y=(27.5, 32.5), nx=5, ny=5)
# The shapes of the two ruled cases, in the order of the two ledger rows.
CASES = (
    [(-80.0, 29.0, -79.0, 31.0), (-78.0, 30.0, -77.0, 32.0)],
    [(280.0, 29.0, 281.0, 31.0)],
)


def _rows():
    ledger = tomllib.loads((ROOT / ledger_check.LEDGER_PATH).read_text(encoding="utf-8"))
    return [row for row in ledger["row"] if row["pair_id"] == PAIR]


def _stated(sentence: str) -> list[list[float]]:
    return [json.loads(part.split("]")[0].join("[]")) for part in sentence.split("[")[1:]]


class _Bounds:
    """Note the number each comparison of the legacy clip uses."""

    def __init__(self):
        self.noted = []

    def where(self, *args, **kwargs):
        return self

    @property
    def latitude(self):
        return self

    @property
    def longitude(self):
        return self

    def __ge__(self, other):
        self.noted.append(other)
        return True

    __le__ = __ge__


def _legacy_rectangle(frame) -> list[float]:
    path = ledger_check.extraction_file(ROOT, _rows()[0]["pre_refactor_location"])
    source = textwrap.dedent(path.read_text(encoding="utf-8"))
    namespace: dict = {}
    exec(compile(ast.parse(source), str(path), "exec"), namespace)  # noqa: S102 - the stored legacy text
    recorder = _Bounds()
    namespace["clip_ds_to_transposition_domain"](recorder, frame)
    min_y, max_y, min_x, max_x = recorder.noted
    return [round(value, 9) for value in (min_x, min_y, max_x, max_y)]


@pytest.mark.parametrize("index", [0, 1], ids=["two_shapes", "east_longitudes"])
def test_the_rectangles_a_row_states_are_the_rectangles_of_both_sides(index):
    frame = geopandas.GeoDataFrame(geometry=[box(*shape) for shape in CASES[index]], crs="epsg:4326")
    region = region_on(location_from(frame, "polygon", "digest"), Buffer(0.2, "degrees"), GRID)
    legacy, corrected = _stated(_rows()[index]["measured_consequence"])
    assert _legacy_rectangle(frame) == legacy
    assert [round(value, 9) for value in region.rectangle] == corrected


def test_the_committed_pair_list_is_the_generated_one_and_the_check_is_started():
    committed = (ROOT / ledger_check.PAIRS_PATH).read_text(encoding="utf-8")
    assert pairs_text(scan_pairs(ROOT)) == committed
    assert activation_gaps(ROOT) == []


def test_a_change_to_the_marked_function_stops_the_check(tmp_path):
    region = Path("src/hydro_fetch/query/region.py")
    shutil.copytree(ROOT / "src", tmp_path / "src")
    shutil.copytree(ROOT / "tests/equivalence/extractions", tmp_path / "tests/equivalence/extractions")
    for relative in (ledger_check.PAIRS_PATH, ledger_check.LEDGER_PATH):
        (tmp_path / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative, tmp_path / relative)
    assert isinstance(ledger_check.check(tmp_path), ledger_check.Clean)
    source = (tmp_path / region).read_text(encoding="utf-8")
    first_only = source.replace("_polygons_of(geometry)]\n", "_polygons_of(geometry)][:1]\n", 1)
    assert first_only != source
    (tmp_path / region).write_text(first_only, encoding="utf-8")
    result = ledger_check.check(tmp_path)
    assert isinstance(result, ledger_check.Findings)
    assert len(result.findings) == 2
