"""Reviewer test: the shipped registry refuses version 11 as not yet supported and serves the reanalysis."""

from __future__ import annotations

import pytest

from hydro_fetch.acquisition.source import adapter_for
from hydro_fetch.acquisition.sources.older_mrms import MrmsReanalysis
from hydro_fetch.failures import ConfigurationError
from hydro_fetch.product.options import load_registry


def test_the_shipped_registry_loads_and_refuses_version_11_as_enabled_future():
    assert load_registry().datasets["mrms_v11"].state == "enabled_future"
    with pytest.raises(ConfigurationError, match="enabled_future"):
        adapter_for("mrms_v11")


def test_the_shipped_registry_serves_the_reanalysis():
    assert isinstance(adapter_for("mrms_reanalysis"), MrmsReanalysis)
