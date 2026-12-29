"""Tests of the stand-ins: stand-in programs, tide-station service, S3 store, clock and network refusal."""

from __future__ import annotations

import datetime
import gzip
import os
import socket
import subprocess
import urllib.request
from pathlib import Path

import numpy as np
import pytest
import xarray as xr

from hydro_fetch.equivalence import extraction_store as es
from hydro_fetch.equivalence import lift_runner as lr

from .._support import LEGACY, make_repo
from ..stand_ins import (
    BASIC_TOOLS,
    DEFAULT_TODAY,
    PROGRAMS,
    Clock,
    NetworkRefusedError,
    S3Store,
    StandIns,
    TideRequest,
    TideService,
    network_refused,  # noqa: F401 - importing the fixture makes its refusal autouse in this module
    refuse_network,
)


def _run(stand_ins: StandIns, args: list[str], *, cwd: Path | None = None, input: bytes | None = None):
    return subprocess.run(
        args,
        cwd=None if cwd is None else str(cwd),
        env={"PATH": stand_ins.path},
        input=input,
        capture_output=True,
        check=False,
    )


def test_the_path_holds_only_the_stand_in_folder_and_the_fixed_basic_tools(tmp_path):
    stand_ins = StandIns(tmp_path / "stand_ins")
    folder = tmp_path / "stand_ins"

    assert stand_ins.path == os.pathsep.join((str(folder), str(folder / ".basic")))
    assert stand_ins.basic_folder == folder / ".basic"
    for program in PROGRAMS:
        target = folder / program
        assert target.is_file()
        assert os.access(target, os.X_OK)
    for tool in BASIC_TOOLS:
        link = folder / ".basic" / tool
        assert link.is_symlink()
        assert link.resolve().is_file()

    found = _run(stand_ins, ["bash", "-c", "command -v wget"])
    assert found.returncode == 0
    assert found.stdout.decode().strip() == str(folder / "wget")

    piped = _run(stand_ins, ["bash", "-c", "echo hi | tr a-z A-Z"])
    assert piped.returncode == 0
    assert piped.stdout.decode().strip() == "HI"

    xargs_echo = _run(stand_ins, ["bash", "-c", "printf 'a\\nb\\n' | xargs"])
    assert xargs_echo.returncode == 0, xargs_echo.stderr.decode()
    assert xargs_echo.stdout.decode().split() == ["a", "b"]


def test_an_unlisted_program_is_not_found(tmp_path):
    stand_ins = StandIns(tmp_path / "stand_ins")

    for unlisted in ("python3", "curl", "not-a-real-program"):
        completed = _run(stand_ins, ["bash", "-c", f"{unlisted} --version"])
        assert completed.returncode == 127
        assert "command not found" in completed.stderr.decode()


def test_every_stand_in_program_logs_its_request(tmp_path):
    stand_ins = StandIns(tmp_path / "stand_ins")
    work = tmp_path / "work"
    work.mkdir()

    assert _run(stand_ins, ["wget", "-q", "https://example.test/a.txt"], cwd=work).returncode == 0
    assert _run(stand_ins, ["wget", "-q", "https://example.test/a.tar"], cwd=work).returncode == 0
    assert _run(stand_ins, ["tar", "-xf", "a.tar"], cwd=work).returncode == 0
    (work / "a.gz").write_bytes(gzip.compress(b"small\n"))
    assert _run(stand_ins, ["gunzip", "-c", "a.gz"], cwd=work).returncode == 0
    assert _run(stand_ins, ["module", "load", "awscli"], cwd=work).returncode == 0
    assert _run(stand_ins, ["sleep", "1"], cwd=work).returncode == 0
    assert _run(stand_ins, ["date", "+%Y%m%d"], cwd=work).returncode == 0
    assert _run(stand_ins, ["scontrol", "show", "job", "1"], cwd=work).returncode == 0
    assert _run(stand_ins, ["aws", "s3", "ls", "--no-sign-request", "s3://bucket/prefix/"], cwd=work).returncode == 0

    assert {request.program for request in stand_ins.requests()} == set(PROGRAMS)
    for program in PROGRAMS:
        assert stand_ins.requests(program), f"no request logged for {program}"


