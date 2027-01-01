"""Reviewer checks: days held by different derived stores, and a stored record that cannot be read."""

from __future__ import annotations

from datetime import date

import pytest

from hydro_fetch.acquisition import command
from hydro_fetch.acquisition.source import Found, FoundFile
from hydro_fetch.acquisition.store import held_inputs, missing_days, open_held
from hydro_fetch.product.record import SIDECAR_SUFFIX
from hydro_fetch.query.project import Store
from hydro_fetch.query.request import Request
from tests.acquisition.test_store import DAYS, asked, put
from tests.query import test_verdict

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")

registry = test_verdict.registry


def test_the_days_of_two_stores_add_up_and_each_store_gives_its_own(tmp_path, registry):
    request = asked(tmp_path / "all", registry, DAYS[0], DAYS[2])
    stores = [Store(name, "derived", tmp_path / name) for name in ("one", "two")]
    put(stores[0].root, asked(tmp_path / "a", registry, DAYS[0], DAYS[0]), DAYS[:1])
    put(stores[1].root, asked(tmp_path / "b", registry, DAYS[2], DAYS[2]), DAYS[2:])

    verdicts, lacking = missing_days(request, "rain", stores)

    assert lacking == (DAYS[1],)
    for store, day in zip(stores, (DAYS[0], DAYS[2]), strict=True):
        (description,) = held_inputs(verdicts[store.name], request, store)
        opened = open_held(verdicts[store.name], description, store)
        assert description.days == (day,) and opened.data.sizes["time"] == 2
        opened.data.close()


def test_plan_exits_with_3_on_a_stored_record_that_cannot_be_read(tmp_path, registry):
    request = asked(tmp_path / "p", registry, DAYS[0], DAYS[1])
    path = put(tmp_path / "store", request, DAYS[:2])
    path.with_name(path.name + SIDECAR_SUFFIX).write_text("not a record", encoding="utf-8")
    handling = {**request.document["handling"], "stores": {"made": "derived"}}
    Request({**request.document, "handling": handling}).save(tmp_path / "request.json")
    found = tmp_path / "found.json"
    found.write_bytes(
        Found("radar", None, (FoundFile("a", "a", (date(2024, 6, 10),), "all", "v1", length=1),)).to_bytes()
    )

    status = command.main(
        ["plan", "--request", str(tmp_path / "request.json"), "--found", str(found)]
        + ["--output", str(tmp_path / "plan.json"), "--store", "made", str(tmp_path / "store")]
    )

    assert status == 3 and not (tmp_path / "plan.json").exists()
