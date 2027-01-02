"""The tide gage adapter on recorded replies: conditions 17 to 21 of the plan."""

from __future__ import annotations

import io
import json
from datetime import UTC, date, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
import urllib3

from hydro_fetch.acquisition.claim import claimed
from hydro_fetch.acquisition.look_up import look_up
from hydro_fetch.acquisition.records import SourceChanged
from hydro_fetch.acquisition.retrieve import retrieve_unit
from hydro_fetch.acquisition.source import adapter_for
from hydro_fetch.acquisition.transfer import Repetition, WebSource
from hydro_fetch.failures import ConfigurationError, RetrievalError

SIX = "tide_gage_level_6min"
HOURLY = "tide_gage_level_1hr"
STATION = "8638610"
D1, D2, D3 = date(2024, 6, 1), date(2024, 6, 2), date(2024, 6, 3)
NOW = datetime(2024, 8, 1, tzinfo=UTC)
NO_DATA = {"error": {"message": "No data was found. This product may not be offered at this station."}}


def data(values: dict[date, str], flag: str = "0", key: str = "data") -> dict:
    return {key: [{"t": f"{day.isoformat()} 00:00", "v": value, "f": flag} for day, value in values.items()]}


class Service(WebSource):
    """Replies by the span of the request, as ``answer(first, last)`` gives them."""

    def __init__(self, answer):
        super().__init__()
        self.answer = answer
        self.asked: list[tuple[date, date]] = []

    def _open(self, method, address, headers=None):
        query = parse_qs(urlsplit(address).query)
        assert query["units"] == ["english"] and query["time_zone"] == ["gmt"]
        first, last = (date.fromisoformat(query[name][0]) for name in ("begin_date", "end_date"))
        self.asked.append((first, last))
        answer = self.answer(first, last)
        status, body = answer if isinstance(answer, tuple) else (200, answer)
        content = body if isinstance(body, bytes) else json.dumps(body).encode()
        response = urllib3.HTTPResponse(
            io.BytesIO(content), headers={"Content-Length": str(len(content))}, status=status, preload_content=False
        )
        return response, address


def full(first, last):
    return data({first + timedelta(days=n): "1.0" for n in range((last - first).days + 1)})


def run(tmp_path, answer, first=D1, last=D3, *, dataset=SIX, run="r1", datum="NAVD", **options):
    service = Service(answer)
    adapter = type(adapter_for(dataset))(service, repetition=Repetition(attempts=2, pause=0.0))
    listing, found = look_up(
        adapter,
        first,
        last,
        root=tmp_path / "store",
        run=run,
        folder=tmp_path / run,
        now=NOW,
        station=STATION,
        datum=datum,
        **options,
    )
    states = {day: state.value for day, state in listing.days.items()}
    return service, adapter, states, found


def replies(tmp_path, run="r1"):
    folder = tmp_path / "store" / "runs" / run / "replies"
    return sorted(path for path in folder.rglob("*") if path.is_file())


def retrieve(tmp_path, adapter, found, run="r1", **options):
    with claimed(tmp_path / "store", run):
        return [
            retrieve_unit(
                adapter,
                {
                    "dataset": adapter.dataset,
                    "unit": adapter.unit_of(item),
                    "files": [item.to_data()],
                    "most_bytes": item.length,
                },
                root=tmp_path / "store",
                run=run,
                job="j",
                keep=True,
                **options,
            )
            for item in found.files
        ]


def test_days_without_a_value_are_asked_alone(tmp_path):
    def answer(first, last):
        return data({D1: "1.0"}) if first == D1 else data({D2: "2.0", D3: "3.0"})

    service, _, states, found = run(tmp_path, answer)

    assert service.asked == [(D1, D3), (D2, D3)]
    assert states == {D1: "published", D2: "published", D3: "published"}
    assert [item.days for item in found.files] == [(D1,), (D2, D3)]


def test_a_day_left_over_that_has_rows_without_a_value_is_not_published(tmp_path):
    def answer(first, last):
        return data({D1: "1.0", D2: "", D3: ""}) if first == D1 else data({D2: "", D3: ""})

    service, _, states, _ = run(tmp_path, answer)

    assert service.asked == [(D1, D3), (D2, D3), (D2, D2), (D3, D3)]
    assert states == {D1: "published", D2: "not_published", D3: "not_published"}
    assert len(replies(tmp_path)) == 1


def test_a_recorded_single_day_without_a_value_is_not_sent_twice(tmp_path):
    _, adapter, _, found = run(tmp_path, full, D2, D2)
    retrieve(tmp_path, adapter, found)
    with pytest.raises(SourceChanged) as changed:
        run(tmp_path, lambda first, last: data({D2: ""}), D2, D2, run="r2")

    service, _, states, _ = run(
        tmp_path, lambda first, last: data({D2: ""}), D2, D2, run="r3", accepted=[changed.value.digest]
    )

    assert service.asked == [(D2, D2)]
    assert states == {D2: "not_published"}


