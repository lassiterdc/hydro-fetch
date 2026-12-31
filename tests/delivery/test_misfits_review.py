"""Reviewer probes of `misfits`: shortened names, derived products and unreadable products."""

from __future__ import annotations

import pytest

from hydro_fetch.delivery import DeliveryError, apply
from hydro_fetch.delivery.deliver import deliver, load, misfits
from hydro_fetch.product.emit import Artifact, FromParents, ParentArtifact, emit

from . import products
from .test_misfits import POSITION, REQUESTS, TABLE, registry  # noqa: F401

LONG = "water_level_above_datum"


@pytest.mark.parametrize("form", REQUESTS)
def test_two_variables_with_long_names_fit(tmp_path, form):
    product = products.source(
        tmp_path / "source.nc", {LONG: [1.0, 2.0, 3.0], f"{LONG}_2": [1.0, 2.0, 3.0]}, marks=POSITION
    )
    target = tmp_path / "out"
    deliver(product, form, target, REQUESTS[form], run_context=products.RUN)
    assert misfits(product, form, target, REQUESTS[form]) == ()


def test_a_product_derived_by_a_whole_delivery_chain_fits(tmp_path):
    first = products.source(tmp_path / "source.nc")
    data, _ = load(first)
    steps = []
    for decision, option, settings in (
        ("delivery_form", "registered", None),
        ("delivery_units", "linear", {"target": "m"}),
        ("delivery_clock", "zone", {"clock": "UTC"}),
    ):
        data, step = apply(data, decision, option, settings)
        steps.append(step)
    span = {"valid_time": ["2024-01-01T00:00:00Z", "2024-01-01T02:00:00Z"]}
    product = emit(
        Artifact(
            data,
            tmp_path / "derived.nc",
            "time_series",
            "netcdf",
            span,
            span,
            ["water"],
            physical={"quantity_kind": "level"},
        ),
        origin=FromParents([ParentArtifact(first)], steps, {}),
        run_context=products.RUN,
    )
    target = tmp_path / "out"
    deliver(product, "csv", target, TABLE, run_context=products.RUN)
    assert misfits(product, "csv", target, TABLE) == ()


@pytest.mark.parametrize("fault", ["garbage", "truncated", "directory", "no permission"])
def test_a_product_that_cannot_be_read_raises_delivery_error(tmp_path, fault):
    product = products.source(tmp_path / "source.nc")
    target = tmp_path / "out"
    deliver(product, "csv", target, TABLE, run_context=products.RUN)
    if fault == "garbage":
        product.write_bytes(b"garbage")
    elif fault == "truncated":
        product.write_bytes(product.read_bytes()[: product.stat().st_size // 2])
    elif fault == "directory":
        product.unlink()
        product.mkdir()
    else:
        product.chmod(0)
    with pytest.raises(DeliveryError):
        misfits(product, "csv", target, TABLE)
