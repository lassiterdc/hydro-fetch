"""MRMS version 12 from the public Amazon bucket ``noaa-mrms-pds``: two-minute rate and hourly Pass 2.

The bucket holds one folder for each product and UTC day, and each file is named by the time it is
for. A unit is one day.
"""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any, ClassVar

from hydro_fetch.acquisition.source import Adapter, Answer, Asked, FoundFile
from hydro_fetch.failures import RetrievalError

_BUCKET = "noaa-mrms-pds"
_REGION = "us-east-1"


class _Mrms(Adapter):
    product: ClassVar[str]
    """The folder of the product below ``CONUS``, which the names of its files repeat."""
    useful_requests = 4

    def make_source(self) -> Any:
        from hydro_fetch.acquisition.transfer import S3Source

        return S3Source(_BUCKET, region=_REGION)

    def look_up(self, asked: Asked) -> Answer:
        files: list[FoundFile] = []
        answered, holds, failed = set(), set(), []
        for day in asked.days:
            prefix = f"CONUS/{self.product}/{day:%Y%m%d}/"
            name = re.compile(re.escape(f"{prefix}MRMS_{self.product}_{day:%Y%m%d}-") + r"\d{6}\.grib2\.gz")
            try:
                listed = [item for item in self.source().list(prefix) if name.fullmatch(item.name)]
            except RetrievalError as error:
                failed.append((prefix, str(error)))
                continue
            answered.add(day)
            if listed:
                holds.add(day)
            files += [
                FoundFile(item.name, item.address, (day,), "all", item.mark, length=item.length) for item in listed
            ]
        names = {item.name for item in files}
        complete = {day.isoformat() for day in answered}
        gone = tuple(
            key for key, record in asked.recorded.items() if key not in names and complete.intersection(record.days)
        )
        return Answer(tuple(files), frozenset(answered), frozenset(holds), gone, tuple(failed))

    def unit_of(self, file: FoundFile) -> str:
        return f"{self.dataset}-{file.days[0]:%Y%m%d}"


class MrmsTwoMinute(_Mrms):
    """The precipitation rate, one file every two minutes."""

    dataset = "mrms_v12"
    product = "PrecipRate_00.00"
    waiting = timedelta(minutes=5)


class MrmsPass2(_Mrms):
    """The hourly Pass 2 amount, which arrives about an hour after its hour."""

    dataset = "mrms_pass2_1hr"
    product = "MultiSensor_QPE_01H_Pass2_00.00"
    waiting = timedelta(minutes=65)


ADAPTERS = (MrmsTwoMinute, MrmsPass2)
