"""Stand-ins for the outside world: shell programs, a tide-station service, an S3 store and a clock.

``StandIns(folder)`` makes ``folder`` a small Path of executable stand-in programs (``wget``,
``aws``, ``tar``, ``gunzip``, ``module``, ``sleep``, ``date`` and ``scontrol``) that log their
arguments and hand back small files, together with a ``.basic`` folder linking only the fixed
list of basic tools in :data:`BASIC_TOOLS`. ``StandIns.path`` is those two folders and nothing
else, so an unlisted program is not found.

The same object holds a :class:`TideService` (an in-memory stand-in for ``noaa_coops``), an
in-memory :class:`S3Store` (mirrored for the ``aws`` program and served to ``s3fs``) and a
:class:`Clock` that stands in wherever a script reads today's date. ``StandIns.stand_ins()``
names those for a ``lift_runner`` declaration.

``refuse_network()`` refuses every Python network connection. A corpus test module that imports
``network_refused`` from this module gets that refusal as an autouse fixture.

The tests here show what the scripts ask for, not whether a real server still answers that way.
"""

from __future__ import annotations

import contextlib
import datetime
import fnmatch
import importlib
import io
import json
import os
import shutil
import socket
import sys
import types
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "BASIC_TOOLS",
    "DEFAULT_TODAY",
    "PROGRAMS",
    "Clock",
    "NetworkRefusedError",
    "Request",
    "S3Store",
    "StandInError",
    "StandIns",
    "TideRequest",
    "TideService",
    "network_refused",
    "refuse_network",
]

#: The fixed basic tools a stand-in path links besides the stand-in folder itself.
BASIC_TOOLS = (
    "awk",
    "basename",
    "bash",
    "cat",
    "cp",
    "cut",
    "dirname",
    "du",
    "echo",
    "find",
    "grep",
    "head",
    "ls",
    "mkdir",
    "mv",
    "numfmt",
    "pwd",
    "rm",
    "sed",
    "seq",
    "sh",
    "sort",
    "stat",
    "tail",
    "touch",
    "tr",
    "true",
    "uniq",
    "wc",
    "xargs",
)

#: The stand-in programs written into the folder.
PROGRAMS = ("aws", "date", "gunzip", "module", "scontrol", "sleep", "tar", "wget")

#: The day every stand-in clock returns until a caller chooses another.
DEFAULT_TODAY = datetime.date(2025, 1, 2)

LOG_NAME = "requests.jsonl"
DISPATCHER = "_stand_in.py"

_HOST_TOOLS: dict[str, str] | None = None


def _host_tools() -> dict[str, str]:
    """The resolved absolute path of each fixed basic tool, found once on the caller's PATH."""
    global _HOST_TOOLS
    if _HOST_TOOLS is None:
        found: dict[str, str] = {}
        for tool in BASIC_TOOLS:
            path = shutil.which(tool) or shutil.which(tool, path=os.defpath)
            if path is None:
                raise StandInError(f"basic tool {tool!r} is not installed")
            found[tool] = path
        _HOST_TOOLS = found
    return _HOST_TOOLS


class StandInError(RuntimeError):
    """A stand-in could not be made or does not hold the fact a caller needs."""


@dataclass(frozen=True)
class Request:
    """One logged call to a stand-in program."""

    program: str
    arguments: tuple[str, ...]
    cwd: str
    address: str | None = None


@dataclass(frozen=True)
class TideRequest:
    """One logged call to the tide-station service."""

    station: str
    product: str
    begin_date: str | None
    end_date: str | None
    datum: str | None
    units: str | None
    time_zone: str | None


