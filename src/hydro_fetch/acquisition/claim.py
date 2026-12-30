"""Which run may write to a raw store: numbered claims that only one start can create.

A claim is a numbered file in ``claims/``. The next number is tried with ``os.link`` from a
temporary file that was already written and flushed, so a start either gets the number whole or
finds it taken; the loser reads the claim that is there and is refused with the holder's run,
host and time. Claims are never deleted. A claim is open until its end file exists: written when
the run gives the claim back, or when a person states that the run of a killed claim has ended.

Standard library only, because a claim runs on a cluster without the science packages.
"""

from __future__ import annotations

import errno
import json
import os
import re
import secrets
import socket
from collections.abc import Generator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

__all__ = [
    "Claim",
    "ClaimEndedError",
    "ClaimError",
    "ClaimFileError",
    "InvalidNameError",
    "NoHardLinksError",
    "StoreClaimed",
    "check_name",
    "claim_store",
    "claimed",
    "give_back",
    "join_claim",
    "require",
    "state_ended",
    "write_new",
]

_NAME = re.compile(r"[A-Za-z0-9._-]+")
_RESERVED_NAMES = frozenset({".", ".."})
_NUMBERED = re.compile(r"([1-9][0-9]*)\.json")
_CLAIM_KEYS = frozenset({"schema", "number", "run", "start", "host", "process", "time"})
_NO_HARD_LINK_ERRNOS = frozenset({errno.EPERM, errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EXDEV})


class ClaimError(Exception):
    """A claim operation could not be completed."""


class InvalidNameError(ValueError):
    """A name that becomes a file name is not made of letters, digits, dot, hyphen and underscore."""


class ClaimFileError(ClaimError, ValueError):
    """A claim file does not have the form the store writes."""


class NoHardLinksError(ClaimError):
    """The file system does not support hard links, so a claim cannot be created atomically."""


class ClaimEndedError(ClaimError):
    """The claim has an end file and is no longer open."""


class StoreClaimed(ClaimError):  # noqa: N818
    """An open claim holds the store, and it belongs to another start or another run.

    ``holder`` is the claim that is open. ``run``, ``host`` and ``time`` name its holder.
    ``lost_creation`` is true when this start lost the race for the claim's number at ``os.link``
    itself, and false when it read an already open claim before trying a number.
    """

    def __init__(self, holder: Claim, *, lost_creation: bool = False) -> None:
        self.holder = holder
        self.run = holder.run
        self.host = holder.host
        self.time = holder.time
        self.lost_creation = lost_creation
        super().__init__(f"the raw store is claimed by run {holder.run!r} on host {holder.host!r} since {holder.time}")


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _stamp() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _dump(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def check_name(value: str, kind: str) -> str:
    """Return ``value`` when it is a short name made of letters, digits, dot, hyphen and underscore."""
    if not isinstance(value, str) or not _NAME.fullmatch(value) or value in _RESERVED_NAMES:
        raise InvalidNameError(f"{kind} {value!r} must be a short name of letters, digits, dot, hyphen and underscore")
    return value


def write_new(path: str | Path, data: bytes) -> None:
    """Write ``data`` to ``path`` only if ``path`` does not exist yet.

    The bytes go to a temporary file in the same folder, are flushed to disk, and the temporary
    name is linked to ``path`` with ``os.link``, so ``path`` is never seen half written and only
    one writer can create it. Raises ``FileExistsError`` when ``path`` already exists and
    ``NoHardLinksError`` when the file system has no hard links. The temporary name is removed either
    way.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not hasattr(os, "link"):
        raise NoHardLinksError("a raw store needs hard links and this Python has no os.link")
    temp = target.parent / f".{target.name}.{os.getpid()}.{secrets.token_hex(8)}.tmp"
    try:
        with open(temp, "xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temp, target)
        except FileNotFoundError:
            raise
        except OSError as exc:
            if exc.errno in _NO_HARD_LINK_ERRNOS:
                raise NoHardLinksError(
                    f"the file system of {target.parent} does not support hard links: {exc}"
                ) from exc
            raise
    finally:
        temp.unlink(missing_ok=True)


@dataclass(frozen=True)
class Claim:
    """One start's right to write to a raw store, as recorded in ``claims/{number}.json``."""

    root: Path
    number: int
    run: str
    start: str
    host: str
    process: int
    time: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "root", Path(self.root))
        if not _is_int(self.number) or self.number < 1:
            raise ClaimFileError(f"claim number must be a positive integer, not {self.number!r}")
        check_name(self.run, "run")
        for field, value in (("start", self.start), ("host", self.host), ("time", self.time)):
            if not isinstance(value, str) or not value:
                raise ClaimFileError(f"claim {field} must be a non-empty text")
        if not _is_int(self.process):
            raise ClaimFileError("claim process must be an integer")


def _claim_to_json(claim: Claim) -> dict[str, Any]:
    return {
        "schema": 1,
        "number": claim.number,
        "run": claim.run,
        "start": claim.start,
        "host": claim.host,
        "process": claim.process,
        "time": claim.time,
    }


