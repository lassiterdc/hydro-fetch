"""The provenance record of one artifact, as an RO-Crate 1.2 graph built from plain data.

The record has two forms. The sidecar form holds everything. The in-band form, embedded in the
artifact, is the sidecar form without the volatile facts of the run that wrote it, so it is a
function of the inputs alone. The records of the parents are merged into the graph, which makes
the chain back to every retrieval readable from the last artifact.

A product retrieved from a source names each source file. A product made from products names them
by dataset, days and area with one checksum, and merges the inputs of each stage that are alike.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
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
    "day_checksums",
    "day_of",
    "day_runs",
    "deterministic_record",
    "files_checksum",
    "input_id",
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
# The product builder works the source files out from its inputs as well.
PRODUCT_DERIVED_FIELDS = (*DERIVED_FIELDS, "source_files")
# The facts of a single file: parents that agree in all others form one input entry. Each axis of
# the two spans is such a fact too.
_FILE_FIELDS = ("name", "sha256", "recordSha256", "softwareVersion", "code_identity", "config_identity", "lost_days")
_SPANS = ("requested_span", "retrieved_span")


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


def day_runs(days: Iterable[Any]) -> tuple[str, ...]:
    """Return the first and last day of each run of consecutive `days`, in order, as one flat tuple."""
    parsed = sorted({day_of(day) for day in days})
    if not parsed:
        raise RecordError("days: must name at least one day")
    ends = [parsed[0]]
    for earlier, later in zip(parsed, parsed[1:], strict=False):
        if (later - earlier).days != 1:
            ends += (earlier, later)
    ends.append(parsed[-1])
    return tuple(day.isoformat() for day in ends)


@dataclass(frozen=True)
class Retrieval:
    """One retrieved source file: what arrived, where from, and the facts that tie it to its source.

    `days` is the first and last UTC day the file holds, or for a file with days absent in between
    the first and last day of each run, and `area` is the text of the coverage listing. `mark` is
    the text the source gives with the file, or None when it has none.
    """

    uri: str
    retrieved_at: str
    byte_length: int
    sha256: str
    dataset: str
    name: str
    days: tuple[str, ...]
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
        if isinstance(days, str | bytes) or not isinstance(days, Sequence) or not days or len(days) % 2:
            raise RecordError(f"retrieval {self.name}: days must be a first and a last day of each run")
        parsed = [day_of(day, f"retrieval {self.name}: day") for day in days]
        for index in range(0, len(parsed), 2):
            if parsed[index + 1] < parsed[index]:
                raise RecordError(f"retrieval {self.name}: its days end before they start")
            if index and parsed[index] - parsed[index - 1] <= timedelta(days=1):
                raise RecordError(f"retrieval {self.name}: its runs of days touch or are out of order")
        object.__setattr__(self, "days", tuple(day.isoformat() for day in parsed))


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


def _days_of(entry: Mapping[str, Any], name: str, where: str) -> tuple[str, ...]:
    if "days" not in entry:
        raise RecordError(f"{where}: file {name!r}: missing fact 'days'")
    raw = entry["days"]
    if isinstance(raw, str | bytes) or not isinstance(raw, Sequence) or not raw:
        raise RecordError(f"{where}: file {name!r}: fact 'days' must be a non-empty list of day texts")
    if not all(isinstance(day, str) for day in raw):
        raise RecordError(f"{where}: file {name!r}: fact 'days' must hold day texts")
    return day_runs(day_of(day, f"{where}: file {name!r}: days") for day in raw)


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
    the record and the chosen file names. Refuses an unknown form, a missing fact and a file name
    the record does not hold or holds twice. Every refusal names the archive, unit and claim of
    the record and the file or fact.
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
    """One parent artifact: its payload digest and its record, or None when it carries none.

    `record_sha256` is stated once the record has been reduced, which drops what it was read from.
    """

    path: Path
    digest: str
    document: Mapping[str, Any] | None = None
    record_sha256: str | None = None

    def reduced(self) -> ParentRecord:
        """Return the parent with only what a record made from it needs, and the digest of its record.

        The retrieval entries are dropped and the source files take the short form.
        """
        if self.document is None or self.record_sha256 is not None:
            return self
        graph = []
        for entity in self.document["@graph"]:
            identifier = entity["@id"]
            if identifier.startswith("#retrieval-"):
                continue
            if identifier == ACTION_ID and "object" in entity:
                kept = [ref for ref in entity["object"] if not ref["@id"].startswith("#retrieval-")]
                entity = {**entity, "object": kept}
            elif identifier == ROOT_ID and "source_files" in entity:
                held = day_checksums(_parent_groups(entity))
                entity = {**entity, "source_files": canonical_json(_checksum_groups(held))}
            graph.append(entity)
        document = {**self.document, "@graph": graph}
        return replace(self, document=document, record_sha256=_record_digest(self.document))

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


def _record_digest(document: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_bytes(deterministic_record(document))).hexdigest()


def lasting_digest(sidecar: Path) -> str:
    """The digest of the record in ``sidecar`` without the volatile facts of the run that wrote it.

    A run writes its end into the sidecars of its products after others may have read them, so the
    digest of the file does not tell whether the record still says the same about the product.
    """
    return _record_digest(json.loads(sidecar.read_bytes()))


@dataclass
class _Stage:
    """One input entry in the making: the facts all its files share and the facts of each file."""

    shared: Mapping[str, Any]
    earlier: tuple[str, ...]  # keys of the entries of the stage before
    files: dict[str, Mapping[str, Any]] = field(default_factory=dict)


def _add_file(
    stages: dict[str, _Stage], shared: Mapping[str, Any], earlier: Iterable[str], facts: Mapping[str, Any]
) -> str:
    """Put one file into the entry of equal shared facts and equal earlier entries; return its key."""
    before = tuple(sorted(set(earlier)))
    key = canonical_json([shared, list(before)])
    stage = stages.setdefault(key, _Stage(shared, before))
    stage.files[canonical_json(facts)] = facts
    return key


def _split(entity: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return the shared facts of an input entry and the facts of a single file, span axes apart."""
    shared: dict[str, Any] = {}
    facts: dict[str, Any] = {}
    for name, value in entity.items():
        if name in _FILE_FIELDS:
            facts[name] = value
            continue
        if name in _SPANS:
            axes = json.loads(value)
            if isinstance(axes, Mapping) and axes:
                facts.update((f"{name}.{axis}", bounds) for axis, bounds in axes.items())
                continue
        shared[name] = value
    return shared, facts


