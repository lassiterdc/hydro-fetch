"""Read a parent's record from the artifacts themselves, never from a log.

The sidecar is read when present and the in-band copy otherwise. A parent with neither is
returned without a record, which makes the chain of anything made from it incomplete. `open_file`
is the one public reader of a product and of a result; a result is refused as an input before its
version is judged.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import xarray as xr

from hydro_fetch.product.container import RECORD_NAME, open_artifact, payload_digest
from hydro_fetch.product.profile import Profile, load_profile
from hydro_fetch.product.record import PROFILE_URI, ROOT_ID, SIDECAR_SUFFIX, ParentRecord
from hydro_fetch.product.result import (
    ResultError,
    check_result_version,
    is_result_file,
    is_result_record,
)

__all__ = ["OpenedFile", "ProjectionError", "open_file", "read_parent"]


class ProjectionError(ValueError):
    """A parent carries a record that cannot be read or must not be read."""


def _check(path: Path, document: Any, profile: Profile) -> Mapping[str, Any]:
    """Return `document` if it is a record of this package that this profile can read."""
    try:
        _, terms = document["@context"]
        entities = {entity["@id"]: entity for entity in document["@graph"]}
        declared = entities[ROOT_ID]["conformsTo"]["@id"]
        terms.items()
    except (TypeError, ValueError, KeyError, AttributeError) as exc:
        raise ProjectionError(f"{path}: its record is malformed: {exc!r}") from exc
    # Another family of profiles is left as declared; a new major version of ours is breaking.
    if declared.startswith(PROFILE_URI + "/"):
        version = str(entities.get(declared, {}).get("version", ""))
        major, _, minor = version.partition(".")
        if not (major.isdigit() and minor.isdigit()) or major != profile.version.partition(".")[0]:
            raise ProjectionError(
                f"{path}: its record follows profile version {version!r}, which {profile.version} cannot read"
            )
    return document


def _record_text(path: Path, data: xr.Dataset) -> str | bytes | None:
    """Return the text of the record beside `path`, or the record inside `data`, or None."""
    sidecar = path.with_name(path.name + SIDECAR_SUFFIX)
    if sidecar.exists():
        return sidecar.read_text(encoding="utf-8")
    if RECORD_NAME not in data:
        return None
    values = data[RECORD_NAME].values
    # A classic netCDF copy stores the string as characters, left unjoined undecoded.
    return values.item() if values.ndim == 0 else values.tobytes()


@dataclass(frozen=True)
class OpenedFile:
    """What one file `emit` wrote holds: which of product or result it is, its values and record."""

    sort: str
    values: xr.Dataset
    record: Mapping[str, Any] | None

    def close(self) -> None:
        """Close the opened values."""
        self.values.close()

    def __enter__(self) -> OpenedFile:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def open_file(path: str | Path, *, profile: Profile | None = None) -> OpenedFile:
    """Open a product or a result at `path` and give its sort, values and record.

    This is the only public function that reads a result. `sort` is ``result`` when the file
    carries the mark of a result or its record follows the result form, and ``product`` otherwise.
    The sidecar record is read when present and the in-band record otherwise. A refusal of a
    record for a later major version names both versions. The caller closes the values.
    """
    profile = profile or load_profile()
    path = Path(path)
    data = open_artifact(path, profile=profile)
    try:
        marked = is_result_file(data)
        try:
            text = _record_text(path, data)
            document = None if text is None else json.loads(text)
        except (OSError, ValueError, TypeError) as exc:
            raise ProjectionError(f"{path}: cannot read its record: {exc}") from exc
        if document is not None and is_result_record(document):
            try:
                check_result_version(document)
            except ResultError as exc:
                raise ProjectionError(f"{path}: {exc}") from exc
            return OpenedFile("result", data, document)
        if marked:
            return OpenedFile("result", data, document)
        if document is not None:
            _check(path, document, profile)
        return OpenedFile("product", data, document)
    except BaseException:
        data.close()
        raise


def read_parent(path: str | Path, *, profile: Profile | None = None) -> ParentRecord:
    """Return the payload digest and the record of the parent artifact at `path`.

    A result is refused as an input before its version is judged, whether the mark stands in the
    file or in its record.
    """
    profile = profile or load_profile()
    path = Path(path)
    digest = payload_digest(path, profile=profile)
    try:
        with open_artifact(path, decode=False, profile=profile) as data:
            if is_result_file(data):
                raise ProjectionError(f"{path}: it is a result, and is not an input")
            text = _record_text(path, data)
    except ProjectionError:
        raise
    except (OSError, ValueError, TypeError) as exc:
        raise ProjectionError(f"{path}: cannot read its record: {exc}") from exc
    if text is None:
        return ParentRecord(path, digest)
    try:
        document = json.loads(text)
    except (TypeError, ValueError) as exc:
        raise ProjectionError(f"{path}: cannot read its record: {exc}") from exc
    if is_result_record(document):
        raise ProjectionError(f"{path}: it is a result, and is not an input")
    return ParentRecord(path, digest, _check(path, document, profile))
