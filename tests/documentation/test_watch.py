"""The looks at the sources, with made-up sources: an outage, a broken form and a changed file."""

from __future__ import annotations

import gzip
import shutil
import sys
from datetime import date
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "docs"))

import stored  # noqa: E402
import watch_sources  # noqa: E402

from hydro_fetch.acquisition import transfer  # noqa: E402

STORED = ROOT / "scripts" / "docs" / "stored"
HOURLY = "CONUS/MultiSensor_QPE_01H_Pass2_00.00/20231010/MRMS_MultiSensor_QPE_01H_Pass2_00.00_20231010-050000.grib2.gz"
DAY = date(2023, 10, 10)


class Silent(transfer.S3Source):
    """A source at an address where nothing listens, which repeats without pausing."""

    def __init__(self) -> None:
        super().__init__("noaa-mrms-pds", region="us-east-1", endpoint_url="http://127.0.0.1:1")

    def list(self, prefix: str = ""):
        return super().list(prefix, sleep=lambda _: None)


def remote(tmp_path: Path, content: bytes) -> transfer.StoredSource:
    """A source whose one file of the newest day holds `content`."""
    folder = tmp_path / "remote"
    (folder / HOURLY).parent.mkdir(parents=True)
    (folder / HOURLY).write_bytes(content)
    return transfer.StoredSource(folder)


def test_a_source_that_holds_the_expected_form_is_sound(tmp_path):
    found = watch_sources.look("mrms_pass2_1hr", remote(tmp_path, (STORED / HOURLY).read_bytes()), today=DAY)
    assert found.state == "sound", found.detail


def test_a_source_that_gives_no_answer_is_an_outage():
    found = watch_sources.look("mrms_pass2_1hr", Silent(), today=DAY)
    assert found.state == "outage", found.detail
    assert watch_sources.report([found]) == 0


@pytest.mark.parametrize(
    "content",
    [
        b"<html>maintenance</html>",
        gzip.compress(b"<html>maintenance</html>"),
        # A sound message for another hour than the name states.
        (STORED / HOURLY.replace("-050000", "-040000")).read_bytes(),
    ],
)
def test_a_source_that_answers_in_another_form_is_broken(tmp_path, content):
    found = watch_sources.look("mrms_pass2_1hr", remote(tmp_path, content), today=DAY)
    assert found.state == "broken", found.detail
    assert watch_sources.report([found]) == 1


def test_a_source_without_a_recent_file_is_broken(tmp_path):
    source = remote(tmp_path, (STORED / HOURLY).read_bytes())
    found = watch_sources.look("mrms_pass2_1hr", source, today=date(2024, 1, 1))
    assert found.state == "broken", found.detail


def test_a_stored_file_that_differs_is_reported_in_bytes_and_in_form(tmp_path):
    there = tmp_path / "there"
    shutil.copytree(STORED, there)
    rows = yaml.safe_load((STORED / "files.yaml").read_text(encoding="utf-8"))["files"]
    changed, repacked, gone = (rows[index]["file"] for index in (0, 1, 2))
    (there / changed).write_bytes(b"other")
    data = (there / repacked).read_bytes()
    (there / repacked).write_bytes(gzip.compress(gzip.decompress(data), mtime=1))
    (there / gone).unlink()
    looks = {item.name: item for item in stored.compare(STORED, lambda _: transfer.StoredSource(there))}
    assert looks[changed].state == "broken"
    assert "has 5 bytes" in looks[changed].detail and "its form differs" in looks[changed].detail
    assert looks[repacked].state == "broken"
    assert "its form is the expected one" in looks[repacked].detail
    assert looks[gone].state == "broken"
    assert [item.state for name, item in looks.items() if name not in (changed, repacked, gone)] == ["sound"] * 3


def test_a_source_that_gives_no_answer_to_a_comparison_is_an_outage():
    assert {item.state for item in stored.compare(STORED, lambda _: Silent())} == {"outage"}
