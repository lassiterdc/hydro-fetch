#!/usr/bin/env python3
"""Check that a change of the package states whether the computed values changed.

`value_statements.yaml` at the root of the repository holds a log for the shared code and a
log for each supported option of the registry. An entry holds the digest of the owner's
inputs, the label of the values, whether the change gives `new` values or the `same` values as
the entry before it, and the reason. A log is only added to. An option that is removed from
the registry gets a last entry `removed` and keeps its log.

The check refuses when:

- the digest of an owner is not that of its last entry, naming the owner;
- an entry says `same` with another label than the entry before it, or `new` with a label
  already used in that log;
- the last entry of a present owner names another label than the registry states;
- an option that is not supported still ends in an entry other than `removed`;
- the accepted log is not the beginning of the proposed one;
- a runtime dependency of `pyproject.toml` is in neither `shared.libraries` nor `not_numerical`;
- a module named in `computes_no_value` is imported by an option or by `emit.py`;
- an option's code imports by a name computed at run time and `computed_imports` does not name
  what it reaches. The name `profile.yaml:formats` there stands for the module of every writer
  and reader the profile states, so a new format is an input without being named.

The accepted state is the statement file at one commit. The caller passes it with `--base`:
the base commit of a pull request, the commit before a push to `develop` or `main`, the common
ancestor with `develop` for a push to another branch, or the last earlier release tag for a
release. Without `--base` only the proposed state is checked.

The statement file may be absent at the accepted commit only when `options.yaml` at that commit
has no `shared` entry. That is the first run, and only the proposed state is checked. An
accepted commit with `shared` and without the file is refused with status 2, and so is any
other state that cannot be read.

Owners are `shared` for the code all products share and `<decision>.<option>` for one
supported option. An option's inputs are its registry entry without `value_version` and
`known_issues`, its implementation module, and every package module that module imports,
unless `emit.py` reaches that module too. The `text` of an entry is no input: it says what the
entry is. The shared inputs are `profile.yaml`, `result.yaml`, the
`shared.libraries`, `units` and `datasets` of `options.yaml` as parsed data, and every package
file that belongs to no option and is not named in `computes_no_value`.

Status 0 means clean, 1 refused, 2 unreadable. Every refusal names its reason in words.

`--restate OWNER --change new|same|removed --reason TEXT` appends an entry with the current
digest of OWNER's inputs, so nobody types a digest. It needs only Python and PyYAML.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

DEFAULT_ROOT = Path(__file__).resolve().parent.parent
PACKAGE_REL = Path("src/hydro_fetch")
REGISTRY_REL = PACKAGE_REL / "product" / "options.yaml"
PROFILE_REL = PACKAGE_REL / "product" / "profile.yaml"
RESULT_REL = PACKAGE_REL / "product" / "result.yaml"
STATEMENTS_REL = Path("value_statements.yaml")
PYPROJECT_REL = Path("pyproject.toml")
SHARED_OWNER = "shared"
# In `computed_imports`: the modules of every writer and reader under `formats` of the profile.
PROFILE_FORMATS = "profile.yaml:formats"
CHANGES = ("new", "same", "removed")
STATEMENT_KEYS = ("not_numerical", "computes_no_value", "computed_imports", "shared", "options")
REGISTRY_REL_TEXT = REGISTRY_REL.as_posix()
PROFILE_REL_TEXT = PROFILE_REL.as_posix()
RESULT_REL_TEXT = RESULT_REL.as_posix()

HEADER = """# Statements of the values this package computes.
#
# One log for the shared code under `shared`, and one log for each supported option under
# `options`, keyed `<decision>.<option>`. An entry holds the digest of the owner's inputs, the
# label of the values, whether the change gives `new` values or the `same` values as the entry
# before it, and the reason. A log is only added to; an option that is removed keeps its log
# and ends with an entry `removed`.
#
# `not_numerical` lists runtime dependencies that compute no stored value. `computes_no_value`
# lists paths of the package that compute no stored value, each with its reason; an option or
# `emit.py` that imports one is refused. `computed_imports` names, for an option whose code
# imports by a name computed at run time, the modules that import reaches; there
# `profile.yaml:formats` stands for the module of every writer and reader the profile states.
#
# Write an entry with `python scripts/check_value_versions.py --restate OWNER --change
# new|same|removed --reason TEXT` so nobody types a digest.
"""


class UnreadableError(Exception):
    """A file, a revision or a statement state cannot be read."""


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=False)
    except OSError as exc:
        raise UnreadableError(f"git cannot run in {repo}: {exc}") from exc


def _decode(data: bytes, label: str) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise UnreadableError(f"{label}: is not valid UTF-8: {exc}") from exc


def _load_yaml_text(text: str, label: str) -> Any:
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise UnreadableError(f"{label}: invalid YAML: {exc}") from exc


def _read_yaml(path: Path, label: str) -> Any:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise UnreadableError(f"{label}: cannot read: {exc}") from exc
    return _load_yaml_text(text, label)


def _read_at_commit(repo: Path, rev: str, relative: str) -> str | None:
    """Return the text of `relative` at `rev`, or None when that commit has no such file."""
    resolved = _git(repo, "rev-parse", "--verify", f"{rev}^{{commit}}")
    if resolved.returncode != 0:
        detail = _decode(resolved.stderr, "git").strip()
        raise UnreadableError(f"the accepted state {rev!r} cannot be read: {detail}")
    present = _git(repo, "cat-file", "-e", f"{rev}:{relative}")
    if present.returncode != 0:
        return None
    shown = _git(repo, "show", f"{rev}:{relative}")
    if shown.returncode != 0:
        detail = _decode(shown.stderr, "git").strip()
        raise UnreadableError(f"{rev}:{relative} cannot be read: {detail}")
    return _decode(shown.stdout, f"{rev}:{relative}")


def registry_options(registry: Any) -> dict[str, dict[str, Any]]:
    """Return the option entries of the registry keyed `<decision>.<option>`."""
    if not isinstance(registry, dict):
        raise UnreadableError("options.yaml: expected a mapping")
    decisions = registry.get("decisions")
    if decisions is None:
        return {}
    if not isinstance(decisions, dict):
        raise UnreadableError("options.yaml: decisions must be a mapping")
    options: dict[str, dict[str, Any]] = {}
    for decision_name, decision in decisions.items():
        if not isinstance(decision, dict):
            raise UnreadableError(f"options.yaml: decisions.{decision_name} must be a mapping")
        entries = decision.get("options")
        if entries is None:
            continue
        if not isinstance(entries, dict):
            raise UnreadableError(f"options.yaml: decisions.{decision_name}.options must be a mapping")
        for option_name, entry in entries.items():
            if not isinstance(entry, dict):
                raise UnreadableError(
                    f"options.yaml: decisions.{decision_name}.options.{option_name} must be a mapping"
                )
            options[f"{decision_name}.{option_name}"] = entry
    return options


def _shared_entry(registry: Any) -> dict[str, Any] | None:
    if not isinstance(registry, dict):
        raise UnreadableError("options.yaml: expected a mapping")
    shared = registry.get("shared")
    if shared is None:
        return None
    if not isinstance(shared, dict):
        raise UnreadableError("options.yaml: shared must be a mapping")
    return shared


@dataclass
class Statements:
    """The parsed statement file."""

    not_numerical: list[str]
    computes_no_value: list[tuple[str, str]]
    computed_imports: dict[str, list[str]]
    shared: list[Any] | None
    options: dict[str, list[Any]]


def parse_statements(raw: Any, label: str = "value_statements.yaml") -> tuple[Statements, list[str]]:
    """Parse the statement document, returning the parsed form and any structural refusals."""
    if not isinstance(raw, dict):
        raise UnreadableError(f"{label}: expected a mapping")
    refusals: list[str] = []
    for key in raw:
        if key not in STATEMENT_KEYS:
            refusals.append(f"{label}: unknown key {key!r}")
    raw_not_numerical = raw.get("not_numerical", [])
    not_numerical: list[str] = []
    if isinstance(raw_not_numerical, list):
        for item in raw_not_numerical:
            if isinstance(item, str) and item.strip():
                not_numerical.append(item)
            else:
                refusals.append(f"{label}: not_numerical entry {item!r} is not a dependency name")
    else:
        refusals.append(f"{label}: not_numerical must be a list")
    raw_excluded = raw.get("computes_no_value", [])
    excluded: list[tuple[str, str]] = []
    if isinstance(raw_excluded, list):
        for item in raw_excluded:
            if not isinstance(item, dict):
                refusals.append(f"{label}: computes_no_value entry {item!r} must be a mapping")
                continue
            extra = [key for key in item if key not in ("path", "reason")]
            if extra:
                refusals.append(f"{label}: computes_no_value entry has unknown key(s) {', '.join(sorted(extra))}")
            path = item.get("path")
            reason = item.get("reason")
            if not isinstance(path, str) or not path.strip():
                refusals.append(f"{label}: computes_no_value entry has no path")
                continue
            if not isinstance(reason, str) or not reason.strip():
                refusals.append(f"{label}: computes_no_value {path!r} has no reason")
                continue
            excluded.append((path, reason))
    else:
        refusals.append(f"{label}: computes_no_value must be a list")
    raw_computed = raw.get("computed_imports", {})
    computed: dict[str, list[str]] = {}
    if isinstance(raw_computed, dict):
        for owner, names in raw_computed.items():
            if not isinstance(owner, str) or not owner:
                refusals.append(f"{label}: computed_imports owner {owner!r} is not a name")
                continue
            if not isinstance(names, list) or not all(isinstance(n, str) and n.strip() for n in names):
                refusals.append(f"{label}: computed_imports.{owner} must be a list of module names")
                continue
            computed[owner] = list(names)
    else:
        refusals.append(f"{label}: computed_imports must be a mapping")
    shared = raw.get("shared")
    if shared is not None and not isinstance(shared, list):
        refusals.append(f"{label}: shared must be a list of log entries")
        shared = None
    raw_options = raw.get("options", {})
    options: dict[str, list[Any]] = {}
    if isinstance(raw_options, dict):
        for owner, log in raw_options.items():
            if not isinstance(owner, str) or not owner:
                refusals.append(f"{label}: options key {owner!r} is not a name")
                continue
            if not isinstance(log, list):
                refusals.append(f"{label}: options.{owner} must be a list of log entries")
                continue
            options[owner] = log
    else:
        refusals.append(f"{label}: options must be a mapping")
    return Statements(not_numerical, excluded, computed, shared, options), refusals


def _normalize_dependency(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _dependency_name(requirement: str) -> str:
    match = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", requirement)
    if match is None:
        return requirement.strip()
    return _normalize_dependency(match.group(1))


def read_runtime_dependencies(root: Path) -> list[str]:
    """Return the runtime dependency names of `pyproject.toml`."""
    path = root / PYPROJECT_REL
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise UnreadableError(f"pyproject.toml: cannot read: {exc}") from exc
    project = data.get("project")
    if not isinstance(project, dict):
        raise UnreadableError("pyproject.toml: expected a project table")
    dependencies = project.get("dependencies", [])
    if not isinstance(dependencies, list):
        raise UnreadableError("pyproject.toml: project.dependencies must be a list")
    return [str(item) for item in dependencies]


def _call_name(func: ast.AST) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _module_package(module: str, is_package: bool, level: int) -> str:
    parts = module.split(".") if module else []
    if not is_package and parts:
        parts = parts[:-1]
    for _ in range(level - 1):
        if parts:
            parts.pop()
    return ".".join(parts)


def _imports_from(tree: ast.AST, module: str, is_package: bool) -> tuple[set[str], list[int]]:
    names: set[str] = set()
    computed: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = _module_package(module, is_package, node.level)
                target = f"{base}.{node.module}" if node.module else base
            else:
                target = node.module or ""
            if target:
                names.add(target)
                for alias in node.names:
                    if alias.name != "*":
                        names.add(f"{target}.{alias.name}")
        elif isinstance(node, ast.Call) and _call_name(node.func) in ("import_module", "__import__"):
            first = node.args[0] if node.args else None
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                names.add(first.value)
            else:
                computed.append(node.lineno)
    return names, computed


def _resolve_module(name: str, modules: dict[str, str]) -> str | None:
    parts = name.split(".")
    while parts:
        candidate = ".".join(parts)
        if candidate in modules:
            return candidate
        parts.pop()
    return None


def _closure(seeds: set[str], edges: dict[str, set[str]], modules: dict[str, str]) -> set[str]:
    seen: set[str] = set()
    stack = [seed for seed in seeds if seed in modules]
    while stack:
        name = stack.pop()
        if name in seen:
            continue
        seen.add(name)
        parts = name.split(".")
        for index in range(1, len(parts)):
            ancestor = ".".join(parts[:index])
            if ancestor in modules and ancestor not in seen:
                stack.append(ancestor)
        for dependency in edges.get(name, ()):
            if dependency in modules and dependency not in seen:
                stack.append(dependency)
    return seen


@dataclass
class PackageInputs:
    """The owners, their input files and the structural refusals of the package."""

    root: Path
    option_files: dict[str, list[str]]
    shared_files: list[str]
    refusals: list[str]


def _normalize_relative(text: str) -> str | None:
    path = Path(text)
    if path.is_absolute():
        return None
    parts = [part for part in path.parts if part not in ("", ".")]
    if any(part == ".." for part in parts):
        return None
    return "/".join(parts)


def _is_excluded(relative: str, excluded: list[str]) -> bool:
    return any(relative == entry or relative.startswith(entry + "/") for entry in excluded)


def _format_modules(profile: Any) -> list[str]:
    """Return the module of every writer and reader the profile's formats state."""
    try:
        paths = [entry[key] for entry in profile["formats"].values() for key in ("writer", "reader")]
        return sorted({path.split(":", 1)[0] for path in paths})
    except (AttributeError, KeyError, TypeError) as exc:
        raise UnreadableError(f"profile.yaml: formats state no writer and reader: {exc!r}") from exc