def _collect(
    stages: dict[str, _Stage], graph: dict[str, dict[str, Any]], terms: dict[str, str], parent: ParentRecord
) -> str:
    """Collect a parent and every earlier stage its record names; return the key of its entry."""
    name = Path(parent.path).name
    entity = {"@type": "CreativeWork", "name": name, "sha256": parent.digest, "parentDigestScope": DIGEST_SCOPE}
    if parent.document is None:
        entity |= {
            "identifier": str(parent.path),
            "description": "No record was found for this input, so the chain is incomplete here.",
            "chain_complete": "false",
        }
        # Its path stands in the entry itself, so it is merged with no other parent.
        return _add_file(stages, entity, (), {})

    parent_terms, entities = _stripped(parent.document)
    if ROOT_ID not in entities:
        raise RecordError(f"{parent.path}: its record has no root entity")
    terms.update(parent_terms)
    root = entities[ROOT_ID]
    action = entities.get(ACTION_ID, {})
    seen: dict[str, list[str]] = {}

    def earlier_keys(identifier: str) -> list[str]:
        """Return the keys of the files of one entry of the parent's record."""
        if identifier not in seen:
            entry = {key: value for key, value in entities[identifier].items() if key != "@id"}
            before = [key for ref in entry.pop("isBasedOn", ()) for key in earlier_keys(ref["@id"])]
            if "identifier" in entry:
                seen[identifier] = [_add_file(stages, entry, before, {})]
            elif "inputFiles" in entry:
                table = json.loads(entry.pop("inputFiles"))
                count = len(table["name"])
                del entry["name"]
                shared, equal = _split(entry)
                seen[identifier] = [
                    _add_file(
                        stages,
                        shared,
                        before,
                        equal | {key: values[index] for key, values in table.items() if values[index] is not None},
                    )
                    for index in range(count)
                ]
            else:
                shared, facts = _split(entry)
                seen[identifier] = [_add_file(stages, shared, before, facts)]
        return seen[identifier]

    try:
        before = [
            key
            for ref in action.get("object", ())
            if ref["@id"].startswith("#input-")
            for key in earlier_keys(ref["@id"])
        ]
        software = entities.get(action.get("instrument", {}).get("@id"), {})
        entity["recordSha256"] = parent.record_sha256
        if "softwareVersion" in software:
            entity["softwareVersion"] = software["softwareVersion"]
        entity |= {
            key: value
            for key, value in root.items()
            if (key in parent_terms or key == "conformsTo") and key != "source_files"
        }
        shared, facts = _split(entity)
    except (TypeError, ValueError, KeyError, AttributeError, IndexError) as exc:
        raise RecordError(f"{parent.path}: its record holds unreadable inputs: {exc!r}") from exc

    # The parent's own descriptor, data entity and licence describe its crate, and its action,
    # software and retrievals how it was written; none of them is repeated here.
    left_out = {ROOT_ID, DESCRIPTOR_ID, LICENSE_ID, ACTION_ID, *(ref["@id"] for ref in root.get("hasPart", ()))}
    for identifier, other in entities.items():
        if identifier not in left_out and not identifier.startswith(("#input-", "#retrieval-", "#software-")):
            _add(graph, other)
    return _add_file(stages, shared, before, facts)


