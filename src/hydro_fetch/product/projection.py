"""Read a parent's record from the artifacts themselves, never from a log.

The sidecar is read when present and the in-band copy otherwise. A parent with neither is
returned without a record, which makes the chain of anything made from it incomplete.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from hydro_fetch.product.container import RECORD_NAME, open_artifact, payload_digest
from hydro_fetch.product.profile import Profile, load_profile
from hydro_fetch.product.record import PROFILE_URI, ROOT_ID, SIDECAR_SUFFIX, ParentRecord

__all__ = ["ProjectionError", "read_parent"]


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


def read_parent(path: str | Path, *, profile: Profile | None = None) -> ParentRecord:
    """Return the payload digest and the record of the parent artifact at `path`."""
    profile = profile or load_profile()
    path = Path(path)
    digest = payload_digest(path, profile=profile)
    sidecar = path.with_name(path.name + SIDECAR_SUFFIX)
    text = None
    try:
        if sidecar.exists():
            text = sidecar.read_text(encoding="utf-8")
        else:
            with open_artifact(path, decode=False, profile=profile) as data:
                if RECORD_NAME in data:
                    values = data[RECORD_NAME].values
                    # A classic netCDF copy stores the string as characters, left unjoined undecoded.
                    text = values.item() if values.ndim == 0 else values.tobytes()
        if text is None:
            return ParentRecord(path, digest)
        document = json.loads(text)
    except (OSError, ValueError, TypeError) as exc:
        raise ProjectionError(f"{path}: cannot read its record: {exc}") from exc
    return ParentRecord(path, digest, _check(path, document, profile))
