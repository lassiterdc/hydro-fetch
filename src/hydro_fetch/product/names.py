"""Holding the name of a product: one run at a time owns the name.

Everything about one name lies in the hidden folder ``.hydro-fetch/{name}/`` beside the
artifact: ``lock`` (never deleted, held with ``flock`` while a run owns the name), ``new/``
for the pair being written, ``replacing/`` for the pair being moved out, and
``aside/{number}/`` for the products kept aside. Files keep their own names inside, so a pair
kept aside opens like any other.

The lock is ``flock`` on the ``lock`` file. The system frees it when the process ends,
however it ends. The holder writes its run, host, process and start time into the file, and a
run that waits for the name reports them. A file system without this lock is refused.
"""

from __future__ import annotations

import errno
import fcntl
import json
import os
import shutil
import socket
import sys
import threading
import time
import warnings
from collections.abc import Generator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

__all__ = [
    "SIDECAR_SUFFIX",
    "Held",
    "Holder",
    "HoldingError",
    "NameLockUnsupported",
    "NameWaitTimeout",
    "RecoveryError",
    "SameThreadHoldError",
    "Standing",
    "hold_name",
    "recover",
]

SIDECAR_SUFFIX = ".provenance.json"
HIDDEN = ".hydro-fetch"
_POLL = 0.01
_WOULD_BLOCK = frozenset({errno.EACCES, errno.EAGAIN})
_NO_FLOCK = frozenset({errno.ENOSYS, errno.EOPNOTSUPP, errno.ENOTSUP, errno.ENOLCK, errno.EINVAL})
_holds = threading.local()


class HoldingError(Exception):
    """The name of a product cannot be held."""


class NameLockUnsupported(HoldingError):  # noqa: N818
    """The file system of the name does not support the lock that holding it needs."""


class SameThreadHoldError(HoldingError):
    """This thread already holds the name, so a second request would wait for itself."""


class NameWaitTimeout(HoldingError, TimeoutError):  # noqa: N818
    """The name did not become free within the time allowed."""


class RecoveryError(HoldingError):
    """What a killed run left under the name is not a state the recovery knows."""


@dataclass(frozen=True)
class Holder:
    """The run that holds a name: its run, host, process and start time."""

    run: str
    host: str
    process: int
    started: str


@dataclass(frozen=True)
class Standing:
    """A finished product that stands under the name, with its record beside it."""

    product: Path
    record: Path


def _stamp() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def name_folder(path: str | Path) -> Path:
    """Return the hidden folder that holds everything about the name of `path`."""
    target = Path(path)
    return target.parent / HIDDEN / target.name


def _thread_keys() -> set[str]:
    keys = getattr(_holds, "keys", None)
    if keys is None:
        keys = set()
        _holds.keys = keys
    return keys


def _key(path: Path) -> str:
    return str(path.parent.resolve() / path.name)


def _read_holder(lock_path: Path) -> Holder | None:
    try:
        data = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    run, host, process, started = data.get("run"), data.get("host"), data.get("process"), data.get("started")
    if not isinstance(run, str) or not run or not isinstance(host, str) or not host:
        return None
    if not isinstance(process, int) or isinstance(process, bool) or not isinstance(started, str) or not started:
        return None
    return Holder(run=run, host=host, process=process, started=started)


