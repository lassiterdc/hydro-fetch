"""The provenance record of one artifact, as an RO-Crate 1.2 graph built from plain data.

The record has two forms. The sidecar form holds everything. The in-band form, embedded in the
artifact, is the sidecar form without the volatile facts of the run that wrote it, so it is a
function of the inputs alone. The records of the parents are merged into the graph, which makes
the chain back to every retrieval readable from the last artifact.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

from hydro_fetch import __version__
from hydro_fetch.product.canonical import canonical_bytes, canonical_json
from hydro_fetch.product.container import DIGEST_SCOPE
from hydro_fetch.product.profile import Profile, load_profile

__all__ = [
    "PROFILE_URI",
    "ROCRATE_CONTEXT",
    "ROOT_ID",
    "SIDECAR_SUFFIX",
    "ParentRecord",
    "Record",
    "RecordError",
    "Retrieval",
    "build_record",
]

ROCRATE_CONTEXT = "https://w3id.org/ro/crate/1.2/context"
ROCRATE_SPEC = "https://w3id.org/ro/crate/1.2"
PROFILE_URI = "https://github.com/lassiterdc/hydro-fetch/profile"
TERMS_URI = "https://github.com/lassiterdc/hydro-fetch/terms#"
SIDECAR_SUFFIX = ".provenance.json"

ROOT_ID = "./"
ACTION_ID = "#action"
DESCRIPTOR_ID = "ro-crate-metadata.json"
LICENSE_ID = "#license-not-stated"

# A term defined under this prefix is volatile, so a reader can strip fields it does not know.
VOLATILE_PREFIX = "hfv:"
# The volatile fields RO-Crate has a term for: field name -> (entity, term). The others are
# properties of this run's action under their own names.
VOLATILE_TERMS = {
    "run_start": (ACTION_ID, "startTime"),
    "run_end": (ACTION_ID, "endTime"),
    "acting_agent": (ACTION_ID, "agent"),
    "published": (ROOT_ID, "datePublished"),
    "modified": (ROOT_ID, "dateModified"),
}
# Fields the builder states itself.
DERIVED_FIELDS = ("conforms_to", "chain_complete")


class RecordError(ValueError):
    """A record cannot be built from what was given."""


@dataclass(frozen=True)
class Retrieval:
    """One retrieved unit: where it came from, when, and what arrived."""

    uri: str
    retrieved_at: str
    byte_length: int
    sha256: str


@dataclass(frozen=True)
class ParentRecord:
    """One parent artifact: its payload digest and its record, or None when it carries none."""

    path: Path
    digest: str
    document: Mapping[str, Any] | None = None

    @property
    def root(self) -> Mapping[str, Any] | None:
        """Return the root entity of the parent's record."""
        if self.document is None:
            return None
        return next((entity for entity in self.document["@graph"] if entity["@id"] == ROOT_ID), None)

    @property
    def chain_complete(self) -> bool:
        root = self.root
        return root is not None and root.get("chain_complete") == "true"


@dataclass(frozen=True)
class Record:
    """A built record.

    `fields` holds the canonical JSON text of every deterministic field, as the artifact stores it.
    `document` is the in-band graph. `volatile` maps an entity to its volatile properties.
    """

    fields: Mapping[str, str]
    document: Mapping[str, Any]
    volatile: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)

    def in_band(self) -> str:
        """Return the serialized record that is embedded in the artifact."""
        return canonical_json(self.document)

    def sidecar(self) -> str:
        """Return the serialized record of the sidecar, volatile facts included."""
        context, terms = self.document["@context"]
        own = {
            name: VOLATILE_PREFIX + name
            for added in self.volatile.values()
            for name in added
            if name not in {term for _, term in VOLATILE_TERMS.values()}
        }
        if own:
            terms = {**terms, VOLATILE_PREFIX.rstrip(":"): TERMS_URI + "volatile/", **own}
        graph = [{**entity, **self.volatile.get(entity["@id"], {})} for entity in self.document["@graph"]]
        return canonical_json({"@context": [context, terms], "@graph": graph})


def _digest_id(prefix: str, content: Any) -> str:
    return f"#{prefix}-{hashlib.sha256(canonical_bytes(content)).hexdigest()[:16]}"


def _ref(identifier: str) -> dict[str, str]:
    return {"@id": identifier}


def _add(graph: dict[str, dict[str, Any]], entity: dict[str, Any]) -> str:
    identifier = entity["@id"]
    if graph.setdefault(identifier, entity) != entity:
        raise RecordError(f"two entities named {identifier} differ")
    return identifier


def _stripped(document: Mapping[str, Any]) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
    """Return the local terms and the entities of a parent record without its volatile facts."""
    _, terms = document["@context"]
    volatile = {name for name, iri in terms.items() if iri.startswith(VOLATILE_PREFIX)}
    kept = {name: iri for name, iri in terms.items() if name not in volatile and name != VOLATILE_PREFIX.rstrip(":")}
    standard: dict[str, set[str]] = {}
    for entity_id, term in VOLATILE_TERMS.values():
        standard.setdefault(entity_id, set()).add(term)
    entities = {}
    for entity in document["@graph"]:
        dropped = volatile | standard.get(entity["@id"], set())
        entities[entity["@id"]] = {key: value for key, value in entity.items() if key not in dropped}
    return kept, entities


