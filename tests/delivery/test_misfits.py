"""Tests of the answer whether an existing delivery still fits a wanted one."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest
import yaml

from hydro_fetch.delivery import DeliveryError, apply
from hydro_fetch.delivery.deliver import deliver, load, misfits
from hydro_fetch.product import options
from hydro_fetch.product.emit import Artifact, FromParents, ParentArtifact, RunContext, emit
from hydro_fetch.product.identity import Identity, MethodStep
from hydro_fetch.product.record import ROOT_ID, SIDECAR_SUFFIX

from . import products

SWMM = {
    "units": "m",
    "clock": "UTC",
    "run_period": ["2024-01-01 00:00", "2024-01-01 02:00"],
    "use": "water_level",
    "vertical_datum": "NAVD88",
}
TABLE = {"units": "m", "clock": "UTC"}
POSITION = {"longitude": ("feature", [-84.5]), "latitude": ("feature", [30.5])}
REQUESTS = {"swmm_time_series": SWMM, "csv": TABLE, "json": TABLE, "shapefile": TABLE}


@pytest.fixture(autouse=True)
def registry(tmp_path_factory, monkeypatch):
    """Point the option registry at a copy that registers a supported source dataset."""
    path = products.write_registry(tmp_path_factory.mktemp("registry"))
    monkeypatch.setattr(options, "REGISTRY_PATH", path)
    return path


def relabel(tmp_path, monkeypatch, decision, option, label):
    """Point the registry at a copy in which one option has another value version."""
    document = yaml.safe_load(Path(options.REGISTRY_PATH).read_text(encoding="utf-8"))
    document["decisions"][decision]["options"][option]["value_version"] = label
    path = tmp_path / f"options-{decision}-{label}.yaml"
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    monkeypatch.setattr(options, "REGISTRY_PATH", path)


def delivered(tmp_path, form="swmm_time_series", settings=None, **source):
    """Deliver a small product and return the product and the delivery."""
    product = products.source(tmp_path / "source.nc", marks=POSITION, **source)
    target = tmp_path / "out"
    deliver(product, form, target, settings or REQUESTS[form], run_context=products.RUN)
    return product, target


@pytest.mark.parametrize("form", REQUESTS)
def test_a_delivery_fits_the_request_it_was_made_for_in_every_form(tmp_path, form):
    product, target = delivered(tmp_path, form)
    assert misfits(product, form, target, REQUESTS[form]) == ()
    assert misfits(str(product), form, f"{target}/", REQUESTS[form]) == ()


def test_only_the_record_is_read_and_nothing_is_written(tmp_path):
    product, target = delivered(tmp_path)
    before = set(tmp_path.rglob("*"))
    data = target / "water@A.dat"
    held = data.read_bytes()
    data.write_bytes(b"not a series")
    assert misfits(product, "swmm_time_series", target, SWMM) == ()
    data.write_bytes(held)
    assert set(tmp_path.rglob("*")) == before


@pytest.mark.parametrize(
    "change",
    [
        {"units": "ft"},
        {"clock": "+00:00"},
        {"run_period": ["2024-01-01 00:00", "2024-01-01 01:00"]},
        {"missing_inside": "interpolate"},
        {"missing_ends": "hold"},
    ],
    ids=lambda change: next(iter(change)),
)
def test_another_setting_is_named(tmp_path, change):
    product, target = delivered(tmp_path)
    reasons = misfits(product, "swmm_time_series", target, {**SWMM, **change})
    assert [reason.split(":")[0] for reason in reasons] == [f"settings.{next(iter(change))}"]


def test_a_treatment_that_changed_nothing_is_still_part_of_the_request(tmp_path):
    asked = {**SWMM, "missing_inside": "interpolate"}
    product, target = delivered(tmp_path, settings=asked)
    assert misfits(product, "swmm_time_series", target, asked) == ()
    assert len(misfits(product, "swmm_time_series", target, SWMM)) == 1


def test_two_spellings_of_one_request_fit(tmp_path):
    product, target = delivered(tmp_path)
    same = {
        **dict(reversed(SWMM.items())),
        "run_period": (datetime(2024, 1, 1), "2024-01-01T02:00:00"),
        "missing_ends": None,
    }
    assert misfits(product, "swmm_time_series", target, same) == ()


def test_another_form_and_another_class_are_named(tmp_path):
    product, target = delivered(tmp_path, "csv")
    assert [reason.split(":")[0] for reason in misfits(product, "json", target, TABLE)] == ["form"]
    reasons = misfits(product, "csv", target, TABLE, product_class="grid")
    assert [reason.split(":")[0] for reason in reasons] == ["product_class"]


def test_a_product_made_again_with_other_values_is_another_product(tmp_path):
    product, target = delivered(tmp_path)
    product.unlink()
    Path(str(product) + SIDECAR_SUFFIX).unlink()
    products.source(product, {"water": [1.0, 2.0, 4.0]}, marks=POSITION)
    reasons = misfits(product, "swmm_time_series", target, SWMM)
    assert [reason.split(":")[0] for reason in reasons] == ["product"]


def test_a_product_with_the_same_values_and_another_record_is_another_product(tmp_path):
    product, target = delivered(tmp_path)
    product.unlink()
    Path(str(product) + SIDECAR_SUFFIX).unlink()
    products.source(product, marks=POSITION, lost_days={products.DATASET: ["2024-01-01"]})
    reasons = misfits(product, "swmm_time_series", target, SWMM)
    assert [reason.split(":")[0] for reason in reasons] == ["product"]


def test_the_facts_of_the_run_make_no_difference(tmp_path):
    product = products.source(tmp_path / "source.nc")
    target = tmp_path / "out"
    run = RunContext("another-code", "another-config", {"host": "another-node"})
    deliver(product, "swmm_time_series", target, SWMM, run_context=run)
    assert misfits(product, "swmm_time_series", target, SWMM) == ()


@pytest.mark.parametrize(
    ("decision", "option"), [("delivery_form", "registered"), ("delivery_units", "linear"), ("delivery_clock", "zone")]
)
def test_a_new_version_of_code_that_was_used_is_named_until_it_is_delivered_again(
    tmp_path, monkeypatch, decision, option
):
    product, target = delivered(tmp_path)
    relabel(tmp_path, monkeypatch, decision, option, "2")
    reasons = misfits(product, "swmm_time_series", target, SWMM)
    assert len(reasons) == 1 and f"{decision}={option}" in reasons[0]
    again = tmp_path / "again"
    deliver(product, "swmm_time_series", again, SWMM, run_context=products.RUN)
    assert misfits(product, "swmm_time_series", again, SWMM) == ()


def test_a_new_version_of_an_option_that_was_not_used_makes_no_difference(tmp_path, monkeypatch):
    product, target = delivered(tmp_path)
    relabel(tmp_path, monkeypatch, "delivery_names", "shorten", "2")
    assert misfits(product, "swmm_time_series", target, SWMM) == ()


def test_every_reason_is_given_at_once(tmp_path, monkeypatch):
    product, target = delivered(tmp_path)
    relabel(tmp_path, monkeypatch, "delivery_form", "registered", "2")
    reasons = misfits(product, "swmm_time_series", target, {**SWMM, "units": "ft", "missing_ends": "hold"})
    assert len(reasons) == 3


@pytest.mark.parametrize("gone", ["option", "decision"])
def test_an_option_that_was_used_and_is_gone_is_named(tmp_path, monkeypatch, gone):
    product, target = delivered(tmp_path)
    document = yaml.safe_load(Path(options.REGISTRY_PATH).read_text(encoding="utf-8"))
    if gone == "decision":
        del document["decisions"]["delivery_units"]
    else:
        entries = document["decisions"]["delivery_units"]["options"]
        entries["other"] = entries.pop("linear")
    path = tmp_path / "options-gone.yaml"
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    monkeypatch.setattr(options, "REGISTRY_PATH", path)
    reasons = misfits(product, "swmm_time_series", target, SWMM)
    assert len(reasons) == 1 and "delivery_units=linear" in reasons[0]


def derived(tmp_path, decision, option, settings=None):
    """Make a product from another one with one of the delivery options, and return its path."""
    first = products.source(tmp_path / "source.nc", {"water": [1.0, float("nan"), 3.0]})
    data, _ = load(first)
    data, step = apply(data, decision, option, settings)
    span = {"valid_time": ["2024-01-01T00:00:00Z", "2024-01-01T02:00:00Z"]}
    return emit(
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
        origin=FromParents([ParentArtifact(first)], [step], {}),
        run_context=products.RUN,
    )


def test_a_new_version_of_a_step_of_the_product_is_left_to_the_product(tmp_path, monkeypatch):
    product = derived(tmp_path, "delivery_missing_inside", "interpolate")
    target = tmp_path / "out"
    deliver(product, "csv", target, TABLE, run_context=products.RUN)
    relabel(tmp_path, monkeypatch, "delivery_missing_inside", "interpolate", "2")
    assert misfits(product, "csv", target, TABLE) == ()


@pytest.mark.parametrize(
    ("product_version", "delivery_version", "fits"), [("1", "2", True), ("2", "1", False), ("2", "2", True)]
)
def test_the_version_of_the_delivery_counts_where_the_product_used_the_same_option(
    tmp_path, monkeypatch, product_version, delivery_version, fits
):
    relabel(tmp_path, monkeypatch, "delivery_units", "linear", product_version)
    product = derived(tmp_path, "delivery_units", "linear", {"target": "m"})
    relabel(tmp_path, monkeypatch, "delivery_units", "linear", delivery_version)
    target = tmp_path / "out"
    deliver(product, "csv", target, TABLE, run_context=products.RUN)
    relabel(tmp_path, monkeypatch, "delivery_units", "linear", "2")
    reasons = misfits(product, "csv", target, TABLE)
    assert (reasons == ()) is fits
    assert all("delivery_units=linear" in reason for reason in reasons) and len(reasons) <= 1


@pytest.mark.parametrize(
    "settings",
    [
        {"settings": TABLE, "versions": []},
        {"form": "csv", "versions": []},
        {"form": "csv", "settings": None, "versions": []},
        {"form": "csv", "settings": TABLE},
        {"form": "csv", "settings": TABLE, "versions": [{"decision": "delivery_units"}]},
    ],
)
def test_a_request_that_is_not_whole_does_not_fit(tmp_path, settings):
    product, target = delivered(tmp_path, "csv")
    sidecar = Path(str(target) + SIDECAR_SUFFIX)
    document = json.loads(sidecar.read_text(encoding="utf-8"))
    root = next(entity for entity in document["@graph"] if entity["@id"] == ROOT_ID)
    held = Identity.from_fields(root["source_list"], root["step_list"])
    root.update(replace(held, steps=(MethodStep("delivery_form", "registered", settings),)).fields())
    sidecar.write_text(json.dumps(document), encoding="utf-8")
    reasons = misfits(product, "csv", target, TABLE)
    assert len(reasons) == 1 and reasons[0].startswith("record: ")


@pytest.mark.parametrize("fault", ["none", "without the form", "without the units", "one twice", "one more", "empty"])
def test_a_record_without_one_version_for_each_step_does_not_fit(tmp_path, fault):
    product, target = delivered(tmp_path, "csv")
    sidecar = Path(str(target) + SIDECAR_SUFFIX)
    document = json.loads(sidecar.read_text(encoding="utf-8"))
    root = next(entity for entity in document["@graph"] if entity["@id"] == ROOT_ID)
    form, units, clock = Identity.from_fields(root["source_list"], root["step_list"]).steps
    versions = form.settings["versions"]
    assert [entry["decision"] for entry in versions] == ["delivery_form", "delivery_units", "delivery_clock"]
    changed = {
        "none": [],
        "without the form": versions[1:],
        "without the units": [versions[0], versions[2]],
        "one twice": [versions[0], versions[1], versions[1]],
        "one more": [*versions, {"decision": "delivery_names", "option": "shorten", "value_version": "1"}],
        "empty": [{**versions[0], "value_version": None}, *versions[1:]],
    }[fault]
    form = replace(form, settings={**form.settings, "versions": changed})
    units = replace(units, inputs={"input": (form.key,)})
    clock = replace(clock, inputs={"input": (units.key,)})
    held = Identity.from_fields(root["source_list"], "[]")
    root.update(replace(held, steps=(form, units, clock)).fields())
    sidecar.write_text(json.dumps(document), encoding="utf-8")
    reasons = misfits(product, "csv", target, TABLE)
    assert len(reasons) == 1
    assert reasons[0].startswith("version of delivery_form" if fault == "empty" else "record: ")


@pytest.mark.parametrize("fault", ["absent", "not JSON", "no graph", "no request"])
def test_a_record_that_shows_no_request_does_not_fit(tmp_path, fault):
    product, target = delivered(tmp_path)
    sidecar = Path(str(target) + SIDECAR_SUFFIX)
    document = json.loads(sidecar.read_text(encoding="utf-8"))
    if fault == "absent":
        sidecar.unlink()
    elif fault == "not JSON":
        sidecar.write_text("{", encoding="utf-8")
    elif fault == "no graph":
        sidecar.write_text("[]", encoding="utf-8")
    else:
        root = next(entity for entity in document["@graph"] if entity["@id"] == ROOT_ID)
        root["step_list"] = "[]"
        sidecar.write_text(json.dumps(document), encoding="utf-8")
    reasons = misfits(product, "swmm_time_series", target, SWMM)
    assert len(reasons) == 1 and reasons[0].startswith("record: ")


@pytest.mark.parametrize(
    ("form", "change", "word"),
    [
        ("netcdf", {}, "netcdf"),
        ("swmm_time_series", {"colour": "red"}, "colour"),
        ("swmm_time_series", {"clock": "Mars"}, "Mars"),
    ],
)
def test_a_wanted_request_that_deliver_refuses_is_refused(tmp_path, form, change, word):
    product, target = delivered(tmp_path)
    with pytest.raises(DeliveryError, match=word):
        misfits(product, form, target, {**SWMM, **change})


def test_a_product_that_cannot_be_read_is_refused(tmp_path):
    _, target = delivered(tmp_path)
    with pytest.raises(DeliveryError, match="absent.nc"):
        misfits(tmp_path / "absent.nc", "swmm_time_series", target, SWMM)


def test_a_setting_that_cannot_be_recorded_is_refused_before_anything_is_written(tmp_path):
    product = products.source(tmp_path / "source.nc")
    target = tmp_path / "out"
    with pytest.raises(DeliveryError, match="settings"):
        deliver(product, "csv", target, {**TABLE, "units": datetime(2024, 1, 1)}, run_context=products.RUN)
    assert not target.exists()
