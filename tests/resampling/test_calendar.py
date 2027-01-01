"""Months and years: requests resolved, products made from the files read, and the store asked again."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pytest
import xarray as xr
import yaml

from hydro_fetch.failures import ConfigurationError
from hydro_fetch.product import options
from hydro_fetch.product.container import open_artifact
from hydro_fetch.product.emit import Artifact, FromRequest, emit
from hydro_fetch.product.identity import SourceEntry
from hydro_fetch.product.record import Retrieval
from hydro_fetch.query.request import resolve_request
from hydro_fetch.query.span import CoverageFile, CoverageListing, DayState
from hydro_fetch.query.verdict import judge
from hydro_fetch.resampling.aggregate import aggregate
from hydro_fetch.resampling.share import ResamplingError
from tests.query.test_request import entry, fetch, listing, project
from tests.resampling.products import RUN, product, reduce, requested, stamps

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")

DAY = timedelta(days=1)
AREA = "POLYGON ((-1 -1, 3 -1, 3 3, -1 3, -1 -1))"
# The source stamped at the start of its intervals, and the one stamped at their end.
START, END = "radar", "trail"


@pytest.fixture(autouse=True)
def registry(tmp_path_factory, monkeypatch):
    document = yaml.safe_load(options.REGISTRY_PATH.read_text(encoding="utf-8"))
    sources = {
        START: ("rain", "rate", "period", "same_day"),
        END: ("rain", "rate", "period", "next_day"),
        "gauge": ("stage", "level", "instant", None),
    }
    for name, (variable, kind, time, closing) in sources.items():
        quantity = {"kind": kind, "time": time, **({"closing_file": closing} if closing else {})}
        document["datasets"][name] = {
            "text": f"Made-up {variable} for the tests.",
            "state": "supported",
            "quantities": {variable: quantity},
            "classes": ["grid"],
            "axes": ["valid_time", "horizontal"],
            "arose": "observed",
            "version": "1",
            "first_day": "1899-01-01",
            "grid": {"crs": "EPSG:4326", "x": [0, 2], "y": [0, 2], "nx": 2, "ny": 2},
        }
    path = tmp_path_factory.mktemp("registry") / "options.yaml"
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    monkeypatch.setattr(options, "REGISTRY_PATH", path)
    return options.load_registry()


def july(number: int) -> date:
    return date(2024, 7, number)


def files(dataset: str, unpublished: Sequence[date] = (), published_to: date = date(2024, 9, 30)) -> CoverageListing:
    """A listing with one file for each published day."""
    first = date(2024, 5, 1)
    states = dict.fromkeys(unpublished, DayState.not_published)
    base = listing(dataset, first=first, last=date(2024, 9, 30), published_to=published_to, states=states)
    found = [
        CoverageFile(name=f"{day}.nc", days=[day], area=AREA, mark="v1")
        for day, state in base.days.items()
        if state is DayState.published
    ]
    return base.model_copy(update={"files": found})


def ask(
    folder: Path,
    registry,
    dataset: str = START,
    *,
    asked: tuple[date, date] = (date(2024, 7, 15), date(2024, 7, 15)),
    lost: Sequence[date] = (),
    share: float = 0.9,
    unpublished: Sequence[date] = (),
    published_to: date = date(2024, 9, 30),
):
    settings = {"timestep": "P1M", "smallest_share": share}
    rain = entry(
        **{"class": "grid", "datasets": [dataset], "timestep": "P1M"},
        steps=[{"decision": "temporal_reducer", "option": "sum", "settings": settings}],
    )
    listed = [{"dataset": dataset, "day": str(day)} for day in lost]
    data = fetch(
        time={"first": str(asked[0]), "last": str(asked[1])},
        products={"rain": rain},
        **({"lost_days": listed} if listed else {}),
    )
    loaded = project(folder, data, registry, points=((0.5, 0.5),))
    return resolve_request(loaded, [files(dataset, unpublished, published_to)], registry=registry)


def retrieve(folder: Path, request, day: date, lost: Sequence[date]) -> Path:
    """Write what retrieval makes of one day's file: 1 mm/h in every hour."""
    (record,) = request.document["products"]["entries"]["rain"]["inputs"]
    dataset = record["dataset"]
    at_end = dataset == END
    times = stamps(f"{day}T00:00", f"{day + DAY}T00:00", 60)
    extent = request.requested_extent("rain", "interval_start")
    extent["valid_time"] = [f"{np.datetime_as_string(t, unit='s')}Z" for t in (times[0], times[-1])]
    physical = {
        "units": "mm/h",
        "quantity_kind": "rate",
        "timestep": "PT1H",
        "timezone": "UTC",
        "crs": "EPSG:4326",
        "time_stamp_position": "interval_end" if at_end else "interval_start",
    }
    data = xr.Dataset({"rain": (("time", "y", "x"), np.ones((24, 2, 2), "float32"))}, coords={"time": times})
    retrieval = Retrieval(
        f"https://example.org/{day}.nc",
        "2026-02-02T00:00:00Z",
        10,
        "0" * 64,
        dataset,
        f"{day}.nc",
        (str(day), str(day)),
        AREA,
        "v1",
    )
    held = [other for other in lost if (day - DAY if at_end else day) <= other <= day]
    origin = FromRequest(SourceEntry(dataset, "1", "observed"), [retrieval], (), {dataset: held} if held else {})
    artifact = Artifact(data, folder / f"{day}.nc", "grid", "netcdf", extent, extent, ["rain"], physical=physical)
    return emit(artifact, origin=origin, run_context=RUN)