def test_wget_logs_its_address_and_writes_the_requested_file(tmp_path):
    stand_ins = StandIns(tmp_path / "stand_ins")
    work = tmp_path / "work"
    work.mkdir()
    url = "https://griffin.test/noaa-mrms-reanalysis/MRMS_PrecipRate_2001.txt"

    completed = _run(stand_ins, ["wget", "-q", "-c", url], cwd=work)

    assert completed.returncode == 0
    assert (work / "MRMS_PrecipRate_2001.txt").read_text() == "stand-in MRMS_PrecipRate_2001.txt\n"
    logged = stand_ins.requests("wget")
    assert len(logged) == 1
    assert logged[0].arguments == ("-q", "-c", url)
    assert logged[0].address == url
    assert Path(logged[0].cwd).resolve() == work.resolve()
    assert stand_ins.addresses() == [url]

    stand_ins.clear_requests()
    assert stand_ins.requests() == []


def test_wget_returns_a_listing_the_script_pipeline_reads(tmp_path):
    stand_ins = StandIns(tmp_path / "stand_ins")
    work = tmp_path / "work"
    work.mkdir()
    url = "https://mtarchive.test/2024/01/02/mrms/ncep/PrecipRate/"
    pipeline = rf"""
wget --quiet -r --no-parent -l1 -nd -A "*.grib2.gz" "{url}" -O listing.html
grep -a -oP 'href="\K[^"]+\.grib2\.gz' listing.html > file_list.txt
sort file_list.txt | uniq > sorted_file_list.txt
cat sorted_file_list.txt
"""

    completed = _run(stand_ins, ["bash", "-c", pipeline], cwd=work)

    assert completed.returncode == 0, completed.stderr.decode()
    assert completed.stdout.decode().split() == [
        "MRMS_PrecipRate_20240102-000000.grib2.gz",
        "MRMS_PrecipRate_20240102-010000.grib2.gz",
    ]
    assert stand_ins.addresses("wget") == [url]


def test_download_and_gunzip_pipeline_hands_back_a_small_file(tmp_path):
    stand_ins = StandIns(tmp_path / "stand_ins")
    work = tmp_path / "work"
    work.mkdir()
    name = "MRMS_PrecipRate_20240102-000000.grib2"
    url = f"https://mtarchive.test/2024/01/02/mrms/ncep/PrecipRate/{name}.gz"

    script = f'wget -q -O - "{url}" | gunzip -c > {name}'
    completed = _run(stand_ins, ["bash", "-c", script], cwd=work)

    assert completed.returncode == 0, completed.stderr.decode()
    assert (work / name).read_text() == f"stand-in {name}.gz\n"
    assert stand_ins.addresses("wget") == [url]
    assert stand_ins.requests("gunzip")[0].arguments == ("-c",)


def test_gunzip_strips_the_gz_suffix_and_removes_the_archive(tmp_path):
    stand_ins = StandIns(tmp_path / "stand_ins")
    work = tmp_path / "work"
    work.mkdir()
    archive = work / "a.grib2.gz"
    archive.write_bytes(gzip.compress(b"small\n"))

    completed = _run(stand_ins, ["gunzip", "a.grib2.gz"], cwd=work)

    assert completed.returncode == 0
    assert not archive.exists()
    assert (work / "a.grib2").read_bytes() == b"small\n"


def test_tar_extracts_the_small_archive_wget_returned(tmp_path):
    stand_ins = StandIns(tmp_path / "stand_ins")
    work = tmp_path / "work"
    work.mkdir()

    script = "wget -q -c https://griffin.test/MRMS_PrecipRate_2001.tar && tar -xf MRMS_PrecipRate_2001.tar && ls MRMS_PrecipRate_2001"
    completed = _run(stand_ins, ["bash", "-c", script], cwd=work)

    assert completed.returncode == 0, completed.stderr.decode()
    assert completed.stdout.decode().split() == ["MRMS_PrecipRate_2001.txt"]
    extracted = work / "MRMS_PrecipRate_2001" / "MRMS_PrecipRate_2001.txt"
    assert extracted.read_text() == "stand-in MRMS_PrecipRate_2001.tar\n"
    assert stand_ins.requests("tar")[0].arguments == ("-xf", "MRMS_PrecipRate_2001.tar")