def scan_package(root: Path, registry: Any, profile: Any, statements: Statements) -> PackageInputs:
    """Collect the input files of each owner and every structural refusal."""
    package_dir = root / PACKAGE_REL
    refusals: list[str] = []
    if not package_dir.is_dir():
        raise UnreadableError(f"{PACKAGE_REL}: is not a directory")
    files: list[str] = []
    rel_module: dict[str, str] = {}
    module_rel: dict[str, str] = {}
    parsed: dict[str, ast.AST] = {}
    for path in sorted(package_dir.rglob("*")):
        if not path.is_file():
            continue
        relative_to_package = path.relative_to(package_dir)
        if "__pycache__" in relative_to_package.parts or path.name.endswith(".pyc"):
            continue
        relative = path.relative_to(root).as_posix()
        files.append(relative)
        if path.suffix != ".py":
            continue
        parts = list(relative_to_package.with_suffix("").parts)
        is_package = parts[-1] == "__init__"
        if is_package:
            parts = parts[:-1]
        module = ".".join(["hydro_fetch", *parts])
        rel_module[relative] = module
        module_rel[module] = relative
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise UnreadableError(f"{relative}: cannot read: {exc}") from exc
        try:
            parsed[module] = ast.parse(text, filename=relative)
        except SyntaxError as exc:
            raise UnreadableError(f"{relative}: cannot be parsed: {exc}") from exc

    edges: dict[str, set[str]] = {}
    computed_lines: dict[str, list[int]] = {}
    for module, tree in parsed.items():
        is_package = module_rel[module].endswith("__init__.py")
        names, computed = _imports_from(tree, module, is_package)
        resolved = {hit for name in names if (hit := _resolve_module(name, module_rel)) is not None}
        resolved.discard(module)
        edges[module] = resolved
        if computed:
            computed_lines[module] = computed

    emit_name = "hydro_fetch.product.emit"
    emit_closure = _closure({emit_name} if emit_name in module_rel else set(), edges, module_rel)

    options = registry_options(registry)
    supported = {owner: entry for owner, entry in options.items() if entry.get("state") == "supported"}
    for owner in statements.computed_imports:
        if owner not in supported:
            refusals.append(f"computed_imports names {owner!r}, which is not a supported option")

    raw_closures: dict[str, set[str]] = {}
    for owner, entry in sorted(supported.items()):
        implementation = entry.get("implementation")
        if not isinstance(implementation, str) or ":" not in implementation:
            refusals.append(f"{owner}: implementation {implementation!r} is not module:function")
            raw_closures[owner] = set()
            continue
        module = implementation.split(":", 1)[0]
        if module not in module_rel:
            refusals.append(f"{owner}: implementation module {module!r} is not a package module")
            raw_closures[owner] = set()
            continue
        seeds = {module}
        named = list(statements.computed_imports.get(owner, []))
        if PROFILE_FORMATS in named:
            named.remove(PROFILE_FORMATS)
            named.extend(_format_modules(profile))
        for name in named:
            if name not in module_rel:
                refusals.append(f"{owner}: computed_imports names {name!r}, which is not a package module")
                continue
            seeds.add(name)
        raw_closures[owner] = _closure(seeds, edges, module_rel)

    for owner, closure in sorted(raw_closures.items()):
        owned_probe = closure - emit_closure
        if statements.computed_imports.get(owner):
            continue
        flagged = sorted(module_rel[module] for module in owned_probe if computed_lines.get(module))
        for relative in flagged:
            refusals.append(
                f"{owner}: {relative} imports by a name computed at run time; name what it reaches in computed_imports"
            )

    excluded_paths: list[str] = []
    for path_text, _ in statements.computes_no_value:
        normalized = _normalize_relative(path_text)
        if normalized is None:
            refusals.append(f"computes_no_value {path_text!r} is not a relative path inside the repository")
            continue
        if not (root / normalized).exists():
            refusals.append(f"computes_no_value {path_text!r} does not exist")
            continue
        excluded_paths.append(normalized)

    for path_text in excluded_paths:
        for relative in files:
            if not _is_excluded(relative, [path_text]):
                continue
            module = rel_module.get(relative)
            if module is None:
                continue
            if module in emit_closure:
                refusals.append(f"computes_no_value names {relative}, which emit.py imports")
            importers = sorted(owner for owner, closure in raw_closures.items() if module in closure)
            for owner in importers:
                refusals.append(f"computes_no_value names {relative}, which option {owner} imports")

    excluded_files = {relative for relative in files if _is_excluded(relative, excluded_paths)}
    option_files: dict[str, list[str]] = {}
    owned_by_option: set[str] = set()
    for owner, closure in sorted(raw_closures.items()):
        owned = {
            module_rel[module]
            for module in (closure - emit_closure)
            if module in module_rel and module_rel[module] not in excluded_files
        }
        option_files[owner] = sorted(owned)
        owned_by_option |= owned

    shared_files = sorted(
        relative
        for relative in files
        if relative not in owned_by_option
        and relative not in excluded_files
        and relative not in (REGISTRY_REL_TEXT, PROFILE_REL_TEXT, RESULT_REL_TEXT)
    )
    return PackageInputs(root=root, option_files=option_files, shared_files=shared_files, refusals=refusals)


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def _digest(parts: list[dict[str, Any]]) -> str:
    hasher = hashlib.sha256()
    for part in parts:
        hasher.update(_canonical(part).encode("utf-8"))
        hasher.update(b"\n")
    return hasher.hexdigest()