def make(folder: Path, request) -> Path:
    """Make the product of the request from the files it reads, into a store of its own."""
    entry_ = request.document["products"]["entries"]["rain"]
    (record,) = entry_["inputs"]
    lost = [date.fromisoformat(item["day"]) for item in request.document["products"]["lost_days"]]
    lost += [date.fromisoformat(item["day"]) for item in request.document["products"]["listed_after"]]
    raw = folder / "raw"
    raw.mkdir(parents=True)
    parents = [retrieve(raw, request, date.fromisoformat(day), lost) for day in record["read"]]
    store = folder / "store"
    store.mkdir()
    aggregate(
        parents,
        request.steps("rain"),
        store / "monthly.nc",
        format="netcdf",
        days=[date.fromisoformat(day) for day in entry_["days"]["covered"]],
        requested_extent=request.requested_extent("rain", "interval_start"),
        lost_days=request.lost_days("rain"),
        run_context=RUN,
        memory=8000,
    )
    return store


def read(path: Path, name: str = "rain") -> np.ndarray:
    with open_artifact(path) as data:
        return data[name].values.copy()


def field(path: Path, name: str):
    with open_artifact(path) as data:
        return json.loads(data[f"hf_{name}"].values.item())


def total(store: Path) -> tuple[float, float]:
    out = store / "monthly.nc"
    return float(read(out)[0, 0, 0]), float(read(out, "rain_time_share")[0, 0, 0])


def used(request, store: Path, registry) -> bool:
    """Whether the store holds everything the request asks for."""
    return not judge(request, "rain", store, registry=registry).missing


def test_one_day_of_july_gives_the_month_and_the_store_serves_by_what_was_asked(tmp_path, registry):
    request = ask(tmp_path / "ask", registry)
    assert request.document["products"]["entries"]["rain"]["days"]["covered"] == ["2024-07-01", "2024-07-31"]
    store = make(tmp_path / "made", request)
    out = store / "monthly.nc"

    assert total(store) == (744, 1)
    with open_artifact(out) as data:
        assert data["time"].values.astype("datetime64[D]").astype(str).tolist() == ["2024-07-01"]
    assert field(out, "timestep") == "P1M"
    assert field(out, "requested_span")["valid_time"] == ["2024-07-15T00:00:00Z", "2024-07-15T00:00:00Z"]
    assert used(request, store, registry)
    assert not used(ask(tmp_path / "next", registry, asked=(july(16), july(16))), store, registry)

    whole = make(tmp_path / "whole", ask(tmp_path / "all", registry, asked=(july(1), july(31))))
    assert used(request, whole, registry)


@pytest.mark.parametrize(("dataset", "last"), [(START, july(31)), (END, date(2024, 8, 1))])
def test_a_growing_store_gets_july_when_its_last_file_is_published(tmp_path, registry, dataset, last):
    with pytest.raises(ConfigurationError, match="no day of the span can be made"):
        ask(tmp_path / "early", registry, dataset, published_to=last - DAY)
    request = ask(tmp_path / "ask", registry, dataset, published_to=last)
    store = make(tmp_path / "made", request)
    assert total(store) == (744, 1)
    assert used(ask(tmp_path / "later", registry, dataset), store, registry)