def test_the_date_program_reads_the_stand_in_clock(tmp_path):
    stand_ins = StandIns(tmp_path / "stand_ins")

    day = _run(stand_ins, ["date", "+%Y%m%d"])
    assert day.returncode == 0
    assert day.stdout.decode().strip() == DEFAULT_TODAY.strftime("%Y%m%d")
    assert stand_ins.requests("date")[0].arguments == ("+%Y%m%d",)

    epoch = _run(stand_ins, ["date", "+%s"])
    moment = datetime.datetime(DEFAULT_TODAY.year, DEFAULT_TODAY.month, DEFAULT_TODAY.day, tzinfo=datetime.UTC)
    assert epoch.stdout.decode().strip() == str(int(moment.timestamp()))

    in_bash = _run(stand_ins, ["bash", "-c", "date +%Y%m%d"])
    assert in_bash.stdout.decode().strip() == DEFAULT_TODAY.strftime("%Y%m%d")

    other = StandIns(tmp_path / "other", clock=Clock(datetime.date(2030, 7, 4)))
    assert _run(other, ["bash", "-c", "date +%Y%m%d"]).stdout.decode().strip() == "20300704"


def test_module_sleep_and_scontrol_log_their_arguments(tmp_path):
    stand_ins = StandIns(tmp_path / "stand_ins")
    work = tmp_path / "work"
    work.mkdir()

    assert _run(stand_ins, ["module", "purge"], cwd=work).returncode == 0
    assert _run(stand_ins, ["module", "load", "awscli"], cwd=work).returncode == 0
    assert _run(stand_ins, ["sleep", "60"], cwd=work).returncode == 0
    scontrol = _run(stand_ins, ["scontrol", "show", "job", "123"], cwd=work)

    assert scontrol.returncode == 0
    assert "ArrayTaskId=" in scontrol.stdout.decode()
    assert [request.arguments for request in stand_ins.requests("module")] == [("purge",), ("load", "awscli")]
    assert stand_ins.requests("sleep")[0].arguments == ("60",)
    assert stand_ins.requests("scontrol")[0].arguments == ("show", "job", "123")


def test_aws_lists_and_syncs_the_in_memory_store(tmp_path):
    store = S3Store()
    stand_ins = StandIns(tmp_path / "stand_ins", s3=store)
    uri = "s3://noaa-nws-aorc-v1-1-1km/2024.zarr/"
    store.put(uri + ".zgroup", b"zgroup")
    store.put(uri + "time/.zarray", b"zarray-data")

    listed = _run(stand_ins, ["bash", "-c", f"aws s3 ls --no-sign-request {uri} --recursive"])
    assert listed.returncode == 0, listed.stderr.decode()
    lines = listed.stdout.decode().splitlines()
    assert len(lines) == 2
    assert sum(int(line.split()[2]) for line in lines) == len(b"zgroup") + len(b"zarray-data")

    work = tmp_path / "work"
    work.mkdir()
    synced = _run(
        stand_ins,
        ["bash", "-c", f"aws s3 sync --no-sign-request {uri} ./data/2024.zarr/ --quiet"],
        cwd=work,
    )
    assert synced.returncode == 0, synced.stderr.decode()
    assert (work / "data" / "2024.zarr" / ".zgroup").read_bytes() == b"zgroup"
    assert (work / "data" / "2024.zarr" / "time" / ".zarray").read_bytes() == b"zarray-data"
    assert stand_ins.addresses("aws") == [uri, uri]


def test_the_s3_store_serves_s3fs_and_xarray(tmp_path):
    store = S3Store()
    stand_ins = StandIns(tmp_path / "stand_ins", s3=store)
    module = stand_ins.stand_ins()["s3fs"]
    filesystem = module.S3FileSystem(anon=True)
    root = "s3://noaa-nws-aorc-v1-1-1km/2024.zarr"
    dataset = xr.Dataset({"APCP_surface": ("time", np.array([0.1, 0.2, 0.3]))})
    scratch: dict[str, bytes] = {}
    dataset.to_zarr(scratch, mode="w")
    for key, value in scratch.items():
        store.put(f"{root}/{key}", value)

    mapping = module.S3Map(root, s3=filesystem, check=False)

    assert mapping.fs is filesystem
    opened = xr.open_zarr(mapping)
    assert np.array_equal(opened["APCP_surface"].values, dataset["APCP_surface"].values)
    mapping["extra"] = b"value"
    assert store.get(f"{root}/extra") == b"value"


