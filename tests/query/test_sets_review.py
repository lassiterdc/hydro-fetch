"""Sets that hold only products of other stores are checked like any other set."""

from __future__ import annotations

from pathlib import Path

import pytest

from hydro_fetch.failures import ConfigurationError
from hydro_fetch.product.options import Registry
from tests.query.test_sets import comparison, request_of, stored
from tests.query.test_wanted_results import registry  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")


@pytest.mark.parametrize("share", [-0.1, 1.5])
def test_a_share_outside_0_to_1_is_refused_without_reading_a_store(
    tmp_path: Path,
    registry: Registry,  # noqa: F811
    share: float,
):
    """No pair of entries exists here, so nothing else refuses the share before the request is saved."""
    matching = {"method": "nearest", "reducer": "sum", "smallest_share": share}
    stated = comparison(baseline=stored("first"), variants=[stored("second")], matching=matching)

    with pytest.raises(ConfigurationError):
        request_of(tmp_path, registry, stated)
