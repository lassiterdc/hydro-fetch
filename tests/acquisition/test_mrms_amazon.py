"""The adapters of the Amazon bucket, over listings in the form the bucket gave on 31 December 2026."""

from __future__ import annotations

from datetime import date

import pytest

from hydro_fetch.acquisition.source import Asked, adapter_for
from hydro_fetch.acquisition.transfer import S3Source

from ._server import Answer, S3View, Server, s3_error

DAY = date(2024, 6, 1)
PRODUCTS = {"mrms_v12": "PrecipRate_00.00", "mrms_pass2_1hr": "MultiSensor_QPE_01H_Pass2_00.00"}


def key(product: str, day: date, clock: str) -> str:
    return f"CONUS/{product}/{day:%Y%m%d}/MRMS_{product}_{day:%Y%m%d}-{clock}.grib2.gz"


def asked(*days: date, recorded=()) -> Asked:
    return Asked(days, None, None, None, {name: Recorded() for name in recorded}, None, None, lambda: None)


class Recorded:
    days = (DAY.isoformat(),)


@pytest.mark.parametrize(("dataset", "product"), PRODUCTS.items())
def test_a_look_up_finds_the_files_of_each_day_by_their_key(dataset: str, product: str):
    objects = {key(product, DAY, "000000"): b"a", key(product, DAY, "010000"): b"bb"}
    objects[f"CONUS/{product}/{DAY:%Y%m%d}/index.html"] = b"no file of the product"
    with Server(S3View("noaa-mrms-pds", objects)) as server:
        source = S3Source("noaa-mrms-pds", region="us-east-1", endpoint_url=server.url)
        adapter = adapter_for(dataset, source=source)
        gone = key(product, DAY, "020000")

        answer = adapter.look_up(asked(DAY, date(2024, 6, 2), recorded=[gone]))

    assert [(item.name, item.days, item.area, item.length) for item in answer.files] == [
        (key(product, DAY, "000000"), (DAY,), "all", 1),
        (key(product, DAY, "010000"), (DAY,), "all", 2),
    ]
    assert answer.files[0].address == f"s3://noaa-mrms-pds/{key(product, DAY, '000000')}"
    assert answer.files[0].mark == '"0cc175b9c0f1b6a831c399e269772661"'
    assert answer.answered == {DAY, date(2024, 6, 2)}
    assert answer.holds == {DAY}
    assert answer.withdrawn == (gone,)
    assert adapter.unit_of(answer.files[0]) == f"{dataset}-20240601"


def test_a_failed_listing_leaves_its_day_open_and_takes_nothing_back():
    def respond(request) -> Answer:
        return s3_error(403, "AccessDenied")

    with Server(respond) as server:
        source = S3Source("noaa-mrms-pds", region="us-east-1", endpoint_url=server.url)
        answer = adapter_for("mrms_v12", source=source).look_up(
            asked(DAY, recorded=[key("PrecipRate_00.00", DAY, "000000")])
        )

    assert (answer.answered, answer.withdrawn, [call for call, _ in answer.failed]) == (
        frozenset(),
        (),
        ["CONUS/PrecipRate_00.00/20240601/"],
    )
