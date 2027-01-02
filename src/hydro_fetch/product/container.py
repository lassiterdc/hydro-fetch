"""The netCDF and zarr writer, reader and logical payload digest.

The record fields are scalar coordinates named ``hf_{field}`` and the full record is
``hf_record``. A writer embeds the serialized values it receives and composes nothing.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from pathlib import Path
from types import MappingProxyType
from typing import Any

import dask
import numpy as np
import xarray as xr
from dask.delayed import Delayed
from xarray.backends import NetCDF4DataStore
from xarray.backends.common import ArrayWriter
from zarr.codecs import BloscCodec

from hydro_fetch.product.canonical import canonical_bytes
from hydro_fetch.product.profile import Profile, load_profile

__all__ = [
    "COMPRESSION",
    "DIGEST_SCOPE",
    "FIELD_PREFIX",
    "RECORD_NAME",
    "RESULT_MARK",
    "ContainerError",
    "open_artifact",
    "payload_digest",
    "read_netcdf",
    "read_zarr",
    "write_netcdf",
    "write_zarr",
]

FIELD_PREFIX = "hf_"
RECORD_NAME = FIELD_PREFIX + "record"
RESULT_MARK = FIELD_PREFIX + "result"
DIGEST_SCOPE = "payload-logical"
BLOCK_BYTES = 8 * 1024 * 1024

# Per-variable encoding applied to every numeric array; a caller's `compression` replaces it.
COMPRESSION: Mapping[str, Mapping[str, Any]] = MappingProxyType(
    {
        "netcdf": MappingProxyType({"zlib": True, "complevel": 4, "shuffle": True}),
        "zarr": MappingProxyType({"compressors": (BloscCodec(cname="zstd", clevel=5, shuffle="shuffle"),)}),
    }
)
# Encoding that decides what a reader sees. Layout and codec keys of an earlier store are dropped.
VALUE_ENCODING = ("dtype", "_FillValue", "missing_value", "scale_factor", "add_offset", "units", "calendar")


class ContainerError(Exception):
    """A container cannot be written or read; `path` names it."""

    def __init__(self, path: str | Path, message: str) -> None:
        super().__init__(f"{path}: {message}")
        self.path = Path(path)


def _threaded() -> bool:
    """Whether `dask` runs the work of a write in threads; a caller's other scheduler is kept."""
    return dask.config.get("scheduler", None) in (None, "threads", "threading")


def _compute(write: Delayed) -> None:
    """Do the `dask` work of a write in a pool of threads of its own, and wait for it.

    A failed block makes `dask` raise while other threads still write; without the wait they would
    put parts back after the caller has removed them. The pool is handed to this work alone, so no
    setting of `dask` changes under another write.
    """
    with ThreadPoolExecutor(dask.config.get("num_workers", None) or os.cpu_count()) as pool:
        write.compute(scheduler="threads", pool=pool)


def _netcdf_in_own_pool(data: xr.Dataset, path: Path) -> None:
    """Write `data` as netCDF with a pool of this write, and close the file also when it fails.

    `to_netcdf(compute=False)` would leave the file of a failed write open.
    """
    store = NetCDF4DataStore.open(path, mode="w", format="NETCDF4")
    try:
        writer = ArrayWriter()
        data.dump_to_store(store, writer=writer)
        write = writer.sync(compute=False)  # None when every value is in memory and written
        if write is not None:
            _compute(write)
    finally:
        store.close()


def _prepare(
    data: xr.Dataset,
    path: Path,
    fields: Mapping[str, str],
    record: str,
    compression: Mapping[str, Any],
) -> xr.Dataset:
    """Return a copy of `data` carrying the record values and this write's encoding."""
    if path.exists():
        raise ContainerError(path, "already exists")
    values = {FIELD_PREFIX + name: value for name, value in fields.items()}
    if RECORD_NAME in values:
        raise ContainerError(path, f"{RECORD_NAME} is the record itself and cannot be a field")
    values[RECORD_NAME] = record
    # The shallow copy gives this write its own variables, so the caller's encoding is never touched.
    out = data.drop_vars([name for name in data.variables if str(name).startswith(FIELD_PREFIX)]).copy(deep=False)
    out.encoding = {}
    for variable in out.variables.values():
        variable.encoding = {key: value for key, value in variable.encoding.items() if key in VALUE_ENCODING}
        if variable.ndim and variable.dtype.kind in "biufcmM":
            variable.encoding.update(compression)
    return out.assign_coords({name: np.array(value, dtype=object) for name, value in values.items()})


def write_netcdf(
    data: xr.Dataset,
    path: str | Path,
    *,
    fields: Mapping[str, str],
    record: str,
    compression: Mapping[str, Any] | None = None,
) -> None:
    """Write `data` as a new netCDF file with the serialized `fields` and `record`."""
    path = Path(path)
    try:
        out = _prepare(data, path, fields, record, COMPRESSION["netcdf"] if compression is None else compression)
        if _threaded():
            _netcdf_in_own_pool(out, path)
        else:
            out.to_netcdf(path, engine="netcdf4", format="NETCDF4")
    except ContainerError:
        raise
    except Exception as exc:  # backends raise many error types; each must carry the path
        raise ContainerError(path, f"cannot write netCDF: {exc}") from exc


def _as_string(value: np.ndarray) -> np.ndarray:
    """Return a fixed-width text array as objects of text, which zarr v3 stores as `string`."""
    if value.dtype.kind == "U":
        return value.astype(object)
    decoded = np.array([item.decode("utf-8") for item in value.reshape(-1).tolist()], dtype=object)
    return decoded.reshape(value.shape)


