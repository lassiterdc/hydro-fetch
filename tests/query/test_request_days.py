"""The days of a request: omitted limits, unknown days, listed days, months and writing a product."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from hydro_fetch.failures import ConfigurationError
from hydro_fetch.product import emit as emit_module
from hydro_fetch.product.emit import FromRequest, RunContext, emit
from hydro_fetch.product.identity import SourceEntry
from hydro_fetch.product.record import ROOT_ID, SIDECAR_SUFFIX
from hydro_fetch.query.request import first_part
from hydro_fetch.query.span import DayState
from tests.product.test_record_facts import artifact, retrieval, running_libraries  # noqa: F401

from .test_request import entry, fetch, listing, products, project, registry_with, resolve, step

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")


def monthly(**changes):
    return fetch(products={"rain": entry(timestep="P1M", steps=[step("monthly")])}, **changes)


def days(request, label="rain"):
    return products(request, label)["days"]


# ---------------------------------------------------------------- omitted days


def test_omitted_days_are_the_first_and_last_published_product_days(tmp_path: Path):
    published = listing(
        first=date(2024, 1, 1),
        last=date(2024, 8, 12),
        published_to=date(2024, 8, 10),
        states={date(2024, 1, 3): DayState.not_published},
    )
    request = resolve(tmp_path, monthly(time={}), published)

    assert days(request)["asked"] == ["2024-02-01", "2024-07-31"]
    assert days(request)["covered"] == ["2024-02-01", "2024-07-31"]


def test_one_day_of_a_month_is_asked_and_the_month_is_covered(tmp_path: Path):
    request = resolve(tmp_path, monthly(time={"first": "2024-07-15", "last": "2024-07-15"}))

    assert days(request)["asked"] == ["2024-07-15", "2024-07-15"]
    assert days(request)["covered"] == ["2024-07-01", "2024-07-31"]
    assert products(request)["inputs"][0]["days"] == ["2024-07-01", "2024-07-31"]
    start = request.requested_extent("rain", "interval_start")["valid_time"]
    assert start == ["2024-07-15T00:00:00Z", "2024-07-15T00:00:00Z"]


def test_an_unpublished_day_names_the_month_and_a_listed_one_makes_it(tmp_path: Path):
    gap = listing(states={date(2024, 7, 12): DayState.not_published})
    stated = {"first": "2024-06-01", "last": "2024-07-31"}
    request = resolve(tmp_path / "gap", monthly(time=stated), gap)
    assert days(request)["not_published"][0] == "2024-07-01" and len(days(request)["not_published"]) == 31

    listed = resolve(
        tmp_path / "listed",
        monthly(time=stated, lost_days=[{"dataset": "radar", "day": "2024-07-12"}]),
        gap,
    )
    assert days(listed)["not_published"] == []
    assert listed.document["products"]["lost_days"] == [{"dataset": "radar", "day": "2024-07-12"}]
    assert products(listed)["inputs"][0]["listed"] == ["2024-07-12"]
    assert listed.lost_days("rain") == {"radar": ["2024-07-12"]}


def test_a_single_listed_day_is_accepted_and_passed_over_as_last_day(tmp_path: Path):
    lost = [{"dataset": "radar", "day": "2024-06-12"}]
    stated = resolve(tmp_path / "a", fetch(lost_days=lost))
    assert days(stated)["accepted_as_lost"] == ["2024-06-12"]

    open_end = listing(last=date(2024, 6, 12))
    passed = resolve(tmp_path / "b", fetch(time={"first": "2024-06-10"}, lost_days=lost), open_end)
    assert days(passed)["asked"] == ["2024-06-10", "2024-06-11"]
    assert passed.document["products"]["lost_days"] == []


@pytest.mark.parametrize(
    ("time", "cover", "needle"),
    [
        ({"first": "2024-06-10", "last": "2024-06-14"}, {"last": date(2024, 6, 12)}, "2024-06-13, 2024-06-14"),
        (
            {"first": "2024-06-10"},
            {"states": {date(2024, 6, 20): DayState.unanswered}, "published_to": date(2024, 6, 19)},
            "unanswered",
        ),
        ({"last": "2024-06-14"}, {"first": date(2024, 6, 1)}, "look up 2024-01-01 to 2024-05-31"),
        ({"first": "2024-06-10", "last": "2024-06-12"}, {"published_to": date(2024, 6, 1)}, "no day of the span"),
    ],
)
def test_a_span_that_would_be_a_guess_or_makes_nothing_is_refused(tmp_path: Path, time, cover, needle):
    with pytest.raises(ConfigurationError, match=needle):
        resolve(tmp_path, fetch(time=time), listing(**cover))


def test_the_end_of_a_listing_is_no_unanswered_day(tmp_path: Path):
    request = resolve(tmp_path, fetch(time={"first": "2024-06-10"}), listing(last=date(2024, 6, 15)))
    assert days(request)["asked"] == ["2024-06-10", "2024-06-15"]


def test_the_closing_file_of_the_next_day_ends_the_span_a_day_early(tmp_path: Path):
    data = fetch(time={"first": "2024-06-10"}, products={"rain": entry(datasets=["gauges"])})
    request = resolve(tmp_path, data, listing("gauges", last=date(2024, 8, 12), published_to=date(2024, 8, 10)))
    assert days(request)["asked"][1] == "2024-08-09"


def test_an_omitted_last_day_is_limited_by_the_input_read_a_day_ahead(tmp_path: Path):
    data = fetch(
        time={"first": "2024-06-01"},
        products={
            "rain": entry(),
            "other": entry(datasets=["gauges"]),
            "both": {
                "quantity": "rain",
                "input": "rain",
                "class": "rainfall",
                "timestep": "PT1H",
                "steps": [{"decision": "merge", "option": "pair", "inputs": {"second": "other"}}],
            },
        },
    )
    request = resolve(
        tmp_path,
        data,
        listing(last=date(2024, 6, 20), published_to=date(2024, 6, 10)),
        listing("gauges", last=date(2024, 6, 20), published_to=date(2024, 6, 9)),
    )
    assert days(request, "rain")["asked"][1] == "2024-06-10"
    assert days(request, "other")["asked"][1] == "2024-06-08"
    assert days(request, "both")["asked"][1] == "2024-06-08"


# ---------------------------------------------------------------- writing from a request


def test_products_of_two_configurations_that_differ_in_a_limit_have_equal_bytes(tmp_path: Path, monkeypatch):
    registry = registry_with(tmp_path)
    monkeypatch.setattr(emit_module, "load_registry", lambda *_: registry)
    written = []
    for name, limit in (("a", 1), ("b", 2)):
        group = {
            "products": {"input": "rain"},
            "periods": "whole_span",
            "smallest_share": 0.5,
            "options": [{"option": "check", "limits": {"upper": limit}}],
        }
        loaded = project(tmp_path / name, fetch(wanted_results=[group]), registry)
        block, _ = first_part(loaded, [listing()], registry=registry)
        text = emit_module.canonical_json(block)
        origin = FromRequest(SourceEntry("gauges", "1", "observed"), [retrieval()], (), {})
        written.append(
            emit(
                artifact(tmp_path / name / "out.nc"),
                origin=origin,
                run_context=RunContext("code", text),
            )
        )

    assert written[0].read_bytes() == written[1].read_bytes()
    record = written[0].with_name(written[0].name + SIDECAR_SUFFIX).read_text(encoding="utf-8")
    assert "buffer" in record and "the location and circles of 5 km" in record
    assert ROOT_ID in record
