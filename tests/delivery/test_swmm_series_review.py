"""Reviewer tests of the SWMM time series writer: inputs that must not lose a series."""

from __future__ import annotations

import pytest

from hydro_fetch.delivery.changes import DeliveryError
from hydro_fetch.delivery.swmm_series import write

from .test_swmm_series import make, record_fields


def test_writer_refuses_a_repeated_feature_name(tmp_path):
    """Both features map to one file name, so the second would overwrite the first."""
    source = make({"water": [[1.0, 100.0], [2.0, 200.0], [3.0, 300.0]]}, features=("A", "A"))
    target = tmp_path / "series"
    with pytest.raises(DeliveryError):
        write(source, target, fields=record_fields(["water"], feature_id=("A", "A")), record="{}")
    assert not target.exists()


def test_writer_refuses_a_name_too_long_for_a_file_and_leaves_nothing(tmp_path):
    """Thirty CJK characters percent-encode to 270 bytes, above the 255 byte file name limit."""
    features = ("A", "\u6c34" * 30)
    source = make({"water": [[1.0, 1.0], [2.0, 2.0], [3.0, 3.0]]}, features=features)
    target = tmp_path / "series"
    with pytest.raises(DeliveryError):
        write(source, target, fields=record_fields(["water"], feature_id=features), record="{}")
    assert not target.exists()