def _file_part(root: Path, relative: str) -> dict[str, Any]:
    try:
        data = (root / relative).read_bytes()
    except OSError as exc:
        raise UnreadableError(f"{relative}: cannot read: {exc}") from exc
    return {"kind": "file", "path": relative, "sha256": hashlib.sha256(data).hexdigest()}


def _without_text(entry: Any) -> Any:
    """Return an entry without its `text`, which says what it is and computes no value."""
    return {key: value for key, value in entry.items() if key != "text"} if isinstance(entry, dict) else entry


def _entries_without_text(entries: Any) -> Any:
    """Apply `_without_text` to each entry of a mapping of named entries."""
    if not isinstance(entries, dict):
        return entries
    return {name: _without_text(entry) for name, entry in entries.items()}


def _form_without_text(form: Any) -> Any:
    """Return `profile.yaml` or `result.yaml` without the texts of its entries."""
    if not isinstance(form, dict):
        return form
    return {name: _entries_without_text(part) for name, part in form.items()}


def option_digest(root: Path, owner: str, registry: Any, inputs: PackageInputs) -> str:
    entry = dict(_without_text(registry_options(registry)[owner]))
    entry.pop("value_version", None)
    entry.pop("known_issues", None)
    if "settings" in entry:
        entry["settings"] = _entries_without_text(entry["settings"])
    parts: list[dict[str, Any]] = [{"kind": "entry", "entry": entry}]
    for relative in inputs.option_files.get(owner, []):
        parts.append(_file_part(root, relative))
    return _digest(parts)