def _zarr_text(data: xr.Dataset) -> xr.Dataset:
    """Return a copy of `data` whose fixed-width text variables are stored as zarr `string`."""
    out = data.copy(deep=False)
    for name in list(out.variables):
        variable = out.variables[name]
        if variable.dtype.kind not in "US":
            continue
        text = xr.Variable(variable.dims, _as_string(np.asarray(variable.values)), attrs=dict(variable.attrs))
        text.encoding = {key: value for key, value in variable.encoding.items() if key not in ("dtype", "_FillValue")}
        out[name] = text
    return out


def write_zarr(
    data: xr.Dataset,
    path: str | Path,
    *,
    fields: Mapping[str, str],
    record: str,
    compression: Mapping[str, Any] | None = None,
) -> None:
    """Write `data` as a new zarr v3 store with the serialized `fields` and `record`.

    Text held in a fixed-width numpy array is written as the zarr v3 `string` type.
    """
    path = Path(path)
    try:
        out = _prepare(data, path, fields, record, COMPRESSION["zarr"] if compression is None else compression)
        out = _zarr_text(out)
        if _threaded():
            _compute(out.to_zarr(path, mode="w-", zarr_format=3, consolidated=False, compute=False))
        else:
            out.to_zarr(path, mode="w-", zarr_format=3, consolidated=False)
    except ContainerError:
        raise
    except Exception as exc:
        raise ContainerError(path, f"cannot write zarr: {exc}") from exc


def read_netcdf(path: str | Path, *, decode: bool = True) -> xr.Dataset:
    """Open a netCDF file lazily; the caller closes it. `decode=False` gives the stored values."""
    try:
        return xr.open_dataset(path, engine="netcdf4", decode_cf=decode, cache=False)
    except Exception as exc:
        raise ContainerError(path, f"cannot read netCDF: {exc}") from exc


def read_zarr(path: str | Path, *, decode: bool = True) -> xr.Dataset:
    """Open a zarr store lazily; the caller closes it. `decode=False` gives the stored values."""
    try:
        return xr.open_dataset(path, engine="zarr", decode_cf=decode, chunks=None, consolidated=False, cache=False)
    except Exception as exc:
        raise ContainerError(path, f"cannot read zarr: {exc}") from exc


def open_artifact(path: str | Path, *, decode: bool = True, profile: Profile | None = None) -> xr.Dataset:
    """Open the artifact at `path` with whichever of the profile's container readers accepts it."""
    failures = []
    for entry in (profile or load_profile()).formats.values():
        if entry.channel_class != "container":
            continue
        module, attribute = entry.reader.split(":")
        try:
            return getattr(import_module(module), attribute)(path, decode=decode)
        except ContainerError as exc:
            failures.append(str(exc))
    raise ContainerError(path, f"no container reader accepts it: {'; '.join(failures)}")


def _attribute(value: Any) -> Any:
    """Return an attribute as JSON data that keeps its type and exact value, NaN included."""
    array = np.asarray(value)
    if array.dtype.kind in "OUT":
        return {"text": array.tolist()}
    if array.dtype.kind == "S":
        return {"bytes": [item.hex() for item in array.ravel().tolist()], "shape": array.shape}
    little = array.astype(array.dtype.newbyteorder("<"))
    return {"dtype": little.dtype.str, "shape": array.shape, "data": little.tobytes().hex()}


def _hash_values(digest: Any, variable: xr.Variable, textual: bool) -> None:
    """Feed the stored values of `variable` to `digest`, one block at a time."""
    row = variable.dtype.itemsize or 1
    for size in variable.shape[1:]:
        row *= size
    step = max(1, BLOCK_BYTES // max(1, row))
    blocks = (
        (variable[start : start + step] for start in range(0, variable.shape[0], step))
        if variable.ndim
        else (variable,)
    )
    for block in blocks:
        values = np.asarray(block.values)
        if textual:
            for item in values.ravel().tolist():
                digest.update(canonical_bytes(item.hex() if isinstance(item, bytes) else item) + b"\n")
        else:
            digest.update(values.astype(values.dtype.newbyteorder("<"), copy=False).tobytes())


def payload_digest(path: str | Path, *, profile: Profile | None = None) -> str:
    """Return the sha256 of the logical payload of the artifact at `path`.

    Covers each variable's name, dimensions, dtype, shape, attributes and stored values. The
    record variables and file-level attributes are left out, and so are chunking and compression.
    """
    digest = hashlib.sha256()
    try:
        with open_artifact(path, decode=False, profile=profile) as data:
            for name in sorted(map(str, data.variables)):
                if name.startswith(FIELD_PREFIX):
                    continue
                variable = data.variables[name]
                attributes = dict(variable.attrs)
                if "coordinates" in attributes:
                    # xarray lists the scalar record coordinates here; they are not payload.
                    kept = [word for word in attributes.pop("coordinates").split() if not word.startswith(FIELD_PREFIX)]
                    if kept:
                        attributes["coordinates"] = " ".join(sorted(kept))
                textual = variable.dtype.kind in "OUTS"
                header = {
                    "name": name,
                    "dims": variable.dims,
                    "dtype": "text" if textual else variable.dtype.newbyteorder("<").str,
                    "shape": variable.shape,
                    "attributes": {str(key): _attribute(value) for key, value in attributes.items()},
                }
                digest.update(canonical_bytes(header) + b"\n")
                _hash_values(digest, variable, textual)
    except ContainerError:
        raise
    except Exception as exc:
        raise ContainerError(path, f"cannot digest: {exc}") from exc
    return digest.hexdigest()
