"""Replies the tide gage adapter itself fetched, planned and retrieved, turned into a product."""

from __future__ import annotations

import io
import json
from datetime import UTC, date, datetime
from urllib.parse import parse_qs, urlsplit

import numpy as np
import pytest
import urllib3

from hydro_fetch.acquisition.claim import claimed
from hydro_fetch.acquisition.look_up import look_up
from hydro_fetch.acquisition.plan import make_plan
from hydro_fetch.acquisition.retrieve import retrieve_unit
from hydro_fetch.acquisition.source import adapter_for
from hydro_fetch.acquisition.transfer import Repetition, WebSource
from hydro_fetch.delivery.deliver import load
from hydro_fetch.failures import ProcessingError
from hydro_fetch.normalization.normalize import inputs_for, normalize
from tests.normalization.test_normalize import RUN, World

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")

SIX, TIDE = "tide_gage_level_6min", "tide_gage_prediction_6min"
STATIONS = ("8638610", "8637689")
DAY = date(2024, 6, 1)


class Service(WebSource):
    def __init__(self, key: str, times: tuple[str, ...]):
        super().__init__()
        self.key, self.times = key, times

    def _open(self, method, address, headers=None):
        station = parse_qs(urlsplit(address).query)["station"][0]
        rows = [{"t": f"{DAY.isoformat()} {time}", "v": "1.000"} for time in self.times]
        document = {self.key: rows}
        if self.key == "data":
            rows[0] |= {"q": "v", "f": "1,0,0,0"}
            for row in rows[1:]:
                row |= {"q": "p", "f": "2,0,0,0"}
            document["metadata"] = {"id": station, "lat": "37.0", "lon": "-76.5"}
        content = json.dumps(document).encode()
        response = urllib3.HTTPResponse(
            io.BytesIO(content), headers={"Content-Length": str(len(content))}, status=200, preload_content=False
        )
        return response, address


def made(tmp_path, monkeypatch, dataset: str, times=("00:00", "00:06"), format: str = "netcdf"):
    """Look up, plan, retrieve and normalize one day at two stations; return what delivery loads."""
    world = World(tmp_path, monkeypatch)
    key = "predictions" if dataset == TIDE else "data"
    adapter = type(adapter_for(dataset))(Service(key, times), repetition=Repetition(attempts=1, pause=0.0))
    listings, found = [], []
    for station in STATIONS:
        listing, files = look_up(
            adapter,
            DAY,
            DAY,
            root=world.root,
            run="r1",
            folder=tmp_path / station,
            now=datetime(2024, 8, 1, tzinfo=UTC),
            station=station,
            datum="NAVD",
        )
        listings.append(listing)
        found.append(files)
    entry = {
        "quantity": "astronomical_tide" if dataset == TIDE else "water_surface_elevation",
        "datasets": [dataset],
        "class": "time_series",
        "timestep": "PT6M",
        "steps": [],
        "stations": [{"agency": "noaa_coops", "id": station} for station in STATIONS],
        "datum": "NAVD",
    }
    request = world.request(dataset, DAY, DAY, *listings, products={"water": entry})
    plan = make_plan(request, found, {"water": [DAY]})
    with claimed(world.root, "r1"):
        for unit in plan["units"]:
            retrieve_unit(adapter, unit, root=world.root, run="r1", job="j", keep=True)
    source = inputs_for(request, "water", [DAY], plan=plan, root=world.root, store="raw")
    target = tmp_path / f"w.{'nc' if format == 'netcdf' else format}"
    normalize(
        request, "water", [DAY], target, source=source, stores={"raw": world.root}, format=format, run_context=RUN
    )
    return load(target)[0]


@pytest.mark.parametrize("format", ["netcdf", "zarr"])
def test_retrieved_levels_are_read_by_delivery_with_their_marks(tmp_path, monkeypatch, format):
    data = made(tmp_path, monkeypatch, SIX, format=format)

    assert data.feature.values.tolist() == list(STATIONS)
    assert data.sizes["time"] == 240
    assert data.water_surface_elevation.values[:2, 0].tolist() == [np.float32(0.3048)] * 2
    assert data.source_has_time.values[:3, 1].tolist() == [True, True, False]
    assert data.review.values[:3, 1].tolist() == [2, 1, 0]
    assert data.flag_outside_band.values[:3, 1].tolist() == [-1, 2, -1]
    assert data.longitude.values.tolist() == [-76.5, -76.5]


def test_retrieved_predictions_are_read_by_delivery(tmp_path, monkeypatch):
    data = made(tmp_path, monkeypatch, TIDE)

    assert data.sizes == {"time": 240, "feature": 2}
    assert not {"longitude", "latitude"} & set(data.coords)


def test_a_time_off_the_step_is_refused_with_the_file_that_holds_it(tmp_path, monkeypatch):
    with pytest.raises(ProcessingError, match="2024-06-01T00:03:00") as refused:
        made(tmp_path, monkeypatch, SIX, times=("00:00", "00:03"))

    assert "water_level" in str(refused.value)
    print(refused.value)