def shared_digest(root: Path, registry: Any, profile: Any, inputs: PackageInputs) -> str:
    shared = _shared_entry(registry) or {}
    parts: list[dict[str, Any]] = [
        {"kind": "profile", "data": _form_without_text(profile)},
        {"kind": "shared_libraries", "data": shared.get("libraries")},
        {"kind": "units", "data": registry.get("units") if isinstance(registry, dict) else None},
        {
            "kind": "datasets",
            "data": _entries_without_text(registry.get("datasets") if isinstance(registry, dict) else None),
        },
    ]
    if (root / RESULT_REL).exists():
        result = _read_yaml(root / RESULT_REL, "result.yaml")
        parts.append({"kind": "result", "data": _form_without_text(result)})
    for relative in inputs.shared_files:
        parts.append(_file_part(root, relative))
    return _digest(parts)


def validate_log(owner: str, log: Any) -> tuple[list[str], str | None]:
    """Check one log's entry sequence and return its refusals and current label."""
    if not isinstance(log, list):
        return [f"{owner}: the log must be a list of entries"], None
    if not log:
        return [f"{owner}: the log has no entries"], None
    refusals: list[str] = []
    used_labels: set[str] = set()
    active_label: str | None = None
    for index, entry in enumerate(log):
        where = f"{owner}: entry {index + 1}"
        if not isinstance(entry, dict):
            refusals.append(f"{where} must be a mapping")
            active_label = None
            continue
        change = entry.get("change")
        if not isinstance(change, str) or change not in CHANGES:
            refusals.append(f"{where} has unknown change {change!r}")
            active_label = None
            continue
        required = {"change", "reason"} if change == "removed" else {"digest", "label", "change", "reason"}
        extra = sorted(key for key in entry if key not in required)
        missing = sorted(key for key in required if key not in entry)
        if extra:
            refusals.append(f"{where} has unknown key(s) {', '.join(extra)}")
        if missing:
            refusals.append(f"{where} is missing {', '.join(missing)}")
            active_label = None
            continue
        reason = entry.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            refusals.append(f"{where} has no reason")
        if change == "removed":
            if active_label is None:
                refusals.append(f"{where} says removed with no supported entry before it")
            active_label = None
            continue
        digest = entry.get("digest")
        if not isinstance(digest, str) or not digest.strip():
            refusals.append(f"{where} has no digest")
        label = entry.get("label")
        if not isinstance(label, str) or not label.strip():
            refusals.append(f"{where} has no label")
            active_label = None
            continue
        if change == "new":
            if label in used_labels:
                refusals.append(f"{where} says new with label {label!r} used earlier in the log")
            used_labels.add(label)
            active_label = label
        else:
            if active_label is None:
                refusals.append(f"{where} says same with no supported entry before it")
            elif label != active_label:
                refusals.append(f"{where} says same with label {label!r} but the entry before it says {active_label!r}")
            active_label = label
    return refusals, active_label


