"""Reviewer tests of delivering a reduced product."""

from __future__ import annotations

import pytest

from hydro_fetch.delivery import shapes

from .test_shared_series import reduced, registry, send  # noqa: F401


@pytest.mark.parametrize("share", [1 / 3, 1 / 7, 0.9999999999999998])
def test_a_shapefile_takes_a_measured_share_that_is_no_short_decimal(tmp_path, share):
    """A share is a quotient of areas, so most shares have no short decimal form."""
    source = reduced(tmp_path / "areas.nc", {"a": [(0.5, 1.0, False)]}, {"a": [1.0, 2.0, 3.0]}, {"a": [share] * 3})
    target = send(source, tmp_path / "out", "shapefile", {"units": "mm", "clock": "UTC"})

    back = shapes.read_shapefile(target)
    (held,) = [name for name in back.coords if str(name).startswith("rain_a")]
    assert back[held].values.ravel().tolist() == pytest.approx([share] * 3, rel=1e-14, abs=1e-15)