def _add_parent(graph: dict[str, dict[str, Any]], terms: dict[str, str], parent: ParentRecord) -> str:
    """Add one parent and everything its record holds; return the id of its input entity."""
    name = Path(parent.path).name
    entity = {"@type": "CreativeWork", "name": name, "sha256": parent.digest, "parentDigestScope": DIGEST_SCOPE}
    if parent.document is None:
        entity |= {
            "identifier": str(parent.path),
            "description": "No record was found for this input, so the chain is incomplete here.",
            "chain_complete": "false",
        }
        return _add(graph, {"@id": _digest_id("input", entity), **entity})

    parent_terms, entities = _stripped(parent.document)
    if ROOT_ID not in entities:
        raise RecordError(f"{parent.path}: its record has no root entity")
    terms.update(parent_terms)
    input_id = _digest_id("input", {"name": name, "digest": parent.digest, "record": [parent_terms, entities]})
    root = entities.pop(ROOT_ID)
    entity |= {key: value for key, value in root.items() if key in parent_terms or key == "conformsTo"}

    # The parent's own descriptor, data entity and licence describe its crate, not this one.
    for part in (DESCRIPTOR_ID, LICENSE_ID, *(ref["@id"] for ref in root.get("hasPart", ()))):
        entities.pop(part, None)
    action = entities.pop(ACTION_ID, None)
    if action is not None:
        action_id = input_id.replace("#input-", "#action-")
        _add(graph, {**action, "@id": action_id, "result": _ref(input_id)})
    for other in entities.values():
        _add(graph, other)
    return _add(graph, {"@id": input_id, **entity})


def _add_retrieval(graph: dict[str, dict[str, Any]], retrieval: Retrieval) -> str:
    entity = {
        "@type": "CreativeWork",
        "url": retrieval.uri,
        "retrievedAt": retrieval.retrieved_at,
        "contentSize": str(retrieval.byte_length),
        "sha256": retrieval.sha256,
    }
    return _add(graph, {"@id": _digest_id("retrieval", entity), **entity})


def build_record(
    artifact_name: str,
    *,
    fields: Mapping[str, str],
    inputs: Sequence[ParentRecord | Retrieval],
    volatile: Mapping[str, Any] | None = None,
    directory: bool = False,
    profile: Profile | None = None,
) -> Record:
    """Build the record of the artifact `artifact_name`.

    `fields` holds the canonical JSON text of the deterministic fields; every core field is needed
    except `conforms_to` and `chain_complete`, which are stated here. `inputs` are the parents or
    the retrievals the artifact was made from. `volatile` holds the values of volatile fields.
    `directory` marks an artifact that is a directory store.
    """
    profile = profile or load_profile()
    volatile = dict(volatile or {})
    declared = profile.fields

    wrong = sorted(
        name
        for name in fields
        if name not in declared or declared[name].determinism != "deterministic" or name in DERIVED_FIELDS
    )
    if wrong:
        raise RecordError(f"not a deterministic field a caller states: {', '.join(wrong)}")
    missing = [name for name in profile.fields_in("core") if name not in fields and name not in DERIVED_FIELDS]
    if missing:
        raise RecordError(f"missing core field(s) {', '.join(missing)}")
    wrong = sorted(name for name in volatile if name not in declared or declared[name].determinism != "volatile")
    if wrong:
        raise RecordError(f"not a volatile field: {', '.join(wrong)}")
    if not inputs:
        raise RecordError("a record names at least one input, or its chain simply ends")

    profile_id = f"{PROFILE_URI}/{profile.version}"
    complete = all(item.chain_complete for item in inputs if isinstance(item, ParentRecord))
    values = {**fields, "conforms_to": canonical_json(profile_id), "chain_complete": canonical_json(complete)}

    terms = {"hf": TERMS_URI}
    terms |= {name: f"hf:{name}" for name, entry in declared.items() if entry.determinism == "deterministic"}
    terms |= {name: f"hf:{name}" for name in ("retrievedAt", "parentDigestScope")}

    graph: dict[str, dict[str, Any]] = {}
    input_ids = sorted(
        {
            _add_parent(graph, terms, item) if isinstance(item, ParentRecord) else _add_retrieval(graph, item)
            for item in inputs
        }
    )

    software = {"@type": "SoftwareApplication", "name": "hydro-fetch", "softwareVersion": __version__}
    software_id = _add(graph, {"@id": _digest_id("software", software), **software})
    _add(
        graph,
        {
            "@id": profile_id,
            "@type": ["CreativeWork", "Profile"],
            "name": "hydro-fetch product profile",
            "version": profile.version,
        },
    )
    _add(graph, {"@id": LICENSE_ID, "@type": "CreativeWork", "name": "Licence not stated"})
    _add(
        graph,
        {
            "@id": ACTION_ID,
            "@type": "CreateAction",
            "name": "emit",
            "instrument": _ref(software_id),
            "object": [_ref(identifier) for identifier in input_ids],
            "result": _ref(ROOT_ID),
        },
    )
    artifact_id = quote(artifact_name) + ("/" if directory else "")
    _add(graph, {"@id": artifact_id, "@type": "Dataset" if directory else "File", "name": artifact_name})
    _add(
        graph,
        {
            "@id": ROOT_ID,
            "@type": "Dataset",
            "name": artifact_name,
            "description": f"Provenance record of {artifact_name}",
            "conformsTo": _ref(profile_id),
            "license": _ref(LICENSE_ID),
            "hasPart": [_ref(artifact_id)],
            "mentions": _ref(ACTION_ID),
            **values,
        },
    )
    _add(
        graph,
        {"@id": DESCRIPTOR_ID, "@type": "CreativeWork", "about": _ref(ROOT_ID), "conformsTo": _ref(ROCRATE_SPEC)},
    )

    added: dict[str, dict[str, Any]] = {}
    for name, value in volatile.items():
        entity_id, term = VOLATILE_TERMS.get(name, (ACTION_ID, name))
        added.setdefault(entity_id, {})[term] = value

    document = {"@context": [ROCRATE_CONTEXT, terms], "@graph": [graph[key] for key in sorted(graph)]}
    return Record(fields=values, document=document, volatile=added)