def test_the_tide_service_records_every_request_and_returns_small_frames(tmp_path):
    service = TideService()
    stand_ins = StandIns(tmp_path / "stand_ins", tide=service)
    module = stand_ins.stand_ins()["noaa_coops"]
    station = module.Station("8638610")

    assert station.lat_lon == (36.9464, -76.3303)
    assert {"name", "lat", "lng"} <= set(station.metadata)

    frame = station.get_data(
        begin_date="20240101",
        end_date="20241231",
        product="water_level",
        datum="NAVD",
        units="english",
        time_zone="lst",
    )
    assert list(frame.columns) == ["v"]
    assert len(frame) == 2
    assert frame.index[0].strftime("%Y%m%d") == "20240101"
    assert frame.v.notna().all()

    again = station.get_data(
        begin_date="20240101",
        end_date="20241231",
        product="water_level",
        datum="NAVD",
        units="english",
        time_zone="lst",
    )
    assert list(frame.v) == list(again.v)

    station.get_data(
        begin_date="20240101",
        end_date="20240102",
        product="predictions",
        datum="NAVD",
        units="english",
        time_zone="lst",
    )
    assert service.requests[0] == TideRequest(
        "8638610", "water_level", "20240101", "20241231", "NAVD", "english", "lst"
    )
    assert [request.product for request in service.requests] == ["water_level", "water_level", "predictions"]

    empty = station.get_data(
        begin_date="20240102",
        end_date="20240101",
        product="water_level",
        datum="NAVD",
        units="english",
        time_zone="lst",
    )
    assert len(empty) == 0


def test_the_clock_and_tide_service_stand_in_through_lift_runner(tmp_path):
    pytest.importorskip("noaa_coops")
    pytest.importorskip("s3fs")
    source = (
        "import noaa_coops as nc\n"
        "from datetime import date\n"
        'sta = nc.Station("8638610")\n'
        "data = sta.get_data(\n"
        '    begin_date="20240101", end_date="20240102", product="water_level",\n'
        '    datum="NAVD", units="english", time_zone="lst",\n'
        ")\n"
        "year = date.today().year\n"
        "total = float(data.v.sum())\n"
    )
    path = f"{LEGACY}/water.py"
    root = make_repo(tmp_path / "repo", {path: source})
    key = f"{path}:1-{len(source.splitlines())}"
    es.write(root, [key])
    stand_ins = StandIns(tmp_path / "stand_ins")

    @lr.lift(key)
    def prepare(loaded):
        return {}, stand_ins.stand_ins()

    def picker(namespace):
        return {"year": namespace["year"], "total": namespace["total"]}

    side = lr.run_lift(root, prepare, picker)

    assert side.outputs["year"] == DEFAULT_TODAY.year
    assert side.outputs["total"] > 0
    assert stand_ins.tide.requests[0].station == "8638610"
    assert stand_ins.tide.requests[0].product == "water_level"


def test_refuse_network_refuses_sockets_and_restores_them():
    original = (
        socket.socket.connect,
        socket.socket.connect_ex,
        socket.socket.sendto,
        socket.create_connection,
        socket.getaddrinfo,
    )
    with refuse_network():
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            with pytest.raises(NetworkRefusedError):
                sock.connect(("127.0.0.1", 9))
            with pytest.raises(NetworkRefusedError):
                sock.connect_ex(("127.0.0.1", 9))
            with pytest.raises(NetworkRefusedError):
                sock.sendto(b"x", ("127.0.0.1", 9))
        finally:
            sock.close()
        with pytest.raises(NetworkRefusedError):
            socket.create_connection(("127.0.0.1", 9), timeout=0.1)
        with pytest.raises(NetworkRefusedError):
            socket.getaddrinfo("example.com", 80)
        with pytest.raises(OSError):
            urllib.request.urlopen("http://127.0.0.1:9/", timeout=1)

    restored = (
        socket.socket.connect,
        socket.socket.connect_ex,
        socket.socket.sendto,
        socket.create_connection,
        socket.getaddrinfo,
    )
    assert restored == original


def test_the_imported_fixture_refuses_network_connections():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock, pytest.raises(NetworkRefusedError):
        sock.connect(("127.0.0.1", 9))
