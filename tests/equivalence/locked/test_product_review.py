"""Reviewer tests of the product corpus.

The retrofit tests run each table entry on the declared cases and compare it with the stored today
records; the others ask whether a case or a picker can tell the legacy behaviour from a wrong one.
No test here runs a legacy text, so none needs the locked environment.
"""

from __future__ import annotations

from pathlib import Path
from types import MappingProxyType

import numpy as np
import pytest
from zarr.codecs import BloscCodec

from hydro_fetch.equivalence import compare, red_on_arrival, reference_values
from hydro_fetch.product import container

ROOT = Path(__file__).resolve().parents[3]
CORPUS = ROOT / "tests" / "equivalence" / "corpus" / "product.py"

#: ``(part of the item key, product writer)`` of every retrofitted writer row.
_WRITERS = (
    ("_a2_dwnld_aorc_pre_mrms.py:72-99", "write_zarr"),
    ("_da_cmbn_to_dly_ncs_frmtd_for_RainyDay.py:652-691", "write_zarr"),
    ("_dc_combining_daily_totals_in_annual_netcdfs.py:55-66", "write_netcdf"),
    ("_da3b_qaqc_preprocessing.py:38-70", "write_netcdf"),
)


@pytest.fixture(scope="module")
def product():
    return reference_values.load_module_file(CORPUS, prefix="_review_1k1")


def _targets(product, item_part):
    """``(item key, case name, case)`` of every declared case of the item naming ``item_part``."""
    found = [
        (target.declaration.item, target.case, target.declaration.cases[target.case])
        for target in product.EXPECTED
        if target.side == "today" and item_part in target.declaration.item
    ]
    assert found, item_part
    return found


def _agreements(product, item_part, output, folder):
    """Whether the table entry's ``output`` agrees with the stored today value, one answer per case."""
    answers = []
    for item, name, case in _targets(product, item_part):
        where = folder / name
        where.mkdir(parents=True)
        found = red_on_arrival.find(ROOT, item)
        assert found is not None and found.retrofit, item
        new = found.function(case.build(case.values(), where))
        stored = reference_values.load(ROOT, item, name, "today").outputs
        assert stored is not None, item
        answers.append(compare.compare({}, {output: stored[output]}, {output: new[output]}).agrees)
    return answers


@pytest.mark.parametrize(("item_part", "writer"), _WRITERS)
def test_a_writer_retrofit_entry_shows_a_changed_value(product, monkeypatch, tmp_path, item_part, writer):
    """The entry agrees on the product writer and differs when the writer changes the rain."""
    assert all(_agreements(product, item_part, "rainrate", tmp_path / "product"))
    real = getattr(container, writer)

    def changed(data, path, **kwargs):
        real(data.assign(rainrate=data["rainrate"] + 1.0), path, **kwargs)

    monkeypatch.setattr(container, writer, changed)
    assert not any(_agreements(product, item_part, "rainrate", tmp_path / "changed"))


def test_the_compression_retrofit_entry_shows_a_changed_level(product, monkeypatch, tmp_path):
    """The entry agrees on the product setting and differs when the level changes."""
    item = "_local_utils.py:20-25"
    assert all(_agreements(product, item, "clevels", tmp_path / "product"))
    changed = MappingProxyType({"compressors": (BloscCodec(cname="zstd", clevel=9, shuffle="shuffle"),)})
    monkeypatch.setattr(container, "COMPRESSION", MappingProxyType({**container.COMPRESSION, "zarr": changed}))
    assert not any(_agreements(product, item, "clevels", tmp_path / "changed"))


@pytest.mark.parametrize("item_part", [item for item, _ in _WRITERS])
def test_a_writer_case_holds_missing_rain(product, tmp_path, item_part):
    """A writer that stores missing rain as zero changes values, so some input must hold a gap."""
    gaps = [
        bool(np.isnan(case.build(case.values(), tmp_path)["ds"]["rainrate"].values).any())
        for _, _, case in _targets(product, item_part)
    ]
    assert any(gaps), "no case of this row holds a missing value"


def test_the_labelling_case_names_the_rain_as_an_output(product):
    """The legacy step returns the data it labels, so new code that changes the rain must be seen."""
    ((item, name, case),) = _targets(product, "a1_created_daily_and_monthly_local_mrms_netcdfs.py:36-45")
    rain = case.values()["rainrate"]
    outputs = reference_values.load(ROOT, item, name, "today").outputs
    assert outputs is not None
    assert any(np.array_equal(np.asarray(getattr(value, "values", value)), rain) for value in outputs.values()), sorted(
        outputs
    )