def _write_holder(fd: int, holder: Holder) -> None:
    text = json.dumps(
        {"run": holder.run, "host": holder.host, "process": holder.process, "started": holder.started},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    os.lseek(fd, 0, os.SEEK_SET)
    os.ftruncate(fd, 0)
    os.write(fd, text)
    os.fsync(fd)


def _clear_holder(fd: int) -> None:
    with suppress(OSError):
        os.lseek(fd, 0, os.SEEK_SET)
        os.ftruncate(fd, 0)


def _unlink(path: Path) -> None:
    with suppress(FileNotFoundError):
        path.unlink()


def _rmtree(path: Path) -> None:
    if not os.path.lexists(path):
        return
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        _unlink(path)


def _next_aside_name(name_dir: Path) -> str:
    aside = name_dir / "aside"
    taken = []
    if aside.is_dir():
        for entry in aside.iterdir():
            if entry.name.isdigit():
                taken.append(int(entry.name))
    return str(max(taken, default=0) + 1)


def _move_replacing_to_aside(name_dir: Path) -> None:
    replacing = name_dir / "replacing"
    if not os.path.lexists(replacing):
        return
    aside = name_dir / "aside"
    aside.mkdir(parents=True, exist_ok=True)
    os.replace(replacing, aside / _next_aside_name(name_dir))


def recover(path: str | Path, name_dir: str | Path) -> Standing | None:
    """Repair what a killed run left under the name and return what stands there.

    The states are those of table T-recovery: a new pair in ``new/`` is removed, an old pair
    moved to ``replacing/`` is brought back while the new pair was not published, and when
    the new pair was published ``replacing/`` is moved to ``aside/{number}/``. A record alone
    under the name with no ``replacing/`` was left by a killed first write and is removed.
    """
    target = Path(path)
    folder = Path(name_dir)
    product = target
    record = target.with_name(target.name + SIDECAR_SUFFIX)
    replacing = folder / "replacing"
    old_product = replacing / target.name
    old_record = replacing / (target.name + SIDECAR_SUFFIX)
    new_dir = folder / "new"

    product_there = os.path.lexists(product)
    record_there = os.path.lexists(record)
    old_product_there = os.path.lexists(old_product)
    old_record_there = os.path.lexists(old_record)

    if old_product_there or old_record_there:
        if product_there and record_there:
            _move_replacing_to_aside(folder)
        elif record_there and not product_there:
            if old_record_there:
                _unlink(record)
                os.replace(old_record, record)
                if old_product_there:
                    os.replace(old_product, product)
            elif old_product_there:
                os.replace(old_product, product)
            else:
                _unlink(record)
            _rmtree(replacing)
        elif not record_there and not product_there:
            if old_record_there:
                os.replace(old_record, record)
            if old_product_there:
                os.replace(old_product, product)
            _rmtree(replacing)
        else:
            raise RecoveryError(f"{path}: a product stands under the name without its record")
    else:
        if record_there and not product_there:
            _unlink(record)
        elif product_there and not record_there:
            raise RecoveryError(f"{path}: a product stands under the name without its record")
        _rmtree(replacing)

    _rmtree(new_dir)
    product_there = os.path.lexists(product)
    record_there = os.path.lexists(record)
    if product_there and record_there:
        return Standing(product=product, record=record)
    if product_there or record_there:
        raise RecoveryError(f"{path}: the product and its record do not both stand under the name")
    return None


class Held:
    """A name held by this run: the lock, the state that stands there and where to write the pair.

    The holder passes ``held`` as the path of the artifact it writes; ``standing`` is the
    finished product that stands under the name after recovery, or None. The pair is written
    into ``new/`` under the held folder, and ``publish`` puts it in place: a first write moves
    the record and then the product to their names, and ``replace`` moves the old pair to
    ``replacing/`` and keeps it in ``aside/{number}/`` once the new pair has its names.
    ``waited`` says the lock was held by another run when this one asked, and ``active`` says
    the hold has not ended.
    """

    def __init__(
        self,
        *,
        path: Path,
        name_dir: Path,
        lock_path: Path,
        fd: int,
        run: str,
        replace: bool,
        standing: Standing | None,
        waited_for: Holder | None,
        waited: bool = False,
    ) -> None:
        self.path = path
        self.name_dir = name_dir
        self.lock_path = lock_path
        self.fd = fd
        self.run = run
        self.replace = replace
        self.standing = standing
        self.waited_for = waited_for
        self.waited = waited
        self.active = True

    def __fspath__(self) -> str:
        return os.fspath(self.path)

    def __str__(self) -> str:
        return str(self.path)

    @property
    def new_dir(self) -> Path:
        """The folder in which the new pair is written."""
        return self.name_dir / "new"

    @property
    def replacing_dir(self) -> Path:
        """The folder that takes the standing pair while it is replaced."""
        return self.name_dir / "replacing"

    def clear_staging(self) -> None:
        """Remove the pair being written in ``new/``."""
        _rmtree(self.new_dir)

    def publish(self) -> Path:
        """Put the pair written whole in ``new/`` in place under the name and return the path."""
        if not self.active:
            raise HoldingError(f"{self.path}: the hold of the name has ended")
        name = self.path.name
        record_name = name + SIDECAR_SUFFIX
        new_product = self.new_dir / name
        new_record = self.new_dir / record_name
        record = self.path.with_name(record_name)
        if self.standing is None:
            os.replace(new_record, record)
            os.replace(new_product, self.path)
        else:
            if not self.replace:
                raise HoldingError(
                    f"{self.path}: a finished product stands under the name; a replacement was not asked for"
                )
            replacing = self.replacing_dir
            replacing.mkdir(parents=True, exist_ok=True)
            try:
                os.replace(self.path, replacing / name)
                os.replace(record, replacing / record_name)
                os.replace(new_record, record)
                os.replace(new_product, self.path)
                _move_replacing_to_aside(self.name_dir)
            except BaseException:
                recover(self.path, self.name_dir)
                raise
        _rmtree(self.new_dir)
        self.standing = Standing(product=self.path, record=record)
        return self.path


@contextmanager
def hold_name(
    path: str | Path,
    run: str,
    *,
    replace: bool = False,
    timeout: float | None = None,
) -> Generator[Held, None, None]:
    """Hold the name of `path` for the block, as `run`, and recover what a killed run left.

    A second run asking for the same name waits, reporting the run that holds it, until the
    name is free. A second request for the same name in the same thread is refused, because
    it would wait for itself. With ``replace`` the caller may pass the held name to a write
    that replaces a finished product; without it a write to a finished name is refused. The
    lock is freed when the block ends, on a refusal and on an error alike.
    """
    if not isinstance(run, str) or not run:
        raise HoldingError("run: must be a non-empty text")
    if timeout is not None and timeout < 0:
        raise HoldingError(f"timeout: must not be negative, not {timeout!r}")
    target = Path(path)
    key = _key(target)
    keys = _thread_keys()
    if key in keys:
        raise SameThreadHoldError(f"{target}: this thread already holds the name, so the request would wait for itself")
    name_dir = name_folder(target)
    name_dir.mkdir(parents=True, exist_ok=True)
    lock_path = name_dir / "lock"
    try:
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o644)
    except OSError as exc:
        raise NameLockUnsupported(f"{target}: the lock file cannot be opened: {exc}") from exc
    waited_for: Holder | None = None
    waited = False
    locked = False
    keys.add(key)
    try:
        reported = False
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError as exc:
                if exc.errno in _NO_FLOCK:
                    raise NameLockUnsupported(
                        f"{target}: the file system does not support a lock of the name: {exc}"
                    ) from exc
                if exc.errno not in _WOULD_BLOCK:
                    raise
                waited = True
                holder = _read_holder(lock_path)
                if holder is not None and waited_for is None:
                    waited_for = holder
                if holder is not None and not reported:
                    reported = True
                    message = (
                        f"waiting for the name {target}: held by run {holder.run!r} on host {holder.host!r} "
                        f"process {holder.process} since {holder.started}"
                    )
                    warnings.warn(message, RuntimeWarning, stacklevel=2)
                    print(message, file=sys.stderr, flush=True)
                if deadline is not None and time.monotonic() >= deadline:
                    raise NameWaitTimeout(
                        f"waited {timeout} s for the name {target}: still held by {waited_for}"
                    ) from exc
                time.sleep(_POLL)
        holder = Holder(run=run, host=socket.gethostname(), process=os.getpid(), started=_stamp())
        _write_holder(fd, holder)
        standing = recover(target, name_dir)
        held = Held(
            path=target,
            name_dir=name_dir,
            lock_path=lock_path,
            fd=fd,
            run=run,
            replace=replace,
            standing=standing,
            waited_for=waited_for,
            waited=waited,
        )
        try:
            yield held
        finally:
            held.active = False
            held.clear_staging()
            _clear_holder(fd)
    finally:
        keys.discard(key)
        if locked:
            with suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
