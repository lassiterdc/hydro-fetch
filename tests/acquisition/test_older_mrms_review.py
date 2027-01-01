"""Reviewer test: the shipped registry loads and lists both older MRMS datasets as not yet supported."""

from __future__ import annotations

import pytest

from hydro_fetch.acquisition.source import adapter_for
from hydro_fetch.failures import ConfigurationError
from hydro_fetch.product.options import load_registry


@pytest.mark.parametrize("dataset", ["mrms_v11", "mrms_reanalysis"])
def test_the_shipped_registry_loads_and_refuses_older_mrms_as_enabled_future(dataset: str):
    assert load_registry().datasets[dataset].state == "enabled_future"
    with pytest.raises(ConfigurationError, match="enabled_future"):
        adapter_for(dataset)