@pytest.mark.parametrize(
    ("answer", "state"),
    [
        (NO_DATA, "not_published"),
        ((400, {"error": {"message": "Wrong Datum"}}), "unanswered"),
        (b'{"data": [', "unanswered"),
        ({"error": {"message": "something else"}}, "unanswered"),
        ((504, b"busy"), "unanswered"),
    ],
)
def test_classes_of_replies(tmp_path, answer, state):
    _, _, states, found = run(tmp_path, lambda first, last: answer, D1, D1)

    assert states == {D1: state}
    assert found.files == ()
    assert bool(found.failed) == (state == "unanswered")
    assert replies(tmp_path) == []


def test_a_request_without_a_datum_is_refused_before_any_call(tmp_path):
    with pytest.raises(ConfigurationError, match="datum"):
        run(tmp_path, pytest.fail, datum=None)


@pytest.mark.parametrize(
    ("dataset", "spans"),
    [
        (
            SIX,
            [
                (date(2023, 12, 31), date(2023, 12, 31)),
                (date(2024, 1, 1), date(2024, 1, 31)),
                (date(2024, 2, 1), date(2024, 2, 2)),
            ],
        ),
        (HOURLY, [(date(2023, 12, 31), date(2023, 12, 31)), (date(2024, 1, 1), date(2024, 2, 2))]),
    ],
)
def test_no_span_is_longer_than_documented(tmp_path, dataset, spans):
    service, *_ = run(tmp_path, full, date(2023, 12, 31), date(2024, 2, 2), dataset=dataset)

    assert service.asked == spans


def test_predictions_are_read_under_their_own_key(tmp_path):
    answer = data({D1: "1.0"}, key="predictions")

    *_, states, _ = run(tmp_path, lambda first, last: answer, D1, D1, dataset="tide_gage_prediction_6min")

    assert states == {D1: "published"}


def test_each_look_up_replaces_only_its_own_replies(tmp_path):
    run(tmp_path, full)
    run(tmp_path, full, dataset=HOURLY)
    assert len(replies(tmp_path)) == 2

    *_, found = run(tmp_path, full, D1, D1)

    assert len(replies(tmp_path)) == 2
    assert found.facts == {"stored_bytes": sum(path.stat().st_size for path in replies(tmp_path))}


def test_the_limit_counts_all_replies_of_the_run_and_stops_before_it_is_passed(tmp_path):
    run(tmp_path, full)
    kept = replies(tmp_path)
    used = kept[0].stat().st_size

    with pytest.raises(RetrievalError, match=f"limit of {used + 10} bytes; {used} bytes are stored"):
        run(tmp_path, full, dataset=HOURLY, most_bytes=used + 10)

    assert replies(tmp_path) == kept


def test_the_retrieval_records_the_bytes_of_the_look_up(tmp_path):
    _, adapter, _, found = run(tmp_path, full)
    before = replies(tmp_path)[0].read_bytes()

    (record,) = retrieve(tmp_path, adapter, found)

    assert (tmp_path / "store" / record.files[0].path).read_bytes() == before


def test_a_recorded_request_is_sent_again_and_a_changed_flag_is_reported(tmp_path):
    _, adapter, _, found = run(tmp_path, full, D1, D2)
    retrieve(tmp_path, adapter, found)

    def changed_flag(first, last):
        return data({D1: "1.0", D2: "1.0"}, flag="1") if first == D1 else full(first, last)

    service, adapter, _, found = run(tmp_path, changed_flag, D1, D3, run="r2")

    assert service.asked == [(D1, D2), (D3, D3)]
    with pytest.raises(SourceChanged):
        retrieve(tmp_path, adapter, found, run="r2")


def test_no_data_for_recorded_data_is_a_withdrawal_and_a_failure_is_not(tmp_path):
    _, adapter, _, found = run(tmp_path, full)
    retrieve(tmp_path, adapter, found)

    *_, states, found = run(tmp_path, lambda first, last: (504, b"busy"), run="r2")
    assert states == dict.fromkeys((D1, D2, D3), "unanswered")

    with pytest.raises(SourceChanged) as changed:
        run(tmp_path, lambda first, last: NO_DATA, run="r3")
    *_, states, found = run(tmp_path, lambda first, last: NO_DATA, run="r4", accepted=[changed.value.digest])

    assert states == dict.fromkeys((D1, D2, D3), "not_published")
    assert found.files == ()
    assert replies(tmp_path, "r4") == []


def test_high_and_low_waters_are_refused_with_their_state():
    with pytest.raises(ConfigurationError, match="enabled_future"):
        adapter_for("tide_gage_high_low")


def test_the_files_of_two_stations_state_different_areas(tmp_path):
    """A derived product keeps one checksum for a dataset, days and area, so the area names the station."""
    areas = []
    for station in ("8638610", "8639348"):
        service = Service(full)
        adapter = type(adapter_for(SIX))(service, repetition=Repetition(attempts=2, pause=0.0))
        _, found = look_up(
            adapter,
            D1,
            D1,
            root=tmp_path / station / "store",
            run="r1",
            folder=tmp_path / station / "r1",
            now=NOW,
            station=station,
            datum="NAVD",
        )
        areas.append({item.area for item in found.files})
    assert areas == [{"station 8638610"}, {"station 8639348"}]
