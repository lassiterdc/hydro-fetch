"""Reading a derived store by verdict, and planning only the days it lacks."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import numpy
import pandas
import pytest
import xarray

from hydro_fetch.acquisition import command
from hydro_fetch.acquisition.input import InputDescription, InputError
from hydro_fetch.acquisition.source import Found, FoundFile
from hydro_fetch.acquisition.store import held_inputs, missing_days, open_held
from hydro_fetch.product.emit import Artifact, FromRequest, RunContext, emit
from hydro_fetch.product.identity import SourceEntry
from hydro_fetch.product.record import SIDECAR_SUFFIX, Retrieval
from hydro_fetch.query.project import Store
from hydro_fetch.query.request import Request
from tests.query import test_verdict
from tests.query.test_verdict import data as project_data
from tests.query.test_verdict import dataclass_step, files_listing, resolved, step

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")

# The registry of the verdict tests, also for the writer.
registry = test_verdict.registry

DAYS = ("2024-06-10", "2024-06-11", "2024-06-12")


def put(root: Path, request: Request, days: tuple[str, ...], *, pad: int = 3) -> Path:
    """Write the product of ``days`` on the cells of the region and ``pad`` more on each side."""
    entry = request.document["products"]["entries"]["rain"]
    files = files_listing()
    position = "interval_end" if entry["inputs"][0]["closing_file"] == "next_day" else "interval_start"
    xs, ys = zip(*entry["region"]["geometry"]["coordinates"][0], strict=True)
    grid = entry["grid"]
    axes = []
    for low, high, (start, stop), count in (
        (min(xs), max(xs), grid["x"], grid["nx"]),
        (min(ys), max(ys), grid["y"], grid["ny"]),
    ):
        cell = (stop - start) / count
        first, last = int((low - start) // cell) - pad, int((high - start) // cell) + pad
        axes.append(start + (numpy.arange(first, last + 1) + 0.5) * cell)
    x, y = axes
    # The first and last step of each day, stamped as the record says.
    offsets = (1, 24) if position == "interval_end" else (0, 23)
    times = [pandas.Timestamp(day) + pandas.Timedelta(hours=hour) for day in days for hour in offsets]
    values = numpy.arange(len(times) * len(y) * len(x), dtype="float64").reshape(len(times), len(y), len(x))
    made = xarray.Dataset({"rain": (("time", "y", "x"), values)}, coords={"time": times, "y": y, "x": x})
    held = {**entry, "days": {**entry["days"], "asked": [days[0], days[-1]], "covered": [days[0], days[-1]]}}
    narrowed = Request({**request.document, "products": {**request.document["products"], "entries": {"rain": held}}})
    extent = narrowed.requested_extent("rain", position)
    read = {date.fromisoformat(day) for day in days}
    retrievals = [
        Retrieval(
            f"https://example.org/{item.name}",
            "2026-02-02T00:00:00Z",
            10,
            "0" * 64,
            files.dataset,
            item.name,
            (str(min(item.days)), str(max(item.days))),
            item.area,
            item.mark,
        )
        for item in files.files
        if read & set(item.days)
    ]
    root.mkdir(parents=True, exist_ok=True)
    path = root / "made.nc"
    emit(
        Artifact(
            data=made,
            path=path,
            product_class=entry["class"],
            format="netcdf",
            extent=extent,
            requested_extent=extent,
            variables=("rain",),
            physical={
                "units": entry["unit"],
                "quantity_kind": entry["kind"]["kind"],
                "timestep": entry["timestep"],
                "timezone": "UTC",
                "crs": grid["crs"],
                "time_stamp_position": position,
            },
        ),
        origin=FromRequest(
            SourceEntry(files.dataset, "1", "observed"),
            retrievals,
            [dataclass_step(item) for item in request.steps("rain")],
            {},
        ),
        run_context=RunContext("code", "configuration"),
    )
    return path


def asked(folder: Path, registry, first: str, last: str, **changes) -> Request:
    return resolved(folder, registry, project_data(first, last, steps=[step()], **changes), files_listing())


def test_the_held_days_of_a_buffered_region_are_read_from_a_larger_store_unchanged(tmp_path, registry):
    path = put(tmp_path / "store", asked(tmp_path / "all", registry, DAYS[0], DAYS[2]), DAYS, pad=3)
    request = asked(tmp_path / "some", registry, DAYS[0], DAYS[1])
    store = Store("made", "derived", tmp_path / "store")

    verdicts, lacking = missing_days(request, "rain", [store, Store("raw", "raw-retrieval", tmp_path / "none")])
    assert list(verdicts) == ["made"] and lacking == ()
    (description,) = held_inputs(verdicts["made"], request, store)
    assert description.product == "made.nc" and description.days == DAYS[:2]

    opened = open_held(verdicts["made"], InputDescription.from_json(description.to_json()), store)
    with xarray.open_dataset(path) as stored:
        whole = stored["rain"].load()
    cut = opened.data["rain"].load()
    assert cut.sizes["time"] == 4  # two of the three days
    assert cut.sizes["x"] == whole.sizes["x"] - 6 and cut.sizes["y"] == whole.sizes["y"] - 6
    numpy.testing.assert_array_equal(cut.values, whole.sel(time=cut.time, x=cut.x, y=cut.y).values)
    assert opened.facts == json.loads(path.with_name(path.name + SIDECAR_SUFFIX).read_text(encoding="utf-8"))
    opened.data.close()


def test_a_region_outside_a_clipped_store_and_a_day_not_held_are_refused(tmp_path, registry):
    request = asked(tmp_path / "all", registry, DAYS[0], DAYS[1])
    put(tmp_path / "store", request, DAYS[:2], pad=0)
    store = Store("made", "derived", tmp_path / "store")
    verdicts, _ = missing_days(request, "rain", [store])
    (description,) = held_inputs(verdicts["made"], request, store)

    wider = resolved(
        tmp_path / "wider",
        registry,
        project_data(DAYS[0], DAYS[1], steps=[step()]),
        files_listing(),
        points=((-90.0, 35.0), (-89.5, 35.5)),
    )
    refused, lacking = missing_days(wider, "rain", [store])
    assert lacking == DAYS[:2] and held_inputs(refused["made"], wider, store) == ()

    (tmp_path / "store" / "made.nc").write_bytes(b"not opened")
    other = InputDescription(store="made", product="made.nc", days=(DAYS[2],), rectangle=description.rectangle)
    for verdict, wanted in ((verdicts["made"], other), (refused["made"], description)):
        with pytest.raises(InputError, match="does not hold"):
            open_held(verdict, wanted, store)


def test_only_the_day_no_store_holds_is_planned(tmp_path, registry, monkeypatch):
    request = asked(tmp_path / "p", registry, DAYS[0], DAYS[2])
    put(tmp_path / "store", request, DAYS[:2])
    request = Request({**request.document, "handling": {**request.document["handling"], "stores": {"made": "derived"}}})
    request.save(tmp_path / "request.json")
    planned = {}
    monkeypatch.setattr(command, "make_plan", lambda _r, _f, days: planned.update(days) or {"units": []})
    found = tmp_path / "found.json"
    found.write_bytes(
        Found("radar", None, (FoundFile("a", "a", (date(2024, 6, 10),), "all", "v1", length=1),)).to_bytes()
    )
    arguments = ["plan", "--request", str(tmp_path / "request.json"), "--found", str(found), "--output"]

    assert command.main([*arguments, str(tmp_path / "plan.json")]) == 1  # the store has no root
    assert command.main([*arguments, str(tmp_path / "plan.json"), "--store", "made", str(tmp_path / "store")]) == 0
    assert planned == {"rain": [date(2024, 6, 12)]}