class Clock:
    """A fixed clock for the ``datetime`` stand-ins and the generated shell ``date`` program."""

    def __init__(self, day: datetime.date | None = None) -> None:
        chosen = DEFAULT_TODAY if day is None else day
        if isinstance(chosen, datetime.datetime):
            chosen = chosen.date()
        if not isinstance(chosen, datetime.date):
            raise StandInError(f"a clock day must be a datetime.date, not {type(chosen).__name__}")
        self.day = chosen
        self.requests: list[str] = []
        clock = self

        class StandInDate(datetime.date):
            @classmethod
            def today(cls) -> datetime.date:
                return clock.today()

        class StandInDateTime(datetime.datetime):
            @classmethod
            def today(cls) -> datetime.datetime:
                return clock.now()

            @classmethod
            def now(cls, tz: datetime.tzinfo | None = None) -> datetime.datetime:
                moment = clock.now()
                return moment if tz is None else moment.replace(tzinfo=tz)

        self.date_type = StandInDate
        self.datetime_type = StandInDateTime

    def today(self) -> datetime.date:
        """Today's date, fixed."""
        self.requests.append("today")
        return self.day

    def now(self) -> datetime.datetime:
        """Midnight at the start of today's date, fixed."""
        self.requests.append("now")
        return datetime.datetime(self.day.year, self.day.month, self.day.day)

    def stand_ins(self) -> dict[str, Any]:
        """The dotted names a ``lift_runner`` declaration supplies for ``datetime``."""
        return {"datetime.date": self.date_type, "datetime.datetime": self.datetime_type}


def _normalise_key(key: str) -> str:
    text = str(key)
    if text.startswith("s3://"):
        text = text[5:]
    return text.strip("/")


def _as_bytes(data: Any) -> bytes:
    """Bytes from text, bytes-like data or a zarr buffer (which has ``to_bytes``, not a fast buffer)."""
    if isinstance(data, str):
        return data.encode("utf-8")
    if isinstance(data, bytes | bytearray | memoryview):
        return bytes(data)
    to_bytes = getattr(data, "to_bytes", None)
    if callable(to_bytes):
        payload = to_bytes()
        if isinstance(payload, bytes | bytearray | memoryview):
            return bytes(payload)
    return bytes(data)


def _store_value(payload: bytes) -> Any:
    """A value a plain ``dict`` zarr store holds: a zarr 3 Buffer, or bytes under zarr 2."""
    try:
        from zarr.core.buffer import default_buffer_prototype
    except ImportError:
        return payload
    return default_buffer_prototype().buffer.from_bytes(payload)