def check_logs(root: Path, registry: Any, profile: Any, statements: Statements, inputs: PackageInputs) -> list[str]:
    refusals: list[str] = []
    options = registry_options(registry)
    supported = {owner: entry for owner, entry in options.items() if entry.get("state") == "supported"}
    shared = _shared_entry(registry)

    labels: dict[str, str] = {}
    if shared is None:
        refusals.append("registry: missing shared entry")
    else:
        shared_label = shared.get("value_version")
        if not isinstance(shared_label, str) or not shared_label.strip():
            refusals.append("shared: missing value_version in the registry")
        else:
            labels[SHARED_OWNER] = shared_label

    for owner, entry in sorted(supported.items()):
        label = entry.get("value_version")
        if not isinstance(label, str) or not label.strip():
            refusals.append(f"{owner}: missing value_version in the registry")
        else:
            labels[owner] = label

    present_logs: dict[str, list[Any]] = {}
    if shared is not None:
        if statements.shared is None:
            refusals.append(f"{SHARED_OWNER}: the statement file has no log for the shared code")
        else:
            present_logs[SHARED_OWNER] = statements.shared
    for owner in sorted(supported):
        if owner not in statements.options:
            refusals.append(f"{owner}: the statement file has no log for this option")
        else:
            present_logs[owner] = statements.options[owner]
    for owner, log in sorted(statements.options.items()):
        if owner not in supported:
            present_logs[owner] = log

    for owner, log in sorted(present_logs.items()):
        log_refusals, current_label = validate_log(owner, log)
        refusals.extend(log_refusals)
        if not isinstance(log, list) or not log:
            continue
        last = log[-1]
        if not isinstance(last, dict):
            continue
        if owner not in labels:
            if last.get("change") != "removed":
                refusals.append(f"{owner}: is not a supported option and its log does not end with an entry removed")
            continue
        if last.get("change") == "removed":
            refusals.append(f"{owner}: is supported but its last entry says removed")
            continue
        expected_label = labels[owner]
        if last.get("label") != expected_label:
            refusals.append(
                f"{owner}: the last entry has label {last.get('label')!r} but the registry states {expected_label!r}"
            )
        if current_label is None:
            continue
        if owner == SHARED_OWNER:
            digest = shared_digest(root, registry, profile, inputs)
        elif owner in supported:
            digest = option_digest(root, owner, registry, inputs)
        else:
            continue
        if last.get("digest") != digest:
            refusals.append(f"{owner}: the digest of the owner is not that of its last entry")
    return refusals


