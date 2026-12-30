"""Review tests of the corpus of the five rows that span systems."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from hydro_fetch.equivalence import reference_values as rv
from tests.equivalence.corpus import shared as corpus

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize(
    "case",
    [
        case
        for declaration in (corpus.dwld_water_level, corpus.dwld_surge, corpus.dwld_hourly_surge, corpus.dwld_export)
        for case in declaration.cases
    ],
)
def test_the_gage_text_has_an_old_value(case):
    """DR-4: the gage text runs in the old environment, so each part's old record holds a value."""
    stored = rv.load(ROOT, corpus.DWLD_KEY, case, "old")

    assert not stored.unverified, stored


@pytest.mark.parametrize("side", ["old", "today"])
def test_the_cut_drops_the_cells_outside_the_box(side):
    """DR-16: the added case has a row and a column outside the box, and neither side keeps them."""
    values = corpus.at_gages_cut.cases["outside_cut"].values()
    west, south, east, north = values["bounds"]
    latitude = values["latitude"]
    longitude = values["longitude"]
    kept_latitude = latitude[(latitude >= south) & (latitude <= north)]
    kept_longitude = longitude[(longitude - 360 >= west) & (longitude - 360 <= east)]
    assert kept_latitude.size < latitude.size
    assert kept_longitude.size < longitude.size

    outputs = rv.load(ROOT, corpus.AT_GAGES, "outside_cut", side).outputs
    assert outputs is not None

    np.testing.assert_allclose(outputs["cut_latitude"], kept_latitude)
    np.testing.assert_allclose(outputs["cut_longitude"], kept_longitude)