class S3Store:
    """An S3 bucket set held in memory, mirrored as files for the ``aws`` stand-in program."""

    def __init__(self, objects: Mapping[str, Any] | None = None) -> None:
        self.objects: dict[str, bytes] = {}
        self.requests: list[tuple[str, str]] = []
        self._mirror: Path | None = None
        for key, value in (objects or {}).items():
            self.put(key, value)

    @staticmethod
    def uri(key: str) -> str:
        """The ``s3://`` address of a stored key."""
        return "s3://" + _normalise_key(key)

    def put(self, key: str, data: Any) -> None:
        """Store bytes at a key and mirror them for the ``aws`` program."""
        normal = _normalise_key(key)
        if not normal:
            raise StandInError("an S3 object needs a bucket and key")
        payload = _as_bytes(data)
        self.objects[normal] = payload
        self.requests.append(("put", self.uri(normal)))
        if self._mirror is not None:
            target = self._mirror.joinpath(*normal.split("/"))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(payload)

    def get(self, key: str) -> bytes:
        """The bytes stored at a key."""
        normal = _normalise_key(key)
        self.requests.append(("get", self.uri(normal)))
        return self.objects[normal]

    def delete(self, key: str) -> None:
        """Remove a stored object and its mirror file."""
        normal = _normalise_key(key)
        del self.objects[normal]
        self.requests.append(("delete", self.uri(normal)))
        if self._mirror is not None:
            target = self._mirror.joinpath(*normal.split("/"))
            target.unlink(missing_ok=True)

    def keys(self, prefix: str = "") -> list[str]:
        """The ``s3://`` addresses under a prefix, sorted."""
        wanted = _normalise_key(prefix)
        found = [key for key in self.objects if not wanted or key == wanted or key.startswith(wanted + "/")]
        return [self.uri(key) for key in sorted(found)]

    def attach(self, folder: str | Path) -> None:
        """Mirror every stored object under a folder for the ``aws`` program and later objects."""
        self._mirror = Path(folder)
        self._mirror.mkdir(parents=True, exist_ok=True)
        for key, payload in self.objects.items():
            target = self._mirror.joinpath(*key.split("/"))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(payload)

    def _mapping(self, root: str) -> dict[str, bytes]:
        prefix = _normalise_key(root)
        if not prefix:
            return dict(self.objects)
        marker = prefix + "/"
        return {key[len(marker) :]: payload for key, payload in sorted(self.objects.items()) if key.startswith(marker)}

    def s3fs_module(self) -> types.ModuleType:
        """A stand-in ``s3fs`` module whose filesystem and map read and write this store."""
        store = self
        module = types.ModuleType("s3fs")

        class S3FileSystem:
            protocol = "s3"

            def __init__(self, anon: bool = False, **options: Any) -> None:
                self.anon = anon
                self.options = dict(options)

            def exists(self, path: str) -> bool:
                return _normalise_key(path) in store.objects

            def ls(self, path: str, detail: bool = False) -> list[Any]:
                keys = store.keys(path)
                if not detail:
                    return keys
                return [{"name": key, "size": len(store.objects[_normalise_key(key)]), "type": "file"} for key in keys]

            def cat(self, path: str) -> bytes:
                return store.get(path)

            def open(self, path: str, mode: str = "rb", **kwargs: Any) -> io.BytesIO:
                if "r" in mode:
                    return io.BytesIO(store.get(path))
                buffer = io.BytesIO()
                buffer.name = path
                return buffer

            def get_mapper(self, root: str = "", check: bool = False, **kwargs: Any) -> S3Map:
                return S3Map(root, self, check=check)

            def glob(self, pattern: str) -> list[str]:
                head = pattern.split("*", 1)[0]
                return [key for key in store.keys(head) if fnmatch.fnmatch(key, pattern)]

        class S3Map(dict):
            def __init__(self, root: str, s3: S3FileSystem | None = None, check: bool = False, **kwargs: Any) -> None:
                self.root = root
                self.s3 = s3
                self.fs = s3
                self._prefix = _normalise_key(root)
                super().__init__({key: _store_value(payload) for key, payload in store._mapping(self._prefix).items()})

            def _full(self, key: str) -> str:
                return f"{self._prefix}/{key}" if self._prefix else str(key)

            def __setitem__(self, key: str, value: Any) -> None:
                payload = _as_bytes(value)
                store.put(self._full(key), payload)
                super().__setitem__(key, _store_value(payload))

            def __delitem__(self, key: str) -> None:
                store.delete(self._full(key))
                super().__delitem__(key)

        module.__dict__.update({"S3FileSystem": S3FileSystem, "S3Map": S3Map, "__all__": ["S3FileSystem", "S3Map"]})
        return module


DEFAULT_STATION = {
    "id": "8638610",
    "name": "Sewells Point",
    "lat": 36.9464,
    "lng": -76.3303,
    "state": "VA",
}

_PRODUCT_BASE = {
    "water_level": 1.0,
    "predictions": 0.5,
    "hourly_height": 2.0,
    "high_low": 3.0,
}
_PRODUCT_SHIFT = {
    "water_level": 0.07,
    "predictions": 0.03,
    "hourly_height": 0.11,
    "high_low": 0.05,
}


