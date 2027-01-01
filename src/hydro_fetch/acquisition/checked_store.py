"""A read-only zarr store over the files of retrieval records that never reads a missing part as fill.

zarr takes a key a store does not have as a chunk of fill values. A store over part of a source
must not: ``CheckedStore`` knows every key the plan asked for and the path of its file. A planned
key without a file raises :class:`MissingPart`, and any other key raises :class:`UnplannedPart`.
Only the descriptions of the other zarr format, ``zarr.json``, return nothing, as zarr expects
when it finds out the format of a store.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterable, Mapping
from pathlib import Path
from typing import Any

from zarr.abc.store import ByteRequest, Store
from zarr.core.buffer import Buffer, BufferPrototype
from zarr.storage import LocalStore, WrapperStore

from hydro_fetch.failures import RetrievalError

__all__ = ["CheckedStore", "MissingPart", "UnplannedPart"]

_OTHER_FORMAT = "zarr.json"


class MissingPart(RetrievalError):  # noqa: N818
    """A planned part has no file."""


class UnplannedPart(RetrievalError):  # noqa: N818
    """A part was asked for that the plan did not hold."""


class CheckedStore(WrapperStore[LocalStore]):
    """The keys of one zarr store, each served by its file below ``root``.

    ``planned`` holds the keys the plan asked for, and ``files`` maps each key that was retrieved
    to its path relative to ``root``, as a retrieval record states it.
    """

    def __init__(self, root: str | Path, planned: Iterable[str], files: Mapping[str, str | Path]) -> None:
        super().__init__(LocalStore(root, read_only=True))
        self._planned = frozenset(planned)
        self._files = {key: Path(path).as_posix() for key, path in files.items()}

    def _with_store(self, store: LocalStore) -> CheckedStore:
        return type(self)(store.root, self._planned, self._files)

    def __eq__(self, value: object) -> bool:
        return (
            isinstance(value, CheckedStore)
            and self._store == value._store
            and (self._planned, self._files) == (value._planned, value._files)
        )

    def _path(self, key: str) -> str | None:
        """Return the path of a planned key, or None for a description of the other format."""
        if key.rsplit("/", 1)[-1] == _OTHER_FORMAT:
            return None
        if key not in self._planned:
            raise UnplannedPart(f"the part {key!r} was not planned")
        path = self._files.get(key)
        if path is None:
            raise MissingPart(f"the part {key!r} has no file")
        return path

    def _found(self, key: str, value: Buffer | None) -> Buffer:
        if value is None:
            raise MissingPart(f"the file of the part {key!r} is gone from {self._files[key]}")
        return value

    async def get(self, key: str, prototype: BufferPrototype, byte_range: ByteRequest | None = None) -> Buffer | None:
        """Return the bytes of a planned key from its file."""
        path = self._path(key)
        if path is None:
            return None
        return self._found(key, await self._store.get(path, prototype, byte_range))

    def get_sync(
        self, key: str, *, prototype: BufferPrototype | None = None, byte_range: ByteRequest | None = None
    ) -> Buffer | None:
        """Do as :meth:`get`, for the path zarr reads without an event loop."""
        path = self._path(key)
        if path is None:
            return None
        return self._found(key, self._store.get_sync(path, prototype=prototype, byte_range=byte_range))

    async def get_partial_values(
        self, prototype: BufferPrototype, key_ranges: Iterable[tuple[str, ByteRequest | None]]
    ) -> list[Buffer | None]:
        """Return several byte ranges, each through :meth:`get`."""
        return [await self.get(key, prototype, byte_range) for key, byte_range in key_ranges]

    # The wrapper would hand these keys to the local store unchecked; the base class reads through ``get``.
    _get_many = Store._get_many
    if hasattr(Store, "get_ranges"):  # a zarr release without this method has no such read to override
        get_ranges = Store.get_ranges

    async def exists(self, key: str) -> bool:
        """Say whether a key is planned and its file stands."""
        path = self._files.get(key)
        return key in self._planned and path is not None and await self._store.exists(path)

    @property
    def supports_listing(self) -> bool:
        """False: the folders below the root are those of the raw store, not of a zarr store."""
        return False

    def list(self) -> AsyncIterator[str]:
        """Refuse to list."""
        raise NotImplementedError("a checked store is not listed")

    def list_prefix(self, prefix: str) -> AsyncIterator[str]:
        """Refuse to list."""
        raise NotImplementedError("a checked store is not listed")

    def list_dir(self, prefix: str) -> AsyncIterator[str]:
        """Refuse to list."""
        raise NotImplementedError("a checked store is not listed")

    def __repr__(self) -> str:
        return f"CheckedStore({str(self._store.root)!r}, {len(self._planned)} planned)"

    def __str__(self) -> str:
        return f"checked-{self._store}"

    def __reduce__(self) -> tuple[Any, ...]:
        return type(self), (self._store.root, self._planned, self._files)