def _entry(stage: _Stage, earlier: Sequence[str]) -> dict[str, Any]:
    """Return the input entry of `stage` without its id; `earlier` holds the ids of the stage before."""
    files = sorted(
        stage.files.values(),
        key=lambda facts: (
            facts.get("name", ""),
            facts.get("sha256", ""),
            facts.get("recordSha256", ""),
            canonical_json(facts),
        ),
    )
    entity = dict(stage.shared)
    names = sorted({name for facts in files for name in facts})
    equal = {
        name: files[0].get(name) for name in names if len({canonical_json(facts.get(name)) for facts in files}) == 1
    }
    differing = [name for name in names if name not in equal]
    if differing and "name" in equal:
        differing.append("name")
        del equal["name"]
    spans: dict[str, dict[str, Any]] = {}
    for name, value in equal.items():
        span, dot, axis = name.partition(".")
        if dot:
            spans.setdefault(span, {})[axis] = value
        else:
            entity[name] = value
    entity |= {span: canonical_json(axes) for span, axes in spans.items()}
    if differing:
        entity["name"] = str(len(files))
        entity["inputFiles"] = canonical_json({name: [facts.get(name) for facts in files] for name in differing})
    if earlier:
        entity["isBasedOn"] = [_ref(identifier) for identifier in earlier]
    return entity


def _add_parents(graph: dict[str, dict[str, Any]], terms: dict[str, str], parents: Sequence[ParentRecord]) -> list[str]:
    """Add the input entries of the parents and of every earlier stage; return each parent's entry id."""
    stages: dict[str, _Stage] = {}
    direct = [_collect(stages, graph, terms, parent.reduced()) for parent in parents]
    ids: dict[str, str] = {}

    def write(key: str) -> str:
        if key not in ids:
            stage = stages[key]
            entity = _entry(stage, sorted({write(item) for item in stage.earlier}))
            ids[key] = _add(graph, {"@id": _digest_id("input", entity), **entity})
        return ids[key]

    for key in stages:
        write(key)
    return [ids[key] for key in direct]


def input_id(parent: ParentRecord) -> str:
    """Return the id of the input entry of a product made from `parent` alone."""
    return _add_parents({}, {}, [parent])[0]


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


def files_checksum(pairs: Iterable[tuple[str, str | None]]) -> str:
    """Return the one checksum of the files of a day from the name and mark of each, each pair once."""
    ordered = sorted(set(pairs), key=lambda pair: (pair[0], pair[1] is not None, pair[1] or ""))
    return hashlib.sha256(canonical_bytes([list(pair) for pair in ordered])).hexdigest()


_DayKey = tuple[str, tuple[str, ...], str]  # dataset, days, area


def day_checksums(groups: Sequence[Mapping[str, Any]]) -> dict[_DayKey, set[str]]:
    """Return the checksums that the source files of a record state, by dataset, days and area.

    Both forms of the list are read: groups that name their files, and groups that state the
    checksum of each day.
    """
    held: dict[_DayKey, set[str]] = {}
    named: dict[_DayKey, list[tuple[str, str | None]]] = {}
    try:
        for group in groups:
            dataset, area = group["dataset"], group["area"]
            if "checksums" in group:
                for days, checksum in group["checksums"]:
                    held.setdefault((dataset, tuple(days), area), set()).add(checksum)
            else:
                named.setdefault((dataset, tuple(group["days"]), area), []).extend(
                    (entry["name"], entry["mark"]) for entry in group["files"]
                )
        for key, pairs in named.items():
            held.setdefault(key, set()).add(files_checksum(pairs))
    except (TypeError, ValueError, KeyError, AttributeError) as exc:
        raise RecordError(f"unreadable source files: {exc!r}") from exc
    return held