def test_a_lost_day_lets_july_be_made_when_the_share_allows(tmp_path, registry):
    with pytest.raises(ConfigurationError):
        ask(tmp_path / "unlisted", registry, unpublished=[july(12)])

    low = ask(tmp_path / "low", registry, lost=[july(12)], unpublished=[july(12)], share=0.95)
    assert total(make(tmp_path / "made", low)) == (720, 30 / 31)

    high = ask(tmp_path / "high", registry, lost=[july(12)], unpublished=[july(12)], share=0.99)
    with pytest.raises(Exception, match="holds no valid value"):
        make(tmp_path / "none", high)


@pytest.mark.parametrize(
    ("dataset", "lost", "before", "after", "kept"),
    [
        (START, [july(12)], 720, 720, True),
        (END, [july(12)], 719, 720, False),
        (END, [july(11), july(12)], 696, 696, True),
    ],
    ids=["stamps at start", "stamps at end", "stamps at end, two days"],
)
def test_a_listed_day_published_later(tmp_path, registry, dataset, lost, before, after, kept):
    waiting = ask(tmp_path / "before", registry, dataset, lost=lost, unpublished=[july(12)])
    store = make(tmp_path / "old", waiting)
    assert total(store) == (before, pytest.approx(before / 744) if dataset == END else 30 / 31)

    published = ask(tmp_path / "after", registry, dataset, lost=lost)
    assert used(published, store, registry) is kept
    again = make(tmp_path / "new", published)
    assert total(again)[0] == after
    if not kept:
        assert total(again)[1] == 30 / 31


def test_the_listed_days_of_a_store_and_a_request_have_to_agree(tmp_path, registry):
    plain = ask(tmp_path / "plain", registry)
    listed = ask(tmp_path / "listed", registry, lost=[july(12)])
    every = make(tmp_path / "every", plain)
    without = make(tmp_path / "without", listed)

    assert not used(listed, every, registry)
    assert not used(plain, without, registry)
    assert used(ask(tmp_path / "august", registry, lost=[date(2024, 8, 20)]), every, registry)
    # Taken off the list, the day is used again.
    assert total(make(tmp_path / "back", plain)) == (744, 1)


def test_the_first_of_august_listed_is_not_waited_for(tmp_path, registry):
    next_day = date(2024, 8, 1)
    there = ask(tmp_path / "there", registry, END, lost=[next_day])
    assert total(make(tmp_path / "whole", there))[0] == 744

    gone = ask(tmp_path / "gone", registry, END, lost=[next_day], unpublished=[next_day])
    store = make(tmp_path / "short", gone)
    assert total(store) == (743, pytest.approx(743 / 744))
    assert not used(there, store, registry)


def test_a_monthly_sum_of_levels_is_refused_before_retrieval(tmp_path, registry):
    settings = {"timestep": "P1M", "smallest_share": 0.5}
    stage = entry(
        quantity="stage",
        datasets=["gauge"],
        timestep="P1M",
        steps=[{"decision": "temporal_reducer", "option": "sum", "settings": settings}],
        **{"class": "grid"},
    )
    data = fetch(time={"first": "2024-07-01", "last": "2024-07-31"}, products={"rain": stage})
    with pytest.raises(ConfigurationError, match="sum"):
        resolve_request(project(tmp_path, data, registry, points=((0.5, 0.5),)), [files("gauge")], registry=registry)


# ---------------------------------------------------------------- the calendar and chains of steps


def run(parents, steps, target: Path, first: date, last: date, lost=None) -> Path:
    return aggregate(
        parents,
        steps,
        target,
        format="netcdf",
        days=(first, last),
        requested_extent=requested((first, last)),
        lost_days=lost or {},
        run_context=RUN,
        memory=8000,
    )


def daily(tmp_path: Path, first: str, stop: str) -> Path:
    times = np.arange(np.datetime64(first), np.datetime64(stop)).astype("datetime64[ns]")
    return product(tmp_path / f"{first}.nc", "radar", times, np.ones((times.size, 1, 1)), "P1D")