def _read_claim_file(path: Path) -> Claim:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ClaimFileError(f"claim file {path} cannot be read: {exc}") from exc
    if not isinstance(data, dict):
        raise ClaimFileError(f"claim file {path} is not an object")
    keys = set(data)
    if keys != _CLAIM_KEYS:
        raise ClaimFileError(
            f"claim file {path} has missing fields {sorted(_CLAIM_KEYS - keys)} "
            f"and unknown fields {sorted(keys - _CLAIM_KEYS)}"
        )
    if not _is_int(data["schema"]) or data["schema"] != 1:
        raise ClaimFileError(f"claim file {path} has schema {data['schema']!r}, not 1")
    if path.name != f"{data['number']}.json":
        raise ClaimFileError(f"claim file {path} does not hold claim number {data['number']!r}")
    return Claim(
        root=path.parent.parent,
        number=data["number"],
        run=data["run"],
        start=data["start"],
        host=data["host"],
        process=data["process"],
        time=data["time"],
    )


def _highest_number(claims: Path) -> int | None:
    try:
        entries = list(claims.iterdir())
    except FileNotFoundError:
        return None
    numbers = []
    for entry in entries:
        match = _NUMBERED.fullmatch(entry.name)
        if match and entry.is_file():
            numbers.append(int(match.group(1)))
    return max(numbers) if numbers else None


def _end_file(claims: Path, number: int) -> Path:
    return claims / f"{number}.end.json"


def _write_end(claims: Path, number: int, stated_by: str | None) -> None:
    data = _dump({"schema": 1, "number": number, "stated_by": stated_by, "at": _stamp()})
    with suppress(FileExistsError):
        write_new(_end_file(claims, number), data)


def claim_store(root: str | Path, run: str) -> Claim:
    """Claim the raw store at ``root`` for ``run`` and return the new :class:`Claim`.

    The highest claim number in ``claims/`` decides the next number. When that claim has no end
    file the store is held and :class:`StoreClaimed` names the holder. The new claim is written
    under a temporary name and given its number with ``os.link``; a start that loses the number
    at the link reads the new claim and is refused in the same way.
    """
    base = Path(root)
    check_name(run, "run")
    claims = base / "claims"
    claims.mkdir(parents=True, exist_ok=True)
    while True:
        highest = _highest_number(claims)
        if highest is not None:
            holder = _read_claim_file(claims / f"{highest}.json")
            if not _end_file(claims, highest).exists():
                raise StoreClaimed(holder)
        number = 1 if highest is None else highest + 1
        claim = Claim(
            root=base,
            number=number,
            run=run,
            start=secrets.token_hex(16),
            host=socket.gethostname(),
            process=os.getpid(),
            time=_stamp(),
        )
        try:
            write_new(claims / f"{number}.json", _dump(_claim_to_json(claim)))
        except FileExistsError:
            holder = _read_claim_file(claims / f"{number}.json")
            if not _end_file(claims, number).exists():
                raise StoreClaimed(holder, lost_creation=True) from None
            continue
        return claim


def give_back(claim: Claim) -> None:
    """Write the end file of ``claim`` as given back. Does nothing when it already has an end."""
    if not isinstance(claim, Claim):
        raise TypeError(f"not a claim: {type(claim).__name__}")
    _write_end(claim.root / "claims", claim.number, None)


def state_ended(root: str | Path, number: int, stated_by: str) -> None:
    """State that the run of claim ``number`` has ended, ending exactly that claim.

    The end file is keyed by the claim number, so a late or repeated call can never end a newer
    claim, and an end file that is already there is left as it was.
    """
    base = Path(root)
    if not _is_int(number) or number < 1:
        raise ValueError(f"claim number must be a positive integer, not {number!r}")
    if not isinstance(stated_by, str) or not stated_by.strip():
        raise ValueError("stated_by must name the person who states the claim has ended")
    claims = base / "claims"
    if not (claims / f"{number}.json").is_file():
        raise ClaimError(f"there is no claim number {number} in {claims}")
    _write_end(claims, number, stated_by)


def require(claim: Claim) -> None:
    """Check that ``claim`` is still open, raising :class:`ClaimEndedError` when it has ended."""
    if not isinstance(claim, Claim):
        raise TypeError(f"not a claim: {type(claim).__name__}")
    if _end_file(claim.root / "claims", claim.number).exists():
        raise ClaimEndedError(f"claim {claim.number} of run {claim.run!r} has ended")


def join_claim(root: str | Path, run: str) -> Claim | None:
    """Return the open claim of ``run``, or None when there is none or another run holds it."""
    base = Path(root)
    check_name(run, "run")
    claims = base / "claims"
    highest = _highest_number(claims)
    if highest is None or _end_file(claims, highest).exists():
        return None
    holder = _read_claim_file(claims / f"{highest}.json")
    return holder if holder.run == run else None


@contextmanager
def claimed(root: str | Path, run: str) -> Generator[Claim, None, None]:
    """Claim the raw store for the block and give the claim back when the block ends or raises."""
    claim = claim_store(root, run)
    try:
        yield claim
    finally:
        give_back(claim)