def check_dependencies(root: Path, registry: Any, statements: Statements) -> list[str]:
    refusals: list[str] = []
    shared = _shared_entry(registry) or {}
    libraries = shared.get("libraries")
    library_names: set[str] = set()
    if isinstance(libraries, dict):
        library_names = {_normalize_dependency(str(name)) for name in libraries}
    not_numerical = {_normalize_dependency(name) for name in statements.not_numerical}
    for requirement in read_runtime_dependencies(root):
        name = _dependency_name(requirement)
        if name not in library_names and name not in not_numerical:
            refusals.append(f"runtime dependency {name!r} is in neither shared.libraries nor not_numerical")
    return refusals


def _accepted_logs(raw: Any, label: str) -> tuple[list[Any] | None, dict[str, list[Any]]]:
    if not isinstance(raw, dict):
        raise UnreadableError(f"{label}: expected a mapping")
    shared = raw.get("shared")
    if shared is not None and not isinstance(shared, list):
        raise UnreadableError(f"{label}: shared must be a list of log entries")
    options = raw.get("options", {})
    if not isinstance(options, dict):
        raise UnreadableError(f"{label}: options must be a mapping")
    for owner, log in options.items():
        if not isinstance(log, list):
            raise UnreadableError(f"{label}: options.{owner} must be a list of log entries")
    return shared, options