def _parent_groups(root: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Return the source files a parent record states, in either form."""
    text = root.get("source_files")
    if text is None:
        return []
    try:
        return json.loads(text)
    except (TypeError, ValueError) as exc:
        raise RecordError(f"a parent record holds unreadable source files: {exc}") from exc


def _checksum_groups(held: Mapping[_DayKey, set[str]]) -> list[dict[str, Any]]:
    """Return the short form of the source files, dataset and area stated once for all their days."""
    groups: dict[tuple[str, str], list[list[Any]]] = {}
    for (dataset, days, area), checksums in sorted(held.items()):
        groups.setdefault((dataset, area), []).extend([list(days), checksum] for checksum in sorted(checksums))
    return [
        {"dataset": dataset, "area": area, "checksums": values} for (dataset, area), values in sorted(groups.items())
    ]


def source_files(inputs: Sequence[ParentRecord | Retrieval]) -> list[dict[str, Any]]:
    """Return the source files of a record made from `inputs`.

    From retrievals alone each file is listed by name and mark, grouped by dataset, days and
    area; the same file with two marks is kept twice. With a parent among the inputs, the files
    are stated by dataset and area with one checksum for each day, and parents that state
    different checksums for a day leave both. The order of the inputs changes nothing.
    """
    files: dict[_DayKey, set[tuple[str, str | None]]] = {}
    parents: list[ParentRecord] = []
    for item in inputs:
        if isinstance(item, ParentRecord):
            parents.append(item)
        else:
            files.setdefault((item.dataset, item.days, item.area), set()).add((item.name, item.mark))
    if parents:
        held = {key: {files_checksum(pairs)} for key, pairs in files.items()}
        for parent in parents:
            for key, checksums in day_checksums(_parent_groups(parent.root or {})).items():
                held.setdefault(key, set()).update(checksums)
        return _checksum_groups(held)
    return [
        {
            "dataset": dataset,
            "days": list(days),
            "area": area,
            "files": [
                {"name": name, "mark": mark}
                for name, mark in sorted(pairs, key=lambda pair: (pair[0], pair[1] is not None, pair[1] or ""))
            ],
        }
        for (dataset, days, area), pairs in sorted(files.items())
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
    except `conforms_to`, `chain_complete` and `source_files`, which are stated here and refused
    from a caller. `inputs` are the parents or
    the retrievals the artifact was made from. `volatile` holds the values of volatile fields.
    `directory` marks an artifact that is a directory store.
    """
    profile = profile or load_profile()
    volatile = dict(volatile or {})
    declared = profile.fields

    wrong = sorted(
        name
        for name in fields
        if name not in declared or declared[name].determinism != "deterministic" or name in PRODUCT_DERIVED_FIELDS
    )
    if wrong:
        raise RecordError(f"not a deterministic field a caller states: {', '.join(wrong)}")
    missing = [name for name in profile.fields_in("core") if name not in fields and name not in PRODUCT_DERIVED_FIELDS]
    if missing:
        raise RecordError(f"missing core field(s) {', '.join(missing)}")
    wrong = sorted(name for name in volatile if name not in declared or declared[name].determinism != "volatile")
    if wrong:
        raise RecordError(f"not a volatile field: {', '.join(wrong)}")
    if not inputs:
        raise RecordError("a record names at least one input, or its chain simply ends")

    profile_id = f"{PROFILE_URI}/{profile.version}"
    inputs = [item.reduced() if isinstance(item, ParentRecord) else item for item in inputs]
    parents = [item for item in inputs if isinstance(item, ParentRecord)]
    complete = all(item.chain_complete for item in parents)
    values = {
        **fields,
        "source_files": canonical_json(source_files(inputs)),
        "conforms_to": canonical_json(profile_id),
        "chain_complete": canonical_json(complete),
    }

    terms = {"hf": TERMS_URI}
    terms |= {name: f"hf:{name}" for name, entry in declared.items() if entry.determinism == "deterministic"}
    terms |= {name: f"hf:{name}" for name in ("retrievedAt", "parentDigestScope", "dataset", "mark")}
    terms |= {name: f"hf:{name}" for name in ("inputFiles", "recordSha256")}

    graph: dict[str, dict[str, Any]] = {}
    input_ids = sorted(
        {
            *_add_parents(graph, terms, parents),
            *(_add_retrieval(graph, item) for item in inputs if isinstance(item, Retrieval)),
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
