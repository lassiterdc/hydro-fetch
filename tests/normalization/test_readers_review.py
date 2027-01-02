"""Reviewer tests of the readers: a lost part, two years through the cut, and GRIB2 forms to refuse."""

from __future__ import annotations

import gzip
from datetime import datetime, timedelta

import numpy as np
import pytest

from hydro_fetch.acquisition.checked_store import UnplannedPart
from hydro_fetch.normalization.readers import SourceFileError
from tests.normalization import made_up


def years(root):
    """Two yearly stores, rows from the south, each cell and hour its own number."""
    values = np.arange(2 * made_up.ROWS * made_up.COLUMNS, dtype="<i2").reshape(2, made_up.ROWS, made_up.COLUMNS)
    paths = made_up.write_aorc(root, 2024, values, first_hour=8782) + made_up.write_aorc(root, 2025, values + 500)
    return values, paths


def test_the_cut_of_two_years_gives_each_value_in_its_cell(tmp_path):
    setup = made_up.small(tmp_path / "setup")
    root = tmp_path / "raw"
    values, paths = years(root)
    grid = setup.grid("aorc")
    cell = (grid.x[1] - grid.x[0]) / grid.nx
    rectangle = (grid.x[0] + 5.5 * cell, grid.y[1] - 2.5 * cell, grid.x[0] + 6.5 * cell, grid.y[1] - 1.5 * cell)

    data = made_up.opened(setup, "aorc", root, paths, rectangle).data

    north_down = np.concatenate([values, values + 500])[:, ::-1]
    np.testing.assert_array_equal(data["number"].values, north_down[:, 1:3, 5:7])


def test_a_part_of_the_field_that_was_not_retrieved_is_never_read_as_fill(tmp_path):
    setup = made_up.small(tmp_path / "setup")
    root = tmp_path / "raw"
    _, paths = years(root)
    held = [path for path in paths if path.parts[-2:] != ("APCP_surface", "0.1.1")]

    data = made_up.reader_of(setup, "aorc")(made_up.input_files(root, held))

    with pytest.raises(UnplannedPart, match="APCP_surface/0.1.1"):
        _ = data["number"].values


def radar(root, time, number=0):
    values = np.full((made_up.ROWS, made_up.COLUMNS), 0.1 * number)
    values[number % made_up.ROWS, number % made_up.COLUMNS] = 12.3
    return made_up.write_grib2(made_up.grib2_name(root, time), time, values), values


def test_many_grib2_fields_decoded_at_once_keep_their_times(tmp_path):
    setup = made_up.small(tmp_path / "setup")
    root = tmp_path / "raw"
    start = datetime(2024, 1, 1)
    written = [radar(root, start + timedelta(minutes=2 * number), number) for number in range(60)]

    data = made_up.reader_of(setup, "mrms_v12")(made_up.input_files(root, [path for path, _ in written][::-1]))

    found = data["number"].compute(scheduler="threads", num_workers=4).values
    np.testing.assert_allclose(found, np.stack([values for _, values in written]), rtol=0, atol=1e-9)


def test_a_grib2_file_of_two_messages_is_refused_by_name(tmp_path):
    setup = made_up.small(tmp_path / "setup")
    root = tmp_path / "raw"
    path, _ = radar(root, datetime(2024, 1, 1))
    path.write_bytes(gzip.compress(gzip.decompress(path.read_bytes()) * 2))

    with pytest.raises(SourceFileError, match=path.name):
        made_up.reader_of(setup, "mrms_v12")(made_up.input_files(root, [path]))