def check_prefix(proposed: Statements, accepted_raw: Any) -> list[str]:
    accepted_shared, accepted_options = _accepted_logs(accepted_raw, "the accepted statement file")
    refusals: list[str] = []
    if accepted_shared is not None and (
        proposed.shared is None or proposed.shared[: len(accepted_shared)] != accepted_shared
    ):
        refusals.append(f"{SHARED_OWNER}: the accepted log is not the beginning of the proposed one")
    for owner, accepted_log in sorted(accepted_options.items()):
        proposed_log = proposed.options.get(owner)
        if proposed_log is None or proposed_log[: len(accepted_log)] != accepted_log:
            refusals.append(f"{owner}: the accepted log is not the beginning of the proposed one")
    return refusals


def _accepted_state(root: Path, base: str) -> Any | None:
    base_registry_text = _read_at_commit(root, base, REGISTRY_REL_TEXT)
    base_registry = None
    if base_registry_text is not None:
        base_registry = _load_yaml_text(base_registry_text, f"{base}:{REGISTRY_REL_TEXT}")
        if not isinstance(base_registry, dict):
            raise UnreadableError(f"{base}:{REGISTRY_REL_TEXT}: expected a mapping")
    base_statements_text = _read_at_commit(root, base, STATEMENTS_REL.as_posix())
    if base_statements_text is None:
        if base_registry is not None and "shared" in base_registry:
            raise UnreadableError(f"the accepted commit {base} has shared in options.yaml and no value_statements.yaml")
        return None
    document = _load_yaml_text(base_statements_text, f"{base}:{STATEMENTS_REL.as_posix()}")
    if not isinstance(document, dict):
        raise UnreadableError(f"{base}:{STATEMENTS_REL.as_posix()}: expected a mapping")
    return document


def dump_statements(document: dict[str, Any], path: Path) -> None:
    body = {
        "not_numerical": list(document.get("not_numerical", [])),
        "computes_no_value": list(document.get("computes_no_value", [])),
        "computed_imports": dict(document.get("computed_imports", {})),
        "shared": list(document.get("shared", [])),
        "options": {key: document["options"][key] for key in sorted(document.get("options", {}))},
    }
    text = HEADER + yaml.safe_dump(body, sort_keys=False, allow_unicode=True, width=100)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


