"""Products of NOAA tide gages from recorded replies: conditions 30 to 35 of the plan."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest

from hydro_fetch.acquisition.records import RetrievalRecord, RetrievedFile, append, history
from hydro_fetch.acquisition.source import adapter_for
from hydro_fetch.delivery.deliver import load
from hydro_fetch.failures import ConfigurationError, ProcessingError
from hydro_fetch.normalization.normalize import inputs_for, normalize
from tests.normalization import made_up
from tests.normalization.test_normalize import RUN, World, read, root_of

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")

SIX, HOURLY, TIDE = "tide_gage_level_6min", "tide_gage_level_1hr", "tide_gage_prediction_6min"
FIRST, SECOND = "8638610", "8637689"
DAY = date(2024, 6, 1)
STEPS = 240
WHERE = {FIRST: ("36.9467", "-76.33"), SECOND: ("37.2265", "-76.4788")}
PRODUCT = {SIX: "water_level", HOURLY: "hourly_height", TIDE: "predictions"}


def rows(dataset: str, count: int = STEPS, changed: dict[int, dict | None] | None = None) -> list[dict]:
    """Rows as the service sends them; `changed` updates a row, or leaves it out with None."""
    minutes = 60 if dataset == HOURLY else 6
    found = []
    for index in range(count):
        stamp = datetime(DAY.year, DAY.month, DAY.day) + timedelta(minutes=minutes * index)
        row = {"t": f"{stamp:%Y-%m-%d %H:%M}", "v": f"{index / 100 - 1:.3f}"}
        if dataset == SIX:
            row |= {"s": "0.003", "f": "1,0,0,0", "q": "v"}
        elif dataset == HOURLY:
            row |= {"s": "0.003", "f": "0,1"}
        update = (changed or {}).get(index, {})
        if update is not None:
            found.append(row | update)
    return found


class Gages(World):
    """A store of replies and the request for their product."""

    def reply(
        self,
        dataset: str,
        station: str = FIRST,
        found: list[dict] | None = None,
        *,
        datum: str = "NAVD",
        span: str = "20240601-20240601",
        unit: str = "english",
        clock: str = "gmt",
        product: str | None = None,
        inside: str | None = None,
        name_as: str | None = None,
    ) -> None:
        """Record one reply as the only file of its unit."""
        found = rows(dataset) if found is None else found
        name = f"{station}/{product or PRODUCT[dataset]}/{span}/{datum}/{unit}/{clock}.json"
        if dataset == TIDE:
            document = {"predictions": found}
        else:
            lat, lon = WHERE[station]
            document = {"metadata": {"id": inside or station, "lat": lat, "lon": lon}, "data": found}
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(document), encoding="utf-8")
        facts = made_up.input_files(self.root, [path])[0].facts
        facts = RetrievedFile(**{**facts.__dict__, "area": f"station {station}", "days": (DAY.isoformat(),)})
        unit_name = f"{dataset}-{name.removesuffix('.json').replace('/', '-')}"
        record = RetrievalRecord(
            archive=dataset, unit=unit_name, claim=1, run="r", job="j", kept=True, previous=None, files=(facts,)
        )
        append(self.root, dataset, record, len(history(self.root, dataset)) + 1)
        self.units[unit_name] = [facts]
        self.plan["units"] = [item for item in self.plan["units"] if item["unit"] != unit_name]
        listed = {"name": name, "days": [DAY.isoformat()], "area": facts.area}
        self.plan["units"].append({"unit": unit_name, "dataset": dataset, "files": [listed]})

    def water(
        self, dataset: str, target: Path, stations: tuple[str, ...] = (FIRST,), datum: str = "NAVD", **more
    ) -> str:
        listings = [self.listing(dataset, DAY, DAY, station=station) for station in stations]
        entry = {
            "quantity": "astronomical_tide" if dataset == TIDE else "water_surface_elevation",
            "datasets": [dataset],
            "class": "time_series",
            "timestep": "PT1H" if dataset == HOURLY else "PT6M",
            "steps": [],
            "stations": [{"agency": "noaa_coops", "id": station} for station in stations],
            "datum": datum,
        }
        request = self.request(dataset, DAY, DAY, *listings, products={"water": entry}, name=f"project-{datum}")
        source = inputs_for(request, "water", [DAY], plan=self.plan, root=self.root, store="raw")
        return normalize(
            request,
            "water",
            [DAY],
            target,
            source=source,
            stores={"raw": self.root},
            format="netcdf",
            run_context=RUN,
            **more,
        ).state


@pytest.fixture
def gages(tmp_path, monkeypatch) -> Gages:
    return Gages(tmp_path, monkeypatch)


def test_a_day_of_six_minute_levels_is_read_by_delivery(gages, tmp_path):
    gages.reply(SIX, FIRST, rows(SIX, changed={0: {"v": "-1.5"}}))
    gages.reply(SIX, SECOND)

    gages.water(SIX, tmp_path / "w.nc", (FIRST, SECOND))

    data, fields = load(tmp_path / "w.nc")
    levels = data.water_surface_elevation
    assert levels.dims == ("time", "feature")
    assert levels.sizes["time"] == STEPS
    assert levels.feature.values.tolist() == [FIRST, SECOND]
    assert levels.values[0, 0] == np.float32(-1.5 * 0.3048)
    assert data.longitude.values.tolist() == [-76.33, -76.4788]
    assert data.latitude.values.tolist() == [36.9467, 37.2265]
    assert data.longitude.attrs["standard_name"] == "longitude"
    assert data.latitude.attrs["standard_name"] == "latitude"
    stated = {name: json.loads(root_of(tmp_path / "w.nc")[name]) for name in ("units", "datum", "timezone")}
    assert stated == {"units": "m", "datum": "NAVD", "timezone": "UTC"}
    assert json.loads(root_of(tmp_path / "w.nc")["time_stamp_position"]) == "instantaneous"
    assert json.loads(root_of(tmp_path / "w.nc")["feature_id"]) == [FIRST, SECOND]


def test_an_empty_value_is_present_and_a_missing_row_is_absent(gages, tmp_path):
    gages.reply(SIX, found=rows(SIX, changed={1: {"v": ""}, 2: None}))

    gages.water(SIX, tmp_path / "w.nc")

    data = read(tmp_path / "w.nc").isel(feature=0)
    assert np.isnan(data.water_surface_elevation.values[1:3]).all()
    assert data.source_has_time.values[:4].tolist() == [True, True, False, True]
    assert data.review.values[:4].tolist() == [2, 2, 0, 2]
    assert data.flag_inferred.values[:4].tolist() == [1, 1, -1, 1]


def test_flags_are_named_by_the_mark_and_hourly_levels_have_no_mark(gages, tmp_path):
    gages.reply(SIX, found=rows(SIX, changed={0: {"q": "p", "f": "5,1,0,1"}, 1: {"q": "v", "f": "1,0,1,0"}}))
    gages.reply(HOURLY, found=rows(HOURLY, 24))

    gages.water(SIX, tmp_path / "six.nc")
    gages.water(HOURLY, tmp_path / "hour.nc")

    six = read(tmp_path / "six.nc").isel(feature=0, time=slice(0, 2))
    names = ("review", "flag_outside_band", "flag_inferred", "flag_flat", "flag_rate_of_change", "flag_limit")
    assert {name: six[name].values.tolist() for name in names} == {
        "review": [1, 2],
        "flag_outside_band": [5, -1],
        "flag_inferred": [-1, 1],
        "flag_flat": [1, 0],
        "flag_rate_of_change": [0, 1],
        "flag_limit": [1, 0],
    }
    assert (six.review.dtype, six.flag_limit.dtype) == (np.int8, np.int32)
    hour = read(tmp_path / "hour.nc")
    assert hour.sizes["time"] == 24
    assert set(hour.review.values.ravel().tolist()) == {0}
    assert set(hour.flag_limit.values.ravel().tolist()) == {1}
    assert "flag_flat" not in hour.coords and "flag_outside_band" not in hour.coords


def test_predictions_have_no_position_and_no_flags(gages, tmp_path):
    gages.reply(TIDE)

    gages.water(TIDE, tmp_path / "t.nc")

    data = read(tmp_path / "t.nc")
    assert data.astronomical_tide.sizes["time"] == STEPS
    assert set(data.review.values.ravel().tolist()) == {0}
    assert not {"longitude", "latitude", "flag_limit"} & set(data.coords)


def test_replies_that_overlap_give_one_reading(gages, tmp_path):
    gages.reply(SIX, found=rows(SIX, 20), span="20240601-20240601")
    gages.reply(SIX, found=rows(SIX, 30), span="20240531-20240601")

    gages.water(SIX, tmp_path / "w.nc")

    data = read(tmp_path / "w.nc").isel(feature=0)
    assert int(data.source_has_time.sum()) == 30


@pytest.mark.parametrize(
    ("change", "named"),
    [({"v": "9.0"}, "number"), ({"f": "0,0,0,0"}, "flag_inferred"), ({"q": "p"}, "review")],
)
def test_replies_that_differ_are_refused_by_name(gages, tmp_path, change, named):
    gages.reply(SIX, found=rows(SIX, 20), span="20240601-20240601")
    gages.reply(SIX, found=rows(SIX, 20, {3: change}), span="20240531-20240601")

    with pytest.raises(ProcessingError, match=named):
        gages.water(SIX, tmp_path / "w.nc")


@pytest.mark.parametrize(
    ("reply", "message"),
    [
        ({"product": "hourly_height"}, "product 'hourly_height'"),
        ({"unit": "metric"}, "unit 'm'"),
        ({"clock": "lst"}, "clock 'lst'"),
        ({"datum": "MSL"}, "datum 'MSL'"),
        ({"inside": SECOND}, f"station {SECOND} inside"),
    ],
)
def test_a_reply_of_another_request_is_refused(gages, tmp_path, reply, message):
    gages.reply(SIX, **reply)

    with pytest.raises(ProcessingError, match=message):
        gages.water(SIX, tmp_path / "w.nc")


def test_two_entries_keep_their_own_station_and_datum(gages, tmp_path):
    gages.reply(SIX, FIRST, datum="NAVD")
    gages.reply(SIX, SECOND, datum="MSL")

    gages.water(SIX, tmp_path / "a.nc", (FIRST,), "NAVD")
    gages.water(SIX, tmp_path / "b.nc", (SECOND,), "MSL")

    for name, station, datum in (("a.nc", FIRST, "NAVD"), ("b.nc", SECOND, "MSL")):
        assert read(tmp_path / name).feature.values.tolist() == [station]
        assert json.loads(root_of(tmp_path / name)["datum"]) == datum


def test_a_changed_level_is_not_the_same_and_the_old_product_stays(gages, tmp_path):
    gages.reply(SIX)
    target = tmp_path / "w.nc"
    assert gages.water(SIX, target) == "made"
    gages.reply(SIX)
    assert gages.water(SIX, target) == "kept"
    before = target.read_bytes()
    gages.reply(SIX, found=rows(SIX, changed={5: {"v": "9.0"}}))

    with pytest.raises(ConfigurationError, match="source file"):
        gages.water(SIX, target)
    assert target.read_bytes() == before


def test_high_and_low_waters_are_refused_before_any_call():
    with pytest.raises(ConfigurationError, match="enabled_future"):
        adapter_for("tide_gage_high_low")
