"""The provenance record of one artifact, as an RO-Crate 1.2 graph built from plain data.

The record has two forms. The sidecar form holds everything. The in-band form, embedded in the
artifact, is the sidecar form without the volatile facts of the run that wrote it, so it is a
function of the inputs alone. The records of the parents are merged into the graph, which makes
the chain back to every retrieval readable from the last artifact.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from hydro_fetch import __version__
from hydro_fetch.product.canonical import canonical_bytes, canonical_json
from hydro_fetch.product.container import DIGEST_SCOPE
from hydro_fetch.product.names import SIDECAR_SUFFIX
from hydro_fetch.product.profile import Profile, load_profile

__all__ = [
    "PROFILE_URI",
    "RESULT_PROFILE_URI",
    "ROCRATE_CONTEXT",
    "ROOT_ID",
    "SIDECAR_SUFFIX",
    "ParentRecord",
    "Record",
    "RecordError",
    "ResultProduct",
    "Retrieval",
    "Selection",
    "build_record",
    "build_result_record",
    "day_of",
    "deterministic_record",
    "lasting_digest",
    "retrievals_from_selection",
    "source_files",
    "volatile_place",
    "with_volatile",
]

ROCRATE_CONTEXT = "https://w3id.org/ro/crate/1.2/context"
ROCRATE_SPEC = "https://w3id.org/ro/crate/1.2"
PROFILE_URI = "https://github.com/lassiterdc/hydro-fetch/profile"
RESULT_PROFILE_URI = "https://github.com/lassiterdc/hydro-fetch/result"
TERMS_URI = "https://github.com/lassiterdc/hydro-fetch/terms#"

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


def day_of(value: Any, label: str = "day") -> date:
    """Return the UTC day of a date, a timestamp or ISO text; a timestamp with no offset keeps its day."""
    if isinstance(value, datetime):
        return (value.astimezone(UTC) if value.utcoffset() is not None else value).date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            if len(value) == 10:
                return date.fromisoformat(value)
            stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise RecordError(f"{label}: {value!r} is not a day") from exc
        return (stamp.astimezone(UTC) if stamp.utcoffset() is not None else stamp).date()
    raise RecordError(f"{label}: {value!r} is not a day")


@dataclass(frozen=True)
class Retrieval:
    """One retrieved source file: what arrived, where from, and the facts that tie it to its source.

    `days` is the first and last UTC day the file holds and `area` is the text of the coverage
    listing. `mark` is the text the source gives with the file, or None when it has none.
    """

    uri: str
    retrieved_at: str
    byte_length: int
    sha256: str
    dataset: str
    name: str
    days: tuple[str, str]
    area: str
    mark: str | None

    def __post_init__(self) -> None:
        for label in ("dataset", "name", "area"):
            value = getattr(self, label)
            if not isinstance(value, str) or not value:
                raise RecordError(f"retrieval {label}: must be a non-empty text")
        if self.mark is not None and (not isinstance(self.mark, str) or not self.mark):
            raise RecordError(f"retrieval {self.name}: mark must be a text or None")
        days = self.days
        if isinstance(days, str | bytes) or not isinstance(days, Sequence) or len(days) != 2:
            raise RecordError(f"retrieval {self.name}: days must be a first and a last day")
        first, last = (day_of(day, f"retrieval {self.name}: day").isoformat() for day in days)
        if last < first:
            raise RecordError(f"retrieval {self.name}: its days end before they start")
        object.__setattr__(self, "days", (first, last))


@dataclass(frozen=True)
class Selection:
    """The content of one retrieval record as plain data, and the file names chosen in it."""

    record: Mapping[str, Any]
    files: Sequence[str] = ()


_RECORD_FACTS = ("schema", "kind", "archive", "unit", "claim", "files")
_FILE_FACTS = ("name", "address", "retrieved_at", "length", "sha256", "mark", "days", "area")


def _selection_parts(selection: Any) -> tuple[Any, Any]:
    if isinstance(selection, Selection):
        return selection.record, selection.files
    if isinstance(selection, Mapping):
        return selection.get("record"), selection.get("files", selection.get("names"))
    if isinstance(selection, tuple | list) and len(selection) == 2:
        record, names = selection
        return record, names
    raise RecordError(
        "a selection must be the content of one retrieval record and the file names chosen in it, "
        f"not {type(selection).__name__}"
    )


def _where_record(record: Any) -> str:
    if not isinstance(record, Mapping):
        return "retrieval record"
    return (
        f"retrieval record archive {record.get('archive')!r} unit {record.get('unit')!r} claim {record.get('claim')!r}"
    )


def _text_fact(entry: Mapping[str, Any], key: str, where: str, *, allow_none: bool = False) -> Any:
    if key not in entry:
        raise RecordError(f"{where}: missing fact {key!r}")
    value = entry[key]
    if value is None and allow_none:
        return None
    if not isinstance(value, str) or not value:
        raise RecordError(f"{where}: fact {key!r} must be a non-empty text, not {value!r}")
    return value


def _days_of(entry: Mapping[str, Any], name: str, where: str) -> tuple[str, str]:
    if "days" not in entry:
        raise RecordError(f"{where}: file {name!r}: missing fact 'days'")
    raw = entry["days"]
    if isinstance(raw, str | bytes) or not isinstance(raw, Sequence) or not raw:
        raise RecordError(f"{where}: file {name!r}: fact 'days' must be a non-empty list of day texts")
    if not all(isinstance(day, str) for day in raw):
        raise RecordError(f"{where}: file {name!r}: fact 'days' must hold day texts")
    parsed = sorted({day_of(day, f"{where}: file {name!r}: days") for day in raw})
    for earlier, later in zip(parsed, parsed[1:], strict=False):
        if (later - earlier).days != 1:
            raise RecordError(
                f"{where}: file {name!r}: its days have a gap between {earlier.isoformat()} and {later.isoformat()}"
            )
    return parsed[0].isoformat(), parsed[-1].isoformat()


def _retrieval_from_file(entry: Any, name: str, record: Mapping[str, Any], where: str) -> Retrieval:
    if not isinstance(entry, Mapping):
        raise RecordError(f"{where}: file {name!r}: must be an object")
    for key in _FILE_FACTS:
        if key not in entry:
            raise RecordError(f"{where}: file {name!r}: missing fact {key!r}")
    address = _text_fact(entry, "address", f"{where}: file {name!r}")
    retrieved_at = _text_fact(entry, "retrieved_at", f"{where}: file {name!r}")
    sha256 = _text_fact(entry, "sha256", f"{where}: file {name!r}")
    area = _text_fact(entry, "area", f"{where}: file {name!r}")
    mark = _text_fact(entry, "mark", f"{where}: file {name!r}", allow_none=True)
    length = entry["length"]
    if isinstance(length, bool) or not isinstance(length, int) or length < 0:
        raise RecordError(f"{where}: file {name!r}: fact 'length' must be an integer of at least 0, not {length!r}")
    days = _days_of(entry, name, where)
    dataset = record["archive"]
    try:
        return Retrieval(
            uri=address,
            retrieved_at=retrieved_at,
            byte_length=length,
            sha256=sha256,
            dataset=dataset,
            name=name,
            days=days,
            area=area,
            mark=mark,
        )
    except RecordError as exc:
        raise RecordError(f"{where}: file {name!r}: {exc}") from exc


def retrievals_from_selection(selection: Any) -> list[Retrieval]:
    """Turn the chosen files of one retrieval record, as plain data, into Retrievals.

    A selection is a :class:`Selection`, a mapping with ``record`` and ``files``, or a pair of
    the record and the chosen file names. Refuses an unknown form, a missing fact, a file name
    the record does not hold or holds twice, and days with a gap. Every refusal names the
    archive, unit and claim of the record and the file or fact.
    """
    record, names = _selection_parts(selection)
    where = _where_record(record)
    if not isinstance(record, Mapping):
        raise RecordError(f"{where}: must be the content of one retrieval record as an object")
    for key in _RECORD_FACTS:
        if key not in record:
            raise RecordError(f"{where}: missing fact {key!r}")
    schema = record["schema"]
    if isinstance(schema, bool) or schema != 1:
        raise RecordError(f"{where}: unknown form: schema {schema!r}")
    kind = record["kind"]
    if kind != "retrieval":
        raise RecordError(f"{where}: unknown form: kind {kind!r}")
    _text_fact(record, "archive", where)
    _text_fact(record, "unit", where)
    claim = record["claim"]
    if isinstance(claim, bool) or not isinstance(claim, int) or claim < 1:
        raise RecordError(f"{where}: fact 'claim' must be an integer of at least 1, not {claim!r}")
    entries = record["files"]
    if not isinstance(entries, list | tuple):
        raise RecordError(f"{where}: missing fact 'files'")
    if isinstance(names, str | bytes) or not isinstance(names, Sequence) or not names:
        raise RecordError(f"{where}: a selection names the files chosen in the record as a non-empty list")
    chosen: list[str] = []
    for name in names:
        if not isinstance(name, str) or not name:
            raise RecordError(f"{where}: a chosen file name must be a non-empty text, not {name!r}")
        if name in chosen:
            raise RecordError(f"{where}: file {name!r} is chosen twice")
        chosen.append(name)
    retrievals: list[Retrieval] = []
    for name in chosen:
        matches = [entry for entry in entries if isinstance(entry, Mapping) and entry.get("name") == name]
        if not matches:
            raise RecordError(f"{where}: holds no file named {name!r}")
        if len(matches) > 1:
            raise RecordError(f"{where}: holds a file named {name!r} twice")
        retrievals.append(_retrieval_from_file(matches[0], name, record, where))
    return retrievals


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
        """Whether the root entity states that the chain of records is complete."""
        root = self.root
        return root is not None and root.get("chain_complete") == "true"


@dataclass(frozen=True)
class Record:
    """A built record.

    `fields` holds the canonical JSON text of every deterministic field, as the artifact stores it.
    `document` is the in-band graph. `volatile` holds the values of volatile fields.
    """

    fields: Mapping[str, str]
    document: Mapping[str, Any]
    volatile: Mapping[str, Any] = field(default_factory=dict)

    def in_band(self) -> str:
        """Return the serialized record that is embedded in the artifact."""
        return canonical_json(self.document)

    def sidecar(self) -> str:
        """Return the serialized record of the sidecar, volatile facts included."""
        return canonical_json(with_volatile(self.document, self.volatile))


def volatile_place(name: str) -> tuple[str, str]:
    """Return the entity and the term under which a record states the volatile field `name`."""
    return VOLATILE_TERMS.get(name, (ACTION_ID, name))


def with_volatile(document: Mapping[str, Any], volatile: Mapping[str, Any]) -> dict[str, Any]:
    """Return `document` with the values of the volatile fields in its graph and terms.

    `document` is the in-band form of a record or a sidecar that already holds some of these
    facts, and `volatile` maps a field name to its value.
    """
    context, terms = document["@context"]
    added: dict[str, dict[str, Any]] = {}
    own: dict[str, str] = {}
    for name, value in volatile.items():
        entity_id, term = volatile_place(name)
        added.setdefault(entity_id, {})[term] = value
        if name not in VOLATILE_TERMS:
            own[name] = VOLATILE_PREFIX + name
    if own:
        terms = {**terms, VOLATILE_PREFIX.rstrip(":"): TERMS_URI + "volatile/", **own}
    graph = [{**entity, **added.get(entity["@id"], {})} for entity in document["@graph"]]
    return {"@context": [context, terms], "@graph": graph}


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


def deterministic_record(document: Mapping[str, Any]) -> dict[str, Any]:
    """Return a record document without the volatile facts of the run that wrote it."""
    terms, entities = _stripped(document)
    return {"@context": [ROCRATE_CONTEXT, terms], "@graph": [entities[key] for key in sorted(entities)]}


def lasting_digest(sidecar: Path) -> str:
    """The digest of the record in ``sidecar`` without the volatile facts of the run that wrote it.

    A run writes its end into the sidecars of its products after others may have read them, so the
    digest of the file does not tell whether the record still says the same about the product.
    """
    return hashlib.sha256(canonical_bytes(deterministic_record(json.loads(sidecar.read_bytes())))).hexdigest()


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
        "name": retrieval.name,
        "dataset": retrieval.dataset,
        "mark": retrieval.mark,
    }
    return _add(graph, {"@id": _digest_id("retrieval", entity), **entity})


def _parent_files(root: Mapping[str, Any]) -> list[tuple[str, tuple[str, str], str, str, str | None]]:
    """Return the source files a parent record states as dataset, days, area, name and mark."""
    text = root.get("source_files")
    if text is None:
        return []
    try:
        held = json.loads(text)
        return [
            (group["dataset"], tuple(group["days"]), group["area"], entry["name"], entry.get("mark"))
            for group in held
            for entry in group["files"]
        ]
    except (TypeError, ValueError, KeyError, AttributeError) as exc:
        raise RecordError(f"a parent record holds unreadable source files: {exc}") from exc


def source_files(retrievals: Sequence[Retrieval] = (), roots: Sequence[Mapping[str, Any]] = ()) -> list[dict[str, Any]]:
    """Return the source files of a record, grouped by dataset, days and area.

    The files are those of this write's retrievals and of the records of the parents. Groups
    share dataset, area and days and list each file by name and mark. The same file with two
    marks is kept twice, and the order in which files or parents are given changes nothing.
    """
    groups: dict[tuple[str, tuple[str, str], str], set[tuple[str, str | None]]] = {}
    for item in retrievals:
        groups.setdefault((item.dataset, item.days, item.area), set()).add((item.name, item.mark))
    for root in roots:
        if not root:
            continue
        for dataset, days, area, name, mark in _parent_files(root):
            groups.setdefault((dataset, days, area), set()).add((name, mark))
    return [
        {
            "dataset": dataset,
            "days": list(days),
            "area": area,
            "files": [
                {"name": name, "mark": mark}
                for name, mark in sorted(files, key=lambda pair: (pair[0], pair[1] is not None, pair[1] or ""))
            ],
        }
        for (dataset, days, area), files in sorted(groups.items())
    ]


def _software() -> dict[str, str]:
    """Return the entity that names this software; a record needs a known version."""
    if __version__ == "unknown":
        raise RecordError(
            "the version of hydro-fetch is unknown because it is not installed; "
            "install it, for example with `uv sync` or `pip install -e .` in the repository"
        )
    return {"@type": "SoftwareApplication", "name": "hydro-fetch", "softwareVersion": __version__}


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
    terms |= {name: f"hf:{name}" for name in ("retrievedAt", "parentDigestScope", "dataset", "mark")}

    graph: dict[str, dict[str, Any]] = {}
    input_ids = sorted(
        {
            _add_parent(graph, terms, item) if isinstance(item, ParentRecord) else _add_retrieval(graph, item)
            for item in inputs
        }
    )

    software = _software()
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

    document = {"@context": [ROCRATE_CONTEXT, terms], "@graph": [graph[key] for key in sorted(graph)]}
    return Record(fields=values, document=document, volatile=volatile)


@dataclass(frozen=True)
class ResultProduct:
    """One product a result read: its role, its files, its identity and the records of its files.

    `identity` holds the canonical JSON text of the product's `source_list` and `step_list`, or
    None when the product carries no record. `records` holds each distinct whole record of the
    product's files without the facts of its run, identical records once, in canonical order.
    `complete` says whether the history of every file of the product is complete.
    """

    role: str
    files: Sequence[tuple[str, str]]
    identity: Mapping[str, str] | None = None
    records: Sequence[Mapping[str, Any]] = ()
    complete: bool = False


def _products_text(products: Sequence[ResultProduct]) -> str:
    """Return the products of a result by role as canonical JSON text, independent of order."""
    by_role: dict[str, list[dict[str, Any]]] = {}
    for product in products:
        files = sorted((str(name), str(digest)) for name, digest in product.files)
        distinct = {canonical_json(record): record for record in product.records}
        entry = {
            "files": [{"name": name, "digest": digest} for name, digest in files],
            "identity": None
            if product.identity is None
            else {"source_list": product.identity["source_list"], "step_list": product.identity["step_list"]},
            "records": [distinct[key] for key in sorted(distinct)],
        }
        by_role.setdefault(str(product.role), []).append(entry)
    shaped: dict[str, list[dict[str, Any]]] = {}
    for role in sorted(by_role):
        shaped[role] = sorted(
            by_role[role],
            key=lambda entry: (
                [(file["name"], file["digest"]) for file in entry["files"]],
                canonical_json(entry["identity"]),
                canonical_json(entry["records"]),
            ),
        )
    return canonical_json(shaped)


def build_result_record(
    artifact_name: str,
    *,
    fields: Mapping[str, str],
    products: Sequence[ResultProduct],
    form: Any,
    volatile: Mapping[str, Any] | None = None,
    directory: bool = False,
) -> Record:
    """Build the record of the result `artifact_name` against the result form `form`.

    `fields` holds the canonical JSON text of the deterministic fields of the result; `products`
    are the products it read by role. `conforms_to`, `products` and `chain_complete`, which says
    whether the history of every product is complete, are stated here.
    """
    volatile = dict(volatile or {})
    declared = form.fields
    derived = (*DERIVED_FIELDS, "products")
    wrong = sorted(
        name
        for name in fields
        if name not in declared or declared[name].determinism != "deterministic" or name in derived
    )
    if wrong:
        raise RecordError(f"not a deterministic field a caller states: {', '.join(wrong)}")
    missing = [
        name
        for name in declared
        if declared[name].group == "core"
        and declared[name].determinism == "deterministic"
        and name not in fields
        and name not in derived
    ]
    if missing:
        raise RecordError(f"missing core field(s) {', '.join(missing)}")
    wrong = sorted(name for name in volatile if name not in declared or declared[name].determinism != "volatile")
    if wrong:
        raise RecordError(f"not a volatile field: {', '.join(wrong)}")

    profile_id = f"{RESULT_PROFILE_URI}/{form.version}"
    complete = all(product.complete for product in products)
    values = {
        **fields,
        "products": _products_text(products),
        "conforms_to": canonical_json(profile_id),
        "chain_complete": canonical_json(complete),
    }

    terms = {"hf": TERMS_URI}
    terms |= {name: f"hf:{name}" for name, entry in declared.items() if entry.determinism == "deterministic"}
    terms |= {name: f"hf:{name}" for name in ("parentDigestScope", "dataset", "mark")}

    graph: dict[str, dict[str, Any]] = {}
    software = _software()
    software_id = _add(graph, {"@id": _digest_id("software", software), **software})
    _add(
        graph,
        {
            "@id": profile_id,
            "@type": ["CreativeWork", "Profile"],
            "name": "hydro-fetch result form",
            "version": form.version,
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

    document = {"@context": [ROCRATE_CONTEXT, terms], "@graph": [graph[key] for key in sorted(graph)]}
    return Record(fields=values, document=document, volatile=volatile)