def restate(root: Path, owner: str, change: str, reason: str) -> int:
    try:
        registry = _read_yaml(root / REGISTRY_REL, "options.yaml")
        profile = _read_yaml(root / PROFILE_REL, "profile.yaml")
        path = root / STATEMENTS_REL
        raw = _read_yaml(path, "value_statements.yaml") if path.exists() else {}
        statements, refusals = parse_statements(raw)
    except UnreadableError as exc:
        print(f"value version check: cannot read: {exc}", file=sys.stderr)
        return 2
    if refusals:
        for message in refusals:
            print(f"value version check: {message}", file=sys.stderr)
        return 1
    if not isinstance(reason, str) or not reason.strip():
        print("value version check: --reason must say why the change gives these values", file=sys.stderr)
        return 1
    if change not in CHANGES:
        print(f"value version check: unknown change {change!r}", file=sys.stderr)
        return 1
    options = registry_options(registry)
    supported = {key: entry for key, entry in options.items() if entry.get("state") == "supported"}
    shared = _shared_entry(registry)
    if owner == SHARED_OWNER:
        if shared is None:
            print("value version check: the registry has no shared entry", file=sys.stderr)
            return 1
        if change == "removed":
            print("value version check: shared code cannot be removed", file=sys.stderr)
            return 1
    elif owner in supported:
        if change == "removed":
            print(f"value version check: {owner} is still a supported option", file=sys.stderr)
            return 1
    elif change != "removed":
        print(f"value version check: {owner} is not a supported option or the shared code", file=sys.stderr)
        return 1
    try:
        inputs = scan_package(root, registry, profile, statements)
    except UnreadableError as exc:
        print(f"value version check: cannot read: {exc}", file=sys.stderr)
        return 2
    if inputs.refusals:
        for message in inputs.refusals:
            print(f"value version check: {message}", file=sys.stderr)
        return 1
    if change == "removed":
        entry: dict[str, Any] = {"change": "removed", "reason": reason}
    else:
        if owner == SHARED_OWNER:
            assert shared is not None
            label = shared.get("value_version")
            if not isinstance(label, str) or not label.strip():
                print("value version check: shared: missing value_version in the registry", file=sys.stderr)
                return 1
            digest = shared_digest(root, registry, profile, inputs)
        else:
            label = supported[owner].get("value_version")
            if not isinstance(label, str) or not label.strip():
                print(f"value version check: {owner}: missing value_version in the registry", file=sys.stderr)
                return 1
            digest = option_digest(root, owner, registry, inputs)
        entry = {"digest": digest, "label": label, "change": change, "reason": reason}
    document: dict[str, Any] = {
        "not_numerical": list(raw.get("not_numerical", [])) if isinstance(raw, dict) else [],
        "computes_no_value": list(raw.get("computes_no_value", [])) if isinstance(raw, dict) else [],
        "computed_imports": dict(raw.get("computed_imports", {})) if isinstance(raw, dict) else {},
        "shared": list(statements.shared or []),
        "options": {key: list(log) for key, log in statements.options.items()},
    }
    log = document["shared"] if owner == SHARED_OWNER else document["options"].setdefault(owner, [])
    log.append(entry)
    log_refusals, _ = validate_log(owner, log)
    if log_refusals:
        for message in log_refusals:
            print(f"value version check: {message}", file=sys.stderr)
        return 1
    dump_statements(document, path)
    print(f"value version check: wrote an entry for {owner}")
    return 0


def check(root: Path, base: str | None) -> int:
    try:
        registry = _read_yaml(root / REGISTRY_REL, "options.yaml")
        profile = _read_yaml(root / PROFILE_REL, "profile.yaml")
        statements_path = root / STATEMENTS_REL
        if statements_path.exists():
            raw_statements = _read_yaml(statements_path, "value_statements.yaml")
            statements, structure_refusals = parse_statements(raw_statements)
        else:
            if _shared_entry(registry) is not None:
                raise UnreadableError("value_statements.yaml: absent while options.yaml has a shared entry")
            statements, structure_refusals = parse_statements({})
        accepted_raw = _accepted_state(root, base) if base else None
        inputs = scan_package(root, registry, profile, statements)
        dependency_refusals = check_dependencies(root, registry, statements)
        log_refusals = check_logs(root, registry, profile, statements, inputs)
        prefix_refusals = check_prefix(statements, accepted_raw) if accepted_raw is not None else []
    except UnreadableError as exc:
        print(f"value version check: cannot read: {exc}", file=sys.stderr)
        return 2
    refusals = [
        *structure_refusals,
        *inputs.refusals,
        *dependency_refusals,
        *log_refusals,
        *prefix_refusals,
    ]
    if refusals:
        for message in refusals:
            print(f"value version check: {message}", file=sys.stderr)
        print(f"value version check: refused with {len(refusals)} finding(s)", file=sys.stderr)
        return 1
    print("value version check: clean")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--root", default=str(DEFAULT_ROOT), help="root of the repository to check")
    parser.add_argument("--base", help="the commit holding the accepted statement file")
    parser.add_argument("--restate", metavar="OWNER", help="append an entry for OWNER with the current digest")
    parser.add_argument("--change", choices=CHANGES, help="what the restated change says about the values")
    parser.add_argument("--reason", help="why the change gives these values")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    if args.restate is not None:
        if args.change is None or args.reason is None:
            parser.error("--restate needs --change and --reason")
        return restate(root, args.restate, args.change, args.reason)
    if args.change is not None or args.reason is not None:
        parser.error("--change and --reason are only used with --restate")
    return check(root, args.base)


if __name__ == "__main__":
    sys.exit(main())
