"""Older MRMS from two archives: Iowa State's daily pages and the yearly reanalysis files of NSSL.

Iowa State serves one page for each day with a link for each file. The page states a rounded size,
so a file has an upper bound and no length, and its mark is the time of last change in the local
time of the server, to the minute. The reanalysis is one ``tar`` file for each year; only its
headers are asked for, and the whole file is one unit. Neither archive unpacks anything here.
The certificate of the reanalysis server has expired. That one certificate is accepted by its
fingerprint, for that host alone.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from email.utils import parsedate_to_datetime
from typing import Any, ClassVar
from zoneinfo import ZoneInfo

from hydro_fetch.acquisition.source import Adapter, Answer, Asked, FoundFile
from hydro_fetch.failures import RetrievalError
from hydro_fetch.markers import replaces

_IOWA = "https://mtarchive.geol.iastate.edu"
_REANALYSIS_HOST = "griffin-objstore.opensciencedatacloud.org"
_REANALYSIS = f"https://{_REANALYSIS_HOST}/noaa-mrms-reanalysis"
# SHA-256 of the leaf certificate of that host, which expired on 2024-04-23.
_REANALYSIS_CERTIFICATE = (
    "DC:BA:93:52:1E:12:A7:C3:58:5A:2B:F1:6F:E6:2A:9C:63:B3:9F:33:8B:9B:75:BB:FD:7E:AE:A4:3F:7C:94:14"
)
_SERVER_ZONE = "America/Chicago"
_MARK_FORM = "%Y-%m-%d %H:%M"
_ROW = re.compile(
    r'<a href="(?P<link>[^"]+)">[^<]*</a></td>\s*<td align="right">(?P<changed>\d{4}-\d{2}-\d{2} \d{2}:\d{2})\s*</td>'
    r'\s*<td align="right">\s*(?P<number>\d+(?:\.\d+)?)(?P<unit>[KMG]?)\s*</td>'
)
_LINK = re.compile(r'href="([^"]+\.grib2\.gz)"')
_UNITS = {"": 1, "K": 1024, "M": 1024**2, "G": 1024**3}


def server_mark(last_modified: str) -> str:
    """Bring a ``Last-Modified`` header to the form in which the page of Iowa State shows a time."""
    moment = parsedate_to_datetime(last_modified)
    return moment.astimezone(ZoneInfo(_SERVER_ZONE)).strftime(_MARK_FORM)


def _upper_bound(number: str, unit: str) -> int:
    """The largest size that the rounded size of a page can stand for: one step of its last digit more."""
    step = 10.0 ** -len(number.partition(".")[2])
    return round((float(number) + step) * _UNITS[unit])


def _gone(asked: Asked, names: set[str], answered: set[date]) -> tuple[str, ...]:
    """The recorded files that lie in an answered day and that the complete answer no longer holds."""
    complete = {day.isoformat() for day in answered}
    return tuple(
        name for name, record in asked.recorded.items() if name not in names and complete.intersection(record.days)
    )


class MrmsIowaState(Adapter):
    """The version 11 rate from the archive of Iowa State, one page for each day."""

    dataset = "mrms_v11"
    last_day: ClassVar[date] = date(2020, 10, 14)
    archive: str = _IOWA

    def make_source(self) -> Any:
        """A web source that reads the mark from the time of last change."""
        from hydro_fetch.acquisition.transfer import WebSource

        return WebSource(mark_header="Last-Modified", mark_form=server_mark)

    @replaces(
        "_old_code_to_refactor/hpc/c_download_mrms_mesonet.sh:1-102",
        pair_id="older-mrms-iowa-days",
    )
    @replaces(
        "_old_code_to_refactor/hpc/_da_cmbn_to_dly_ncs_frmtd_for_RainyDay.py:182-410",
        pair_id="older-mrms-damaged-file",
    )
    def look_up(self, asked: Asked) -> Answer:
        """Read the page of each day."""
        files: list[FoundFile] = []
        answered: set[date] = set()
        holds: set[date] = set()
        failed: list[tuple[str, str]] = []
        for day in asked.days:
            folder = f"{day:%Y/%m/%d}/mrms/ncep/PrecipRate"
            address = f"{self.archive}/{folder}/"
            try:
                listed = list(self.source().list(address, lambda reply, day=day: (self._read(reply, day), None)))
            except RetrievalError as error:
                failed.append((address, str(error)))
                continue
            answered.add(day)
            if listed:
                holds.add(day)
            files += listed
        names = {item.name for item in files}
        return Answer(tuple(files), frozenset(answered), frozenset(holds), _gone(asked, names, answered), tuple(failed))

    def _read(self, reply: Any, day: date) -> list[FoundFile]:
        """Read the page of one day; a page in another form is a failure."""
        folder = f"{day:%Y/%m/%d}/mrms/ncep/PrecipRate"
        text = reply.content.decode("iso-8859-1")
        if f"<title>Index of /{folder}</title>" not in text or "<table>" not in text or "Last modified" not in text:
            raise RetrievalError(f"{self.archive}/{folder}/: the page is not the index of the day")
        rows = {match["link"]: match for match in _ROW.finditer(text)}
        unread = [link for link in _LINK.findall(text) if link not in rows]
        if unread:
            raise RetrievalError(f"{self.archive}/{folder}/: a file has no time and size: {unread[0]}")
        name = re.compile(rf"[A-Za-z0-9_.]*PrecipRate[A-Za-z0-9_.]*_{day:%Y%m%d}-\d{{6}}\.grib2\.gz")
        return [
            FoundFile(
                f"{folder}/{link}",
                f"{self.archive}/{folder}/{link}",
                (day,),
                "all",
                row["changed"],
                most_bytes=_upper_bound(row["number"], row["unit"]),
            )
            for link, row in rows.items()
            if name.fullmatch(link)
        ]

    def unit_of(self, file: FoundFile) -> str:
        """One day is one unit."""
        return f"{self.dataset}-{file.days[0]:%Y%m%d}"


class MrmsReanalysis(Adapter):
    """The reanalysis rate of 2001 to 2011, one file for each year."""

    dataset = "mrms_reanalysis"
    last_day: ClassVar[date] = date(2011, 12, 31)
    archive: str = _REANALYSIS

    def make_source(self) -> Any:
        """A web source with the mark from the time of last change and the server's certificate pinned."""
        from hydro_fetch.acquisition.transfer import WebSource

        return WebSource(mark_header="Last-Modified", expired_certificate=(_REANALYSIS_HOST, _REANALYSIS_CERTIFICATE))

    @replaces(
        "_old_code_to_refactor/hpc/aa_download_mrms_nssl.sh:1-36",
        pair_id="older-mrms-reanalysis-year",
    )
    @replaces(
        "_old_code_to_refactor/hpc/ab_unzip_mrms_grib_nssl.sh:1-52",
        pair_id="older-mrms-reanalysis-unzip",
    )
    def look_up(self, asked: Asked) -> Answer:
        """Ask for the headers of the archive of each year."""
        files: list[FoundFile] = []
        answered: set[date] = set()
        failed: list[tuple[str, str]] = []
        for year in sorted({day.year for day in asked.days}):
            name = f"MRMS_PrecipRate_{year}.tar"
            address = f"{self.archive}/{name}"
            try:
                headers = {key.lower(): value for key, value in self.source().head(address).headers.items()}
                length, mark = headers.get("content-length"), headers.get("last-modified")
                if length is None or not length.isdigit() or mark is None:
                    raise RetrievalError(f"{address}: the reply states no length or no time of last change")
            except RetrievalError as error:
                failed.append((address, str(error)))
                continue
            first = date(year, 1, 1)
            days = tuple(first + timedelta(days=step) for step in range((date(year + 1, 1, 1) - first).days))
            files.append(FoundFile(name, address, days, "all", mark, length=int(length)))
            answered.update(day for day in asked.days if day.year == year)
        names = {item.name for item in files}
        return Answer(
            tuple(files), frozenset(answered), frozenset(answered), _gone(asked, names, answered), tuple(failed)
        )

    def unit_of(self, file: FoundFile) -> str:
        """One yearly archive is one unit."""
        return f"{self.dataset}-{file.days[0].year}"


ADAPTERS = (MrmsIowaState, MrmsReanalysis)
