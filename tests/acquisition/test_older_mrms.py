"""The two adapters of older MRMS, over replies in the form the archives give."""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from hydro_fetch.acquisition.claim import claimed
from hydro_fetch.acquisition.plan import make_plan
from hydro_fetch.acquisition.records import missing_files
from hydro_fetch.acquisition.retrieve import retrieve_unit
from hydro_fetch.acquisition.source import Asked
from hydro_fetch.acquisition.sources.older_mrms import MrmsIowaState, MrmsReanalysis, server_mark
from hydro_fetch.acquisition.transfer import TransferFailed, WebSource

from ._server import Answer, Clock, Server

DAY = date(2019, 6, 1)
FOLDER = "2019/06/01/mrms/ncep/PrecipRate"
CHANGED = "2026-12-28 18:02"
HEADER = "Tue, 29 Dec 2026 00:02:38 GMT"


def row(name: str, size: str, changed: str = CHANGED) -> str:
    return (
        f'<tr><td valign="top"><img src="/icons/compressed.gif" alt="[   ]"></td><td><a href="{name}">{name}</a></td>'
        f'<td align="right">{changed}  </td><td align="right">{size}</td><td>&nbsp;</td></tr>\n'
    )


def page(*rows: str, folder: str = FOLDER) -> bytes:
    return (
        f"<html>\n <head>\n  <title>Index of /{folder}</title>\n </head>\n <body>\n<h1>Index of /{folder}</h1>\n"
        "  <table>\n   <tr><th>Name</th><th>Last modified</th><th>Size</th></tr>\n"
        '<tr><td></td><td><a href="/2019/06/01/mrms/ncep/">Parent Directory</a></td><td>&nbsp;</td>'
        '<td align="right">  - </td></tr>\n' + "".join(rows) + "</table>\n</body></html>\n"
    ).encode()


def asked(*days: date) -> Asked:
    return Asked(days, None, None, None, {}, None, None, lambda: datetime.now(UTC))


def iowa(server: Server) -> MrmsIowaState:
    adapter = MrmsIowaState(WebSource(mark_header="Last-Modified", mark_form=server_mark))
    adapter.archive = server.url
    return adapter


def test_a_page_of_iowa_state_gives_files_bounds_and_marks():
    names = ["PrecipRate_00.00_20190601-000000.grib2.gz", "MRMS_PrecipRate_20190601-000200.grib2.gz"]
    body = page(row(names[0], "783K"), row(names[1], "1.2M"), row("PrecipRate_00.00_20190602-000000.grib2.gz", "9K"))
    with Server(lambda request: Answer(body=body)) as server:
        adapter = iowa(server)
        answer = adapter.look_up(asked(DAY))

    assert [(item.name, item.length, item.most_bytes, item.mark) for item in answer.files] == [
        (f"{FOLDER}/{names[0]}", None, 784 * 1024, CHANGED),
        (f"{FOLDER}/{names[1]}", None, round(1.3 * 1024**2), CHANGED),
    ]
    assert answer.files[0].address == f"{server.url}/{FOLDER}/{names[0]}"
    assert (answer.answered, answer.holds, answer.failed) == ({DAY}, {DAY}, ())
    assert adapter.unit_of(answer.files[0]) == "mrms_v11-20190601"


def test_the_header_of_a_reply_has_the_time_of_the_page():
    assert server_mark(HEADER) == CHANGED


@pytest.mark.parametrize(
    "answer",
    [
        Answer(status=403),
        Answer(body=b"<html><title>Outage</title></html>"),
        Answer(body=page(folder="2019/06/02/mrms/ncep/PrecipRate")),
        Answer(body=page('<a href="PrecipRate_00.00_20190601-000000.grib2.gz">x</a>')),
    ],
    ids=["status", "other page", "page of another day", "link without size"],
)
def test_a_page_in_another_form_or_another_status_is_a_failure(answer: Answer):
    with Server(lambda request: answer) as server:
        found = iowa(server).look_up(asked(DAY))

    assert (found.answered, found.files, len(found.failed)) == (frozenset(), (), 1)


@pytest.mark.parametrize(("header", "whole"), [(HEADER, True), ("Tue, 29 Dec 2026 00:03:01 GMT", False)])
def test_a_file_of_iowa_state_is_fetched_when_its_time_of_change_is_that_of_the_page(tmp_path: Path, header, whole):
    name = "PrecipRate_00.00_20190601-000000.grib2.gz"
    content = b"packed" * 100

    def respond(request):
        if request.path.endswith("/"):
            return Answer(body=page(row(name, "1K")))
        return Answer(body=content, headers={"Last-Modified": header})

    clock = Clock()
    with Server(respond) as server:
        adapter = iowa(server)
        item = adapter.look_up(asked(DAY)).files[0]
        unit = {"unit": "mrms_v11-20190601", "dataset": "mrms_v11", "files": [item.to_data()]}
        unit["most_bytes"] = item.most_bytes
        with claimed(tmp_path, "run"):
            if not whole:
                with pytest.raises(TransferFailed, match="differs from the listed"):
                    retrieve_unit(adapter, unit, root=tmp_path, run="run", job="t", keep=True, sleep=clock.sleep)
                return
            record = retrieve_unit(adapter, unit, root=tmp_path, run="run", job="t", keep=True, sleep=clock.sleep)

    assert record.files[0].sha256 == hashlib.sha256(content).hexdigest()
    assert missing_files(tmp_path, record) == []
    assert server.requests[-1].header("if-match") is None


def test_a_yearly_archive_gives_its_days_and_its_digest_is_that_of_the_archive(tmp_path: Path):
    archive = bytes(range(256)) * 4096

    def respond(request):
        return Answer(body=archive, headers={"Last-Modified": HEADER})

    with Server(respond) as server:
        adapter = MrmsReanalysis(WebSource(mark_header="Last-Modified"))
        adapter.archive = server.url
        answer = adapter.look_up(asked(date(2001, 4, 15), date(2001, 4, 16)))
        [item] = answer.files
        plan = make_plan(_Request(), [_Found(answer.files)], {"e": [date(2001, 4, 15)]}, adapter_of=lambda _: adapter)
        [unit] = plan["units"]
        with claimed(tmp_path, "run"):
            record = retrieve_unit(adapter, unit, root=tmp_path, run="run", job="t", keep=True)

    assert (item.name, item.address) == ("MRMS_PrecipRate_2001.tar", f"{server.url}/MRMS_PrecipRate_2001.tar")
    assert (item.length, item.mark, len(item.days)) == (len(archive), HEADER, 365)
    assert answer.holds == {date(2001, 4, 15), date(2001, 4, 16)}
    assert (unit["unit"], unit["most_bytes"]) == ("mrms_reanalysis-2001", len(archive))
    assert record.files[0].sha256 == hashlib.sha256(archive).hexdigest()
    assert [(request.method, request.header("if-match")) for request in server.requests] == [
        ("HEAD", None),
        ("GET", None),
    ]


def test_a_year_the_archive_refuses_stays_unanswered():
    with Server(lambda request: Answer(status=404)) as server:
        adapter = MrmsReanalysis(WebSource())
        adapter.archive = server.url
        answer = adapter.look_up(asked(date(2001, 4, 15)))

    assert (answer.answered, answer.files, len(answer.failed)) == (frozenset(), (), 1)


class _Reads:
    days = (date(2001, 4, 15),)


class _Request:
    def reads(self, label, days):
        return {("mrms_reanalysis", None): _Reads()}


class _Found:
    dataset = "mrms_reanalysis"
    station = None

    def __init__(self, files):
        self.files = files
