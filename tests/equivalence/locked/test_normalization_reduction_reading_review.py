"""Reviewer's tests of the reading of the normalization and reduction rows (DR-17).

A test asks for what its row's reason keeps. Each mutation below breaks one kept behaviour in a
copy of the stored text; equal outputs mean a new implementation without it passes. The last test
asks that the processed dataset holds the cell centres themselves, because coordinates are compared
exactly and a new implementation has no dropped corner shift to reproduce.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import numpy as np
import pytest

from hydro_fetch.equivalence import lift_runner
from hydro_fetch.equivalence import reference_values as rv
from hydro_fetch.equivalence.corpus_record import parse_key
from hydro_fetch.equivalence.extraction_store import STORE, text_path

from ..corpus import normalization, reduction

ROOT = Path(__file__).resolve().parents[3]


def _mutated_root(folder: Path, key: str, old: str, new: str) -> Path:
    shutil.copytree(ROOT / STORE, folder / STORE)
    item = parse_key(key)
    stored = text_path(folder, item)
    adapted = text_path(folder, item, ".adapted.txt")
    for path in (stored, adapted):
        if path.is_file():
            text = path.read_text(encoding="utf-8-sig")
            assert old in text, f"{path.name} no longer holds {old!r}"
            path.write_text(text.replace(old, new), encoding="utf-8")
    if adapted.is_file():
        diff = lift_runner.adapted_diff(stored.read_text(encoding="utf-8"), adapted.read_text(encoding="utf-8"))
        text_path(folder, item, ".diff").write_text(diff, encoding="utf-8")
    return folder


@pytest.mark.parametrize(
    ("declaration", "picker", "cases", "key", "old", "new"),
    [
        pytest.param(
            normalization.cmbn_files_prepare,
            normalization.cmbn_files_pick_standard,
            ("standard", "quantized_subset"),
            normalization.CMBN_FILES_KEY,
            "f_most_recent_grib = files_mesonet_grib_all[-1]",
            "f_most_recent_grib = files_mesonet_grib_all[0]",
            id="reference-grid-from-oldest-file",
        ),
        pytest.param(
            normalization.cmbn_files_prepare,
            normalization.cmbn_files_pick_standard,
            ("standard", "quantized_subset"),
            normalization.CMBN_FILES_KEY,
            "files = files + glob(fldr_mesonet_nc_frm_png)",
            "files = files + glob(fldr_mesonet_nc_frm_png)[:0]",
            id="quantized-files-never-selected",
        ),
        pytest.param(
            reduction._prepare_nearest_cells,
            reduction._pick_nearest_cells,
            ("two_subs", "shared_cell", "projection_gap"),
            reduction.NEAREST_CELLS,
            'gdf_rain_state_plane = gdf_rain.to_crs("EPSG:2284")',
            (
                "gdf_rain_state_plane = gdf_rain; degrees = gdf_sub_centroid.to_crs('EPSG:4326').geometry; "
                "gdf_sub_centroid = gpd.GeoDataFrame("
                "geometry=gpd.points_from_xy(degrees.x % 360, degrees.y), crs='EPSG:4326')"
            ),
            id="nearest-cell-measured-in-degrees",
        ),
    ],
)
def test_a_broken_kept_behaviour_changes_some_case(tmp_path, declaration, picker, cases, key, old, new):
    root = _mutated_root(tmp_path, key, old, new)
    changed = []
    for case in cases:
        before = lift_runner.run_lift(ROOT, declaration, picker, case=case).outputs
        after = lift_runner.run_lift(root, declaration, picker, case=case).outputs
        if set(rv.compare_old(before, after).values()) != {rv.IDENTICAL}:
            changed.append(case)

    assert changed, "every case gives the same outputs with the kept behaviour broken"


@pytest.mark.parametrize("case", ["standard", "nonstandard", "even_gap", "fifteen_minutes", "unrecognized"])
def test_processed_coordinates_are_the_cell_centres(case):
    declaration = normalization.cmbn_process_prepare
    values = declaration.cases[case].values()
    outputs = lift_runner.run_lift(ROOT, declaration, normalization.cmbn_process_pick_standard, case=case).outputs
    processed = outputs["processed"]

    np.testing.assert_array_equal(processed["latitude"].values, values["recent_latitude"])
    np.testing.assert_array_equal(processed["longitude"].values, values["recent_longitude"])