@pytest.mark.parametrize(
    ("timestep", "first", "last", "days"),
    [
        ("P1Y", date(1900, 1, 1), date(1900, 12, 31), 365),
        ("P1Y", date(2000, 1, 1), date(2000, 12, 31), 366),
        ("P1M", date(2023, 2, 1), date(2023, 2, 28), 28),
        ("P1M", date(2024, 2, 1), date(2024, 2, 29), 29),
    ],
)
def test_months_and_years_follow_the_calendar(tmp_path, timestep, first, last, days):
    parent = daily(tmp_path, str(first), str(last + DAY))
    out = run([parent], [reduce("sum", timestep)], tmp_path / "out.nc", first, last)
    assert read(out).ravel().tolist() == [24 * days]
    assert read(out, "rain_time_share").ravel().tolist() == [1]


def test_several_months_are_each_divided_by_their_own_length(tmp_path):
    parent = daily(tmp_path, "2024-01-01", "2024-04-01")
    out = run([parent], [reduce("sum", "P1M")], tmp_path / "out.nc", date(2024, 1, 1), date(2024, 3, 31))
    assert read(out).ravel().tolist() == [744, 696, 744]
    assert read(out, "rain_time_share").ravel().tolist() == [1, 1, 1]


def test_part_of_a_month_is_not_given_as_a_month(tmp_path):
    parent = daily(tmp_path, "2024-07-01", "2024-08-01")
    with pytest.raises(ResamplingError, match="do not begin and end"):
        run([parent], [reduce("sum", "P1M")], tmp_path / "out.nc", july(2), july(31))


def test_a_day_listed_for_another_dataset_is_still_used(tmp_path):
    parent = daily(tmp_path, "2024-07-01", "2024-08-01")
    out = run([parent], [reduce("sum", "P1M")], tmp_path / "out.nc", july(1), july(31), lost={END: [str(july(12))]})
    assert read(out).ravel().tolist() == [744]


def hourly(tmp_path: Path, dataset: str, values: np.ndarray, position: str = "interval_start") -> Path:
    times = stamps("2024-07-01T00:00", "2024-08-01T00:00", 60)[: len(values)]
    return product(tmp_path / "hours.nc", dataset, times, values.reshape(-1, 1, 1), "PT1H", position=position)


@pytest.mark.parametrize("option", ["sum", "mean", "max", "min", "instantaneous"])
def test_a_month_through_days_equals_the_month_from_hours(tmp_path, option):
    values = np.random.default_rng(3).random(744) * 10
    values[30:37] = np.nan
    values[500] = np.nan
    level = option == "instantaneous"
    parent = hourly(tmp_path, "gauge" if level else "radar", values, "instantaneous" if level else "interval_start")
    name = "stage" if level else "rain"
    direct = run([parent], [reduce(option, "P1M")], tmp_path / "direct.nc", july(1), july(31))
    chained = run([parent], [reduce(option, "P1D"), reduce(option, "P1M")], tmp_path / "chain.nc", july(1), july(31))
    np.testing.assert_allclose(read(chained, name), read(direct, name), rtol=1e-12)
    np.testing.assert_allclose(read(chained, f"{name}_time_share"), read(direct, f"{name}_time_share"), rtol=1e-12)


def test_the_mean_through_days_weighs_each_day_by_the_time_measured(tmp_path):
    values = np.concatenate([np.zeros(720), np.full(12, 12.0)])
    parent = hourly(tmp_path, "radar", values)
    for name, steps in (("direct", ["P1M"]), ("chain", ["P1D", "P1M"])):
        out = run([parent], [reduce("mean", step) for step in steps], tmp_path / f"{name}.nc", july(1), july(31))
        assert read(out).ravel()[0] == pytest.approx(12 / 61, rel=1e-12)


def test_a_rejected_day_is_left_out_of_the_month_made_through_days(tmp_path):
    parent = hourly(tmp_path, "radar", np.ones(738))
    direct = run([parent], [reduce("sum", "P1M")], tmp_path / "direct.nc", july(1), july(31))
    chained = run([parent], [reduce("sum", "P1D", 0.8), reduce("sum", "P1M")], tmp_path / "chain.nc", july(1), july(31))
    assert read(direct).ravel()[0] == 738
    assert read(direct, "rain_time_share").ravel()[0] == pytest.approx(123 / 124, rel=1e-12)
    assert read(chained).ravel()[0] == 720
    assert read(chained, "rain_time_share").ravel()[0] == pytest.approx(30 / 31, rel=1e-12)
