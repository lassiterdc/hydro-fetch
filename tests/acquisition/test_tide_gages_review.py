"""Reviewer's tests of the tide gage adapter: days left over, a new start, and two datums at a station."""

from __future__ import annotations

from datetime import timedelta

import pytest

from hydro_fetch.failures import ConfigurationError
from hydro_fetch.query import project, request
from hydro_fetch.query.span import CoverageListing, DayState

from .test_tide_gages import D1, D2, D3, STATION, data, full, replies, run


def test_a_reply_that_settles_no_day_is_followed_by_one_request_for_each_day(tmp_path):
    def answer(first, last):
        return data({D1: "", D2: "", D3: ""}) if first != last else data({first: "1.0" if first == D2 else ""})

    service, _, states, found = run(tmp_path, answer)

    assert service.asked == [(D1, D3), (D1, D1), (D2, D2), (D3, D3)]
    assert states == {D1: "not_published", D2: "published", D3: "not_published"}
    assert [item.days for item in found.files] == [(D2,)]
    assert len(replies(tmp_path)) == 1


def test_a_new_start_removes_what_a_killed_look_up_left(tmp_path):
    folder = tmp_path / "store" / "runs" / "r1" / "replies"
    own = folder / "tide_gage_level_6min" / STATION / "water_level"
    own.mkdir(parents=True)
    (own / "old.json").write_bytes(b"old")
    (folder / "0123456789abcdef.part").write_bytes(b"cut")

    *_, found = run(tmp_path, full)

    assert [path.relative_to(folder).as_posix() for path in replies(tmp_path)] == [
        f"tide_gage_level_6min/{item.name}" for item in found.files
    ]


def _project(tmp_path, datums):
    folder = tmp_path / "estate" / "n" / "n"
    folder.mkdir(parents=True)
    entries = "".join(
        f"  {label}:\n    quantity: water_surface_elevation\n    datasets: [tide_gage_level_6min]\n"
        f"    class: time_series\n    timestep: PT6M\n    datum: {datum}\n    steps: []\n"
        f'    stations: [{{agency: noaa_coops, id: "{STATION}"}}]\n'
        for label, datum in zip(("a", "b"), datums, strict=True)
    )
    (folder / "fetch.yaml").write_text(
        f"time: {{first: {D1}, last: {D3}}}\nextent: full_domain\nproducts:\n{entries}"
        "raw_store: null\nretain_raw: false\n",
        encoding="utf-8",
    )
    machines = tmp_path / "estate" / "machines"
    machines.mkdir()
    (machines / "m.yaml").write_text("description: m\noutputs_root: /tmp/out\nstores: {}\n", encoding="utf-8")
    return project.load_project("n", "n", estate=tmp_path / "estate", machine="m")


def _first_part(tmp_path, datums):
    listing = CoverageListing(
        dataset="tide_gage_level_6min",
        station=STATION,
        first=D1,
        last=D3,
        looked_up_at="2024-08-01T00:00:00Z",
        days={D1 + timedelta(days=n): DayState.published for n in range((D3 - D1).days + 1)},
    )
    return request.first_part(_project(tmp_path, datums), [listing])


def test_two_entries_with_one_datum_at_a_station_are_accepted(tmp_path):
    first, _ = _first_part(tmp_path, ("NAVD", "NAVD"))

    assert [entry["datum"] for entry in first["entries"].values()] == ["NAVD", "NAVD"]


def test_two_entries_with_two_datums_at_a_station_are_refused(tmp_path):
    with pytest.raises(ConfigurationError, match="datum"):
        _first_part(tmp_path, ("NAVD", "MSL"))