def _parse_day(value: str | datetime.date | None) -> datetime.date:
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    text = str(value)
    for pattern in ("%Y%m%d", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(text, pattern).date()
        except ValueError:
            continue
    raise ValueError(f"not a date: {value!r}")


class TideService:
    """An in-memory CO-OPS tide-station service that records every request."""

    def __init__(self, stations: Mapping[str, Mapping[str, Any]] | None = None) -> None:
        self.stations: dict[str, dict[str, Any]] = {DEFAULT_STATION["id"]: dict(DEFAULT_STATION)}
        for station_id, metadata in (stations or {}).items():
            self.stations[str(station_id)] = dict(metadata)
        self.requests: list[TideRequest] = []

    def metadata(self, station_id: str) -> dict[str, Any]:
        """The station's metadata, with the keys ``name``, ``lat`` and ``lng``."""
        if station_id not in self.stations:
            return {"id": station_id, "name": f"Station {station_id}", "lat": 0.0, "lng": 0.0}
        return dict(self.stations[station_id])

    def get_data(
        self,
        station_id: str,
        product: str,
        begin_date: str | datetime.date | None,
        end_date: str | datetime.date | None,
        datum: str | None = None,
        units: str | None = None,
        time_zone: str | None = None,
    ) -> Any:
        """Record a product request and return a small deterministic frame with a ``v`` column."""
        pd = importlib.import_module("pandas")

        self.requests.append(
            TideRequest(
                station=str(station_id),
                product=str(product),
                begin_date=None if begin_date is None else str(begin_date),
                end_date=None if end_date is None else str(end_date),
                datum=datum,
                units=units,
                time_zone=time_zone,
            )
        )
        begin = _parse_day(begin_date)
        end = None if end_date is None else _parse_day(end_date)
        if end is not None and end < begin:
            return pd.DataFrame({"v": pd.Series(dtype="float64")}, index=pd.DatetimeIndex([]))
        base = _PRODUCT_BASE.get(product, 0.0)
        shift = _PRODUCT_SHIFT.get(product, 0.01)
        offset = begin.toordinal() % 13
        stamps = pd.DatetimeIndex([pd.Timestamp(begin), pd.Timestamp(begin) + pd.Timedelta(hours=12)])
        values = [round(base + shift * ((offset + step) % 11), 4) for step in range(2)]
        return pd.DataFrame({"v": values}, index=stamps)

    def module(self) -> types.ModuleType:
        """A stand-in ``noaa_coops`` module whose ``Station`` reads from and records in this service."""
        service = self

        class Station:
            def __init__(self, station_id: str, **kwargs: Any) -> None:
                self.id = str(station_id)
                self._metadata = service.metadata(self.id)

            @property
            def lat_lon(self) -> tuple[float, float]:
                return (self._metadata["lat"], self._metadata["lng"])

            @property
            def metadata(self) -> dict[str, Any]:
                return dict(self._metadata)

            def get_data(self, **kwargs: Any) -> Any:
                return service.get_data(self.id, **kwargs)

        module = types.ModuleType("noaa_coops")
        module.__dict__.update({"Station": Station, "__all__": ["Station"]})
        return module


class NetworkRefusedError(OSError):
    """A Python network connection that the stand-ins refuse."""


@contextlib.contextmanager
def refuse_network() -> Iterator[None]:
    """Refuse every Python socket connection, name lookup and datagram send until the block exits."""
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex
    original_sendto = socket.socket.sendto
    original_create_connection = socket.create_connection
    original_getaddrinfo = socket.getaddrinfo

    def refuse_connect(self: socket.socket, address: Any) -> Any:
        raise NetworkRefusedError(f"network connection refused: {address!r}")

    def refuse_sendto(self: socket.socket, data: bytes, *args: Any, **kwargs: Any) -> Any:
        raise NetworkRefusedError("network connection refused: a datagram send was attempted")

    def refuse_create_connection(address: Any, *args: Any, **kwargs: Any) -> Any:
        raise NetworkRefusedError(f"network connection refused: {address!r}")

    def refuse_getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        raise NetworkRefusedError(f"network connection refused: name lookup of {host!r}")

    socket.socket.connect = refuse_connect  # type: ignore[method-assign]
    socket.socket.connect_ex = refuse_connect  # type: ignore[method-assign]
    socket.socket.sendto = refuse_sendto  # type: ignore[method-assign]
    socket.create_connection = refuse_create_connection  # type: ignore[assignment]
    socket.getaddrinfo = refuse_getaddrinfo  # type: ignore[assignment]
    try:
        yield
    finally:
        socket.socket.connect = original_connect  # type: ignore[method-assign]
        socket.socket.connect_ex = original_connect_ex  # type: ignore[method-assign]
        socket.socket.sendto = original_sendto  # type: ignore[method-assign]
        socket.create_connection = original_create_connection
        socket.getaddrinfo = original_getaddrinfo


try:
    import pytest
except ImportError:  # pragma: no cover - pytest is present in the test environment
    pass
else:

    @pytest.fixture(autouse=True)
    def network_refused() -> Iterator[None]:
        """Refuse every Python network connection for each test in a module that imports this name."""
        with refuse_network():
            yield


_PROGRAM_BODY = r"""
import datetime
import gzip
import importlib
import io
import json
import os
import re
import sys
import tarfile
import time
import urllib.parse
from pathlib import Path

LOG = Path(FOLDER) / "requests.jsonl"
S3_ROOT = Path(FOLDER) / "s3"
DAY = datetime.date.fromisoformat(CLOCK)

PROGRAM = sys.argv[1] if len(sys.argv) > 1 else Path(sys.argv[0]).name
ARGUMENTS = sys.argv[2:]


def _log(address=None):
    entry = {"program": PROGRAM, "arguments": ARGUMENTS, "cwd": os.getcwd(), "address": address}
    line = (json.dumps(entry, sort_keys=True) + "\n").encode("utf-8")
    fd = os.open(LOG, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        os.write(fd, line)
    finally:
        os.close(fd)


def _fail(message):
    sys.stderr.write(PROGRAM + ": " + message + "\n")
    return 1


def _small(name):
    return ("stand-in " + name + "\n").encode("utf-8")


def _listing_names(url):
    if LISTING is not None:
        return list(LISTING)
    match = re.search(r"/(\d{4})/(\d{2})/(\d{2})/", url)
    stamp = "".join(match.groups()) if match else "00000000"
    return ["MRMS_PrecipRate_" + stamp + "-000000.grib2.gz", "MRMS_PrecipRate_" + stamp + "-010000.grib2.gz"]


def _listing_page(url):
    rows = "".join('<a href="' + name + '">' + name + "</a><br>\n" for name in _listing_names(url))
    return "<html><body>\n" + rows + "</body></html>\n"


def _tar_bytes(name):
    payload = _small(name)
    buffer = io.BytesIO()
    stem = name[:-4] if name.endswith(".tar") else name
    moment = datetime.datetime(DAY.year, DAY.month, DAY.day, tzinfo=datetime.UTC)
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        info = tarfile.TarInfo(stem + "/" + stem + ".txt")
        info.size = len(payload)
        info.mtime = int(moment.timestamp())
        archive.addfile(info, io.BytesIO(payload))
    return buffer.getvalue()


def _wget(argv):
    url = next((arg for arg in argv if arg.startswith("http://") or arg.startswith("https://")), None)
    _log(url)
    if url is None:
        return _fail("missing URL")
    output = None
    prefix = None
    recursive = False
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg in ("-O", "--output-document") and index + 1 < len(argv):
            output = argv[index + 1]
            index += 2
            continue
        if arg.startswith("--output-document="):
            output = arg.split("=", 1)[1]
        elif arg in ("-P", "--directory-prefix") and index + 1 < len(argv):
            prefix = argv[index + 1]
            index += 2
            continue
        elif arg.startswith("--directory-prefix="):
            prefix = arg.split("=", 1)[1]
        elif arg in ("-r", "--recursive"):
            recursive = True
        index += 1
    path = urllib.parse.urlparse(url).path
    name = path.rstrip("/").rsplit("/", 1)[-1]
    directory = not name or path.endswith("/")
    if directory or recursive:
        data = _listing_page(url).encode("utf-8")
    elif name.endswith(".tar"):
        data = _tar_bytes(name)
    elif name.endswith(".gz"):
        data = gzip.compress(_small(name))
    else:
        data = _small(name)
    if output == "-":
        sys.stdout.buffer.write(data)
        return 0
    if output is not None:
        target = Path(output)
    else:
        target = Path(prefix or ".") / (name or "index.html")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return 0


def _tar(argv):
    _log()
    archive_path = None
    directory = None
    extract = False
    listing = False
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg in ("-C", "--directory") and index + 1 < len(argv):
            directory = argv[index + 1]
            index += 2
            continue
        if arg.startswith("--file="):
            archive_path = arg.split("=", 1)[1]
        elif arg in ("-f", "--file") and index + 1 < len(argv):
            archive_path = argv[index + 1]
            index += 2
            continue
        elif arg == "--extract":
            extract = True
        elif arg.startswith("-") and not arg.startswith("--"):
            letters = arg[1:]
            if "x" in letters:
                extract = True
            if "t" in letters:
                listing = True
            if "f" in letters and index + 1 < len(argv):
                archive_path = argv[index + 1]
                index += 2
                continue
        index += 1
    if archive_path is None:
        return _fail("no archive given")
    try:
        with tarfile.open(archive_path, "r:*") as archive:
            if listing and not extract:
                for member in archive.getmembers():
                    print(member.name)
                return 0
            archive.extractall(path=directory or ".", filter="data")
    except (OSError, tarfile.TarError) as error:
        return _fail(str(error))
    return 0


def _unpack(data):
    try:
        return gzip.decompress(data)
    except (OSError, EOFError):
        return data


def _gunzip(argv):
    _log()
    to_stdout = any(arg in ("-c", "--stdout", "--to-stdout") for arg in argv)
    keep = any(arg in ("-k", "--keep") for arg in argv)
    files = [arg for arg in argv if not arg.startswith("-")]
    if to_stdout:
        if files:
            for name in files:
                sys.stdout.buffer.write(_unpack(Path(name).read_bytes()))
        else:
            sys.stdout.buffer.write(_unpack(sys.stdin.buffer.read()))
        return 0
    if not files:
        sys.stdout.buffer.write(_unpack(sys.stdin.buffer.read()))
        return 0
    for name in files:
        path = Path(name)
        try:
            data = path.read_bytes()
        except OSError as error:
            return _fail(str(error))
        target = path.with_suffix("") if path.suffix == ".gz" else path
        target.write_bytes(_unpack(data))
        if not keep and target != path:
            path.unlink()
    return 0


def _module(argv):
    _log()
    return 0


def _sleep(argv):
    _log()
    seconds = 0.0
    if argv:
        try:
            seconds = float(argv[-1].rstrip("s"))
        except ValueError:
            seconds = 0.0
    if seconds > 0:
        time.sleep(min(seconds, 0.02))
    return 0


def _date(argv):
    _log()
    moment = datetime.datetime(DAY.year, DAY.month, DAY.day, tzinfo=datetime.UTC)
    fmt = next((arg[1:] for arg in argv if arg.startswith("+")), None)
    if fmt is None:
        fmt = "%a %b %d %H:%M:%S UTC %Y"
    if "%s" in fmt:
        fmt = fmt.replace("%s", str(int(moment.timestamp())))
    sys.stdout.write(moment.strftime(fmt) + "\n")
    return 0


def _scontrol(argv):
    _log()
    if "show" in argv and "job" in argv:
        print("JobId=1")
        print("ArrayTaskId=1-2")
    return 0


def _s3_keys():
    root = Path(S3_ROOT)
    found = []
    if root.is_dir():
        for path in root.rglob("*"):
            if path.is_file():
                found.append((path.relative_to(root).as_posix(), path))
    return sorted(found)


def _aws(argv):
    uri = next((arg for arg in argv if arg.startswith("s3://")), None)
    _log(uri)
    if len(argv) < 2 or argv[0] != "s3":
        return _fail("only s3 commands are supported")
    command = argv[1]
    if uri is None:
        return _fail("no s3:// address given")
    prefix = uri[5:].strip("/")
    entries = _s3_keys()
    if command == "ls":
        for found, path in entries:
            if found == prefix or found.startswith(prefix + "/"):
                print("2024-01-01 00:00:00 " + str(path.stat().st_size).rjust(10) + " " + found)
        return 0
    if command == "sync":
        destination = None
        for arg in argv[2:]:
            if not arg.startswith("-") and not arg.startswith("s3://"):
                destination = arg
                break
        if destination is None:
            return _fail("no destination given")
        quiet = any(arg in ("--quiet", "-q") for arg in argv)
        base = Path(destination)
        for found, path in entries:
            if found == prefix or found.startswith(prefix + "/"):
                relative = found[len(prefix):].lstrip("/") or found.rsplit("/", 1)[-1]
                target = base / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(path.read_bytes())
                if not quiet:
                    print("copy: s3://" + found + " to " + str(target))
        return 0
    return _fail("unsupported s3 command " + command)


HANDLERS = {
    "aws": _aws,
    "date": _date,
    "gunzip": _gunzip,
    "module": _module,
    "scontrol": _scontrol,
    "sleep": _sleep,
    "tar": _tar,
    "wget": _wget,
}


def main():
    handler = HANDLERS.get(PROGRAM)
    if handler is None:
        return _fail("unknown stand-in program")
    return handler(ARGUMENTS)


if __name__ == "__main__":
    sys.exit(main())
"""


class StandIns:
    """One case's stand-ins: a folder of programs, its basic tools, the log, the services and the clock."""

    def __init__(
        self,
        folder: str | Path,
        *,
        clock: Clock | None = None,
        s3: S3Store | None = None,
        tide: TideService | None = None,
        listing: Sequence[str] | None = None,
    ) -> None:
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.basic_folder = self.folder / ".basic"
        self.basic_folder.mkdir(exist_ok=True)
        self.log_path = self.folder / LOG_NAME
        self.clock = Clock() if clock is None else clock
        self.s3 = S3Store() if s3 is None else s3
        self.s3.attach(self.folder / "s3")
        self.tide = TideService() if tide is None else tide
        self.listing = None if listing is None else tuple(str(name) for name in listing)
        self._link_basic_tools()
        self._write_programs()
        self.path = os.pathsep.join((str(self.folder), str(self.basic_folder)))

    def _link_basic_tools(self) -> None:
        for tool, found in _host_tools().items():
            link = self.basic_folder / tool
            if link.is_symlink() or link.exists():
                link.unlink()
            link.symlink_to(Path(found))

    def _write_programs(self) -> None:
        preamble = (
            "from __future__ import annotations\n"
            f"FOLDER = {str(self.folder)!r}\n"
            f"CLOCK = {self.clock.day.isoformat()!r}\n"
            f"LISTING = {self.listing!r}\n"
        )
        dispatcher = self.folder / DISPATCHER
        dispatcher.write_text(preamble + _PROGRAM_BODY, encoding="utf-8")
        for program in PROGRAMS:
            wrapper = f'#!/bin/sh\nexec {str(sys.executable)!r} {str(dispatcher)!r} {program!r} "$@"\n'
            target = self.folder / program
            target.write_text(wrapper, encoding="utf-8")
            target.chmod(0o755)

    def environment(self, extra: Mapping[str, str] | None = None) -> dict[str, str]:
        """The environment variables a script needs: the stand-in path and any case variables."""
        return {"PATH": self.path, **dict(extra or {})}

    def stand_ins(self) -> dict[str, Any]:
        """The dotted names a ``lift_runner`` declaration supplies for the services and the clock."""
        return {"noaa_coops": self.tide.module(), "s3fs": self.s3.s3fs_module(), **self.clock.stand_ins()}

    def requests(self, program: str | None = None) -> list[Request]:
        """Every logged request, or only one program's, in the order they ran."""
        if not self.log_path.is_file():
            return []
        found: list[Request] = []
        for line in self.log_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            entry = json.loads(line)
            if program is not None and entry["program"] != program:
                continue
            found.append(
                Request(
                    program=entry["program"],
                    arguments=tuple(entry["arguments"]),
                    cwd=entry["cwd"],
                    address=entry.get("address"),
                )
            )
        return found

    def addresses(self, program: str | None = None) -> list[str]:
        """The requested addresses logged by the programs, in order."""
        return [request.address for request in self.requests(program) if request.address is not None]

    def clear_requests(self) -> None:
        """Forget every request logged so far."""
        self.log_path.unlink(missing_ok=True)
