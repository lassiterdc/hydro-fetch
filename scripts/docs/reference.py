"""The made pages of the site, written from the code, and the entries they show.

Every entry has a fixed name, and `now(name)` answers what it is at present: its text, what it
allows, its default, its value version and its roots, the functions behind it with a digest of
their code. `write` puts the pages into the copy that Sphinx builds, links the listed names and the
types of other libraries, and refuses in one message an entry without a text, an entry on no page
and a name of the package that it does not have.

`Sources` holds everything the entries are read from, so a test hands in its own.
"""

from __future__ import annotations

import argparse
import ast
import copy
import hashlib
import html
import importlib
import inspect
import json
import posixpath
import re
import textwrap
import tomllib
import zlib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cache, cached_property
from pathlib import Path
from typing import Annotated, Any, NamedTuple, get_args, get_origin

import griffe
import yaml
from pydantic import AfterValidator, BaseModel, BeforeValidator, PlainValidator, WrapValidator

ROOT = Path(__file__).resolve().parents[2]
FUNCTIONS = Path(__file__).with_name("functions.yaml")
INVENTORY_FOLDER = Path(__file__).with_name("inventories")
# Each stored list of names with the site it was taken from.
INVENTORIES = {
    "numpy": "https://numpy.org/doc/stable/",
    "pandas": "https://pandas.pydata.org/docs/",
    "xarray": "https://docs.xarray.dev/en/stable/",
}
LIBRARY_ALIASES = {"np": "numpy", "pd": "pandas", "xr": "xarray"}
INDEX_PAGE = "reference/index.md"
FUNCTIONS_PAGE = "reference/functions.md"
# The file a rule is about, and the prefix of the fields of that file.
RULE_FILES = {"fetch.yaml": "project-file", "periods": "project-file", "stores.yaml": "store-list"}
RULE_FILES["machine.yaml"] = "machine-file"
# The system of each kind of entry. Without a system here, it is read from the entry itself: a
# decision names its owner, and a function lies in the part of the package that is its system.
ENTRY_SYSTEMS = {
    "project-file": "query",
    "store-list": "query",
    "rule": "query",
    "machine-file": "estate",
    "dataset": "acquisition",
    "decision": None,
    "option": None,
    "setting": None,
    "class": "product",
    "record": "product",
    "result-record": "product",
    "form": "delivery",
    "command": "orchestration",
    "function": None,
}
VALIDATOR_TYPES = (BeforeValidator, AfterValidator, PlainValidator, WrapValidator)

# A span of plain code, or a link, which is left as it is; the content of a span is group `code`.
LINK_OR_SPAN = re.compile(
    r"\[(?:[^\[\]]|\[[^\]]*\])*\]\([^)]*\)|(?<!`)(?P<ticks>`+)(?!`)(?P<code>.+?)(?<!`)(?P=ticks)(?!`)"
)
OPENING_FENCE = re.compile(r"^[ \t]*(`{3,}(?![^`\n]*`)|~{3,})")


class RefusedError(Exception):
    """Why the made pages are refused: every problem, one a line."""


class Root(NamedTuple):
    """A function behind an entry, with its source."""

    name: str
    source: str


@dataclass
class Entry:
    name: str
    text: str
    allowed: Any = None
    default: Any = None
    value_version: str | None = None
    roots: list[Root] = field(default_factory=list)
    # Further facts the page shows, each a label and its Markdown.
    facts: list[tuple[str, str]] = field(default_factory=list)


class Made(NamedTuple):
    """One made page: where it lies, its title, the entries it shows and the pages below it."""

    page: str
    title: str
    entries: list[str]
    children: list[tuple[str, str]]


@dataclass(frozen=True)
class Command:
    """One command: its parser, the text of each exit status and the function it runs."""

    parser: Callable[[], argparse.ArgumentParser]
    statuses: Mapping[int, str]
    run: Callable[..., Any]


def _package_commands(root: Path) -> tuple[dict[str, Command], list[str]]:
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    commands, problems = {}, []
    for name, target in project.get("scripts", {}).items():
        module_name, _, function = target.partition(":")
        module = importlib.import_module(module_name)
        parser, statuses = getattr(module, "parser", None), getattr(module, "EXIT_STATUSES", None)
        if parser is None or statuses is None:
            problems.append(f"command `{name}`: {module_name} gives no `parser()` or no `EXIT_STATUSES`")
            continue
        commands[name] = Command(parser, statuses, getattr(module, function))
    return commands, problems


@dataclass
class Sources:
    """Everything the entries are read from; what is not given is that of the package."""

    registry: Any = None
    profile: Any = None
    result_form: Any = None
    rules: Any = None
    models: Any = None
    functions: Any = None
    commands: Any = None
    package: str = "hydro_fetch"
    search_path: Path = ROOT / "src"
    root: Path = ROOT

    def __post_init__(self) -> None:
        from hydro_fetch.product.options import load_registry
        from hydro_fetch.product.profile import load_profile
        from hydro_fetch.product.result import load_result_form
        from hydro_fetch.query import config, rules

        self.registry = load_registry() if self.registry is None else self.registry
        self.profile = load_profile() if self.profile is None else self.profile
        self.result_form = load_result_form() if self.result_form is None else self.result_form
        self.rules = rules.RULES if self.rules is None else self.rules
        if self.models is None:
            self.models = {
                "project-file": (config.FetchConfig, config.NamedPeriodTable),
                "store-list": (config.StoreList,),
                "machine-file": (config.MachineFile,),
            }
        if self.functions is None:
            self.functions = yaml.safe_load(FUNCTIONS.read_text(encoding="utf-8")) or []
        self.command_problems: list[str] = []
        if self.commands is None:
            self.commands, self.command_problems = _package_commands(self.root)

    @cached_property
    def library(self) -> griffe.Object:
        """The package as Griffe reads it, without running it."""
        return griffe.load(self.package, search_paths=[self.search_path], allow_inspection=False)

    def find(self, name: str) -> griffe.Object | None:
        """The object of a dotted name of the package, or nothing when the package does not have it."""
        found = self.library
        for part in name.split(".")[1:]:
            try:
                found = found.all_members[part]
                if found.is_alias:
                    found = found.final_target
            except (KeyError, griffe.AliasResolutionError, griffe.CyclicAliasError):
                return None
        return found


def digest(nodes: Sequence[ast.stmt]) -> str:
    """A digest of the code without comments, layout and docstring."""
    tree = ast.Module(body=copy.deepcopy(list(nodes)), type_ignores=[])
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Module):
            first = node.body[0] if node.body else None
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                node.body = node.body[1:] or [ast.Pass()]
    return hashlib.sha256(ast.dump(tree).encode()).hexdigest()[:16]


def _digest(source: str) -> str:
    """The digest of the code of a source text, which may be the indented code of a method."""
    return digest(ast.parse(textwrap.dedent(source)).body)


def _root(function: Callable[..., Any]) -> Root:
    function = getattr(function, "__func__", function)
    return Root(f"{function.__module__}.{function.__qualname__}", inspect.getsource(function))


def _imported_root(path: str) -> Root:
    module, _, attribute = path.partition(":")
    return _root(getattr(importlib.import_module(module), attribute))


def _merge(roots: list[Root], more: Iterable[Root]) -> None:
    roots.extend(root for root in dict.fromkeys(more) if root not in roots)


def _code(value: Any) -> str:
    return f"`{value}`"


def _listed(values: Iterable[Any]) -> str:
    return ", ".join(_code(value) for value in values) or "none"


# Fields of the files.


def _walk_type(
    annotation: Any, functions: list[Callable], models: list[tuple[type[BaseModel], str]], step: str
) -> None:
    """Collect the validators in a type and the models it holds, each with the step to their fields."""
    if get_origin(annotation) is Annotated:
        inner, *metadata = get_args(annotation)
        functions += [item.func for item in metadata if isinstance(item, VALIDATOR_TYPES)]
        _walk_type(inner, functions, models, step)
    elif isinstance(annotation, type) and issubclass(annotation, BaseModel):
        models.append((annotation, step))
    else:
        if get_origin(annotation) is dict:
            step = ".*."
        for argument in get_args(annotation):
            _walk_type(argument, functions, models, step)


def _validators_of(model: type[BaseModel], name: str | None = None) -> list[Callable]:
    """The validators the model declares: those of the model, and those of the field `name` or of all fields."""
    decorators = model.__pydantic_decorators__
    found = [item.func for item in decorators.model_validators.values()]
    found += [
        item.func
        for item in decorators.field_validators.values()
        if name is None or "*" in item.info.fields or name in item.info.fields
    ]
    return found


def _allowed(schema: Mapping[str, Any], defs: Mapping[str, Any]) -> str:
    """The type, the allowed values and the bounds that a JSON Schema states."""
    if "$ref" in schema:
        target = defs[schema["$ref"].rsplit("/", 1)[1]]
        return _allowed(target, defs) if "enum" in target else "mapping of the fields below"
    for key in ("anyOf", "oneOf"):
        if key in schema:
            choices = [_allowed(item, defs) for item in schema[key] if item.get("type") != "null"]
            return " or ".join(dict.fromkeys(choices))
    if "enum" in schema:
        return "one of " + _listed(schema["enum"])
    if "const" in schema:
        return _code(schema["const"])
    kind = schema.get("type", "any value")
    if kind == "array":
        kind = f"list of ({_allowed(schema.get('items', {}), defs)})"
    elif kind == "object" and isinstance(schema.get("additionalProperties"), Mapping):
        kind = f"mapping of names to ({_allowed(schema['additionalProperties'], defs)})"
    elif kind == "object":
        kind = "mapping"
    bounds = {
        "minimum": "at least",
        "exclusiveMinimum": "more than",
        "maximum": "at most",
        "minLength": "shortest length",
        "minItems": "least number of items",
        "minProperties": "least number of names",
        "pattern": "pattern",
    }
    return ", ".join([kind, *(f"{text} {_code(schema[key])}" for key, text in bounds.items() if key in schema)])


def _default(info: Any) -> str:
    if info.is_required():
        return "none; the field is required"
    value = info.get_default(call_default_factory=True)
    if value is None:
        return "none; the field may be left out"
    return _code(json.dumps(value, default=str))


def _model_fields(model: type[BaseModel], prefix: str, path: str, entries: dict[str, Entry], reached: set) -> None:
    document = model.model_json_schema()
    for name, info in model.model_fields.items():
        key = info.alias or name
        here = path + key
        functions: list[Callable] = [item.func for item in info.metadata if isinstance(item, VALIDATOR_TYPES)]
        models: list[tuple[type[BaseModel], str]] = []
        _walk_type(info.annotation, functions, models, ".")
        functions += _validators_of(model, name)
        for inner, _ in models:
            functions += [item.func for item in inner.__pydantic_decorators__.model_validators.values()]
        reached.update(getattr(function, "__func__", function) for function in functions)
        allowed = _allowed(document["properties"][key], document.get("$defs", {}))
        default, text = _default(info), info.description or ""
        entry = entries.get(f"{prefix}:{here}")
        if entry is None:
            entry = entries[f"{prefix}:{here}"] = Entry(f"{prefix}:{here}", text, allowed, default)
        else:  # the same field in two branches of a choice
            entry.text = entry.text if text in entry.text else f"{entry.text} {text}".strip()
            entry.allowed = entry.allowed if allowed in entry.allowed else f"{entry.allowed}, or {allowed}"
            entry.default = entry.default if default in entry.default else f"{entry.default}, or {default}"
        _merge(entry.roots, (_root(f) for f in functions if not getattr(f, "__module__", "").startswith("pydantic")))
        for inner, step in models:
            _model_fields(inner, prefix, here + step, entries, reached)


def _core_functions(schema: Any) -> Iterable[Callable]:
    """Every validator function that Pydantic runs under a core schema, and every one that a model
    under it declares, run or not."""
    if isinstance(schema, Mapping):
        if schema.get("type") == "model":
            yield from (getattr(function, "__func__", function) for function in _validators_of(schema["cls"]))
        if str(schema.get("type", "")).startswith("function-"):
            function = schema["function"]["function"]
            yield getattr(function, "__func__", function)
        for key, value in schema.items():
            if key not in ("serialization", "metadata"):
                yield from _core_functions(value)
    elif isinstance(schema, list):
        for item in schema:
            yield from _core_functions(item)


def _stray_validators(sources: Sources, reached: set) -> list[str]:
    """The validators that belong to no field and no rule."""
    run = set()
    modules = set()
    for models in sources.models.values():
        for model in models:
            run.update(_core_functions(model.__pydantic_core_schema__))
            modules.add(model.__module__)
    for name in modules:
        for item in vars(importlib.import_module(name)).values():
            if isinstance(item, type) and issubclass(item, BaseModel) and item.__module__ == name:
                run.update(getattr(f, "__func__", f) for f in _validators_of(item))
    ruled = {rule.check for rule in sources.rules.values()}
    return sorted(
        f"{f.__module__}.{f.__qualname__}: a validator of no field and no rule"
        for f in run - reached - ruled
        if inspect.isfunction(f) and not f.__module__.startswith("pydantic")
    )


def _file_entries(sources: Sources, entries: dict[str, Entry]) -> list[str]:
    reached: set = set()
    for prefix, models in sources.models.items():
        for model in models:
            _model_fields(model, prefix, "", entries, reached)
    problems = _stray_validators(sources, reached)
    for rule in sources.rules.values():
        root = _root(rule.check)
        entries[f"rule:{rule.name}"] = Entry(f"rule:{rule.name}", rule.text, roots=[root])
        prefix = RULE_FILES.get(rule.file)
        if prefix is None:
            continue  # it is on no page, which `_pages` reports
        for name in rule.fields:
            if (entry := entries.get(f"{prefix}:{name}")) is None:
                problems.append(f"rule:{rule.name}: there is no field `{prefix}:{name}`")
            else:
                _merge(entry.roots, [root])
    return problems


# Decisions, datasets, classes, forms and fields of records.


def _registry_entries(sources: Sources, entries: dict[str, Entry]) -> None:
    def add(entry: Entry) -> None:
        entries[entry.name] = entry

    for name, decision in sources.registry.decisions.items():
        options = [f"{_code(key)} ({_code(option.state)})" for key, option in decision.options.items()]
        default = (
            f"{_code(decision.default)}: {decision.ground}" if decision.default else "none; a selection is required"
        )
        add(
            Entry(
                f"decision:{name}",
                decision.text,
                ", ".join(options),
                default,
                facts=[("Policy", _code(decision.policy))],
            )
        )
        for key, option in decision.options.items():
            roots = [_imported_root(option.implementation)] if option.implementation else []
            facts = [("Settings", _listed(option.settings))]
            add(Entry(f"option:{name}.{key}", option.text, option.state, None, option.value_version, roots, facts))
            for label, setting in option.settings.items():
                allowed = _code(setting.type)
                if setting.values:
                    allowed += ", one of " + _listed(setting.values)
                if setting.bounds:
                    allowed += ", from " + " to ".join(_code(bound) for bound in setting.bounds)
                if setting.supplied:
                    allowed += ", filled in by the request"
                if setting.contested:
                    default = "none; the request has to state it"
                elif setting.supplied:
                    default = "none; it may be left out"
                else:
                    default = f"{_code(setting.default)}: {setting.ground}"
                add(Entry(f"setting:{name}.{key}.{label}", setting.text, allowed, default, roots=list(roots)))
    for name, dataset in sources.registry.datasets.items():
        quantities = [
            f"{_code(key)} ({quantity.kind}, {quantity.time})" for key, quantity in dataset.quantities.items()
        ]
        grid = dataset.grid
        facts = [
            ("Quantities", ", ".join(quantities)),
            ("First day", str(dataset.first_day or "none")),
            ("Grid", f"{grid.nx} by {grid.ny} cells in {_code(grid.crs)}" if grid else "none"),
            ("Version", str(dataset.version or "none")),
            ("How it arose", dataset.arose),
        ]
        add(Entry(f"dataset:{name}", dataset.text, _code(dataset.state), facts=facts))


def _form_entries(sources: Sources, entries: dict[str, Entry]) -> None:
    for name, entry in sources.profile.classes.items():
        facts = [
            ("Further fields", _listed(entry.extension_fields)),
            ("Physical fields", ", ".join(f"{_code(key)} {_code(status)}" for key, status in entry.physical.items())),
        ]
        entries[f"class:{name}"] = Entry(f"class:{name}", entry.text, facts=facts)
    for name, entry in sources.profile.formats.items():
        roots = [_imported_root(entry.writer), _imported_root(entry.reader)]
        facts = [("Writer", _code(entry.writer)), ("Reader", _code(entry.reader))]
        entries[f"form:{name}"] = Entry(
            f"form:{name}", entry.text, _code(entry.channel_class), roots=roots, facts=facts
        )
    for prefix, form in (("record", sources.profile), ("result-record", sources.result_form)):
        for name, item in form.fields.items():
            allowed = "one of " + _listed(item.values) if item.values else None
            facts = [("Group", item.group), ("Relation", _code(item.subsumption))]
            entries[f"{prefix}:{name}"] = Entry(f"{prefix}:{name}", item.text, allowed, facts=facts)


# Functions and commands.


def _field_parameters(found: griffe.Object) -> list[str]:
    """The arguments of a named tuple or a Pydantic model, which state them as fields and no `__init__`."""
    classes = [found, *found.mro()]
    bases = {getattr(base, "canonical_path", base) for one in classes for base in one.bases}
    model = "pydantic.BaseModel" in bases
    if not model and "typing.NamedTuple" not in bases:
        return []
    fields = {}
    for one in reversed(classes):
        for name, member in one.members.items():
            annotation = getattr(member, "annotation", None)
            if not member.is_attribute or annotation is None or name.startswith("_"):
                continue
            # Griffe labels a field an instance attribute; a property and a class variable are none.
            if "instance-attribute" not in member.labels:
                continue
            default = member.value
            if isinstance(default, griffe.ExprCall) and default.canonical_path == "pydantic.Field":
                stated = {a.name: a.value for a in default.arguments if isinstance(a, griffe.ExprKeyword)}
                positional = [a for a in default.arguments if not isinstance(a, griffe.ExprKeyword)]
                if "alias" in stated:
                    name = str(stated["alias"]).strip("'\"")
                if "default_factory" in stated:
                    default = f"{stated['default_factory']}()"
                else:
                    default = stated.get("default", positional[0] if positional else None)
                    default = None if str(default) == "..." else default
            fields[name] = f"{name}: {annotation}" + (f" = {default}" if default is not None else "")
    # A model takes its fields by name alone.
    return ["*", *fields.values()] if model and fields else list(fields.values())


def _signature(found: griffe.Object) -> str:
    function = found.all_members.get("__init__") if found.is_class else found
    if function is None:
        return f"{found.name}({', '.join(_field_parameters(found))})"
    parts, keywords_marked, positional_only = [], False, False
    for parameter in function.parameters:
        if found.is_class and parameter.name == "self":
            continue
        kind = parameter.kind.value if parameter.kind else ""
        if positional_only and kind != "positional-only":
            parts.append("/")
        positional_only = kind == "positional-only"
        star = {"variadic positional": "*", "variadic keyword": "**"}.get(kind, "")
        if kind == "keyword-only" and not keywords_marked:
            parts.append("*")
        keywords_marked = keywords_marked or kind in ("keyword-only", "variadic positional")
        text = star + parameter.name
        if parameter.annotation is not None:
            text += f": {parameter.annotation}"
        if parameter.default is not None and not star:
            text += f" = {parameter.default}" if parameter.annotation is not None else f"={parameter.default}"
        parts.append(text)
    if positional_only:
        parts.append("/")
    returns = None if found.is_class else function.returns
    return f"{found.name}({', '.join(parts)})" + (f" -> {returns}" if returns is not None else "")


def _function_entries(sources: Sources, entries: dict[str, Entry]) -> list[str]:
    problems = []
    for row in sources.functions:
        name = row["name"]
        found = sources.find(name) if name.startswith(f"{sources.package}.") else None
        if found is None or not (found.is_function or found.is_class):
            problems.append(f"functions.yaml: `{name}` is no function or class of the package")
            continue
        text = found.docstring.value if found.docstring else ""
        facts = [
            ("Needs", _listed(row.get("needs", ()))),
            ("Source", _code(found.filepath.relative_to(sources.search_path.parent).as_posix())),
        ]
        entries[f"function:{name}"] = Entry(
            f"function:{name}", text, _signature(found), roots=[Root(name, found.source)], facts=facts
        )
    return problems


def _parser_entries(
    name: str, parser: argparse.ArgumentParser, text: str, run: Root, entries: dict[str, Entry]
) -> None:
    entries[name] = Entry(name, text or parser.description or "", roots=[run])
    for action in parser._actions:
        if isinstance(action, argparse._HelpAction):
            continue
        if isinstance(action, argparse._SubParsersAction):
            helps = {choice.dest: choice.help for choice in action._choices_actions}
            for word, inner in action.choices.items():
                _parser_entries(f"{name} {word}", inner, helps.get(word) or "", run, entries)
            continue
        label = f"{name} {action.option_strings[-1] if action.option_strings else action.dest}"
        roots = [run]
        if inspect.isfunction(action.type) or inspect.ismethod(action.type):
            _merge(roots, [_root(action.type)])
        allowed = "one of " + _listed(action.choices) if action.choices else None
        default = None if action.default is None else _code(action.default)
        entries[label] = Entry(label, action.help or "", allowed, default, roots=roots)


def _command_entries(sources: Sources, entries: dict[str, Entry]) -> list[str]:
    for script, command in sources.commands.items():
        run = _root(command.run)
        _parser_entries(f"command:{script}", command.parser(), "", run, entries)
        for status, text in command.statuses.items():
            entries[f"command:{script} status {status}"] = Entry(f"command:{script} status {status}", text, roots=[run])
    return list(sources.command_problems)


def collect(sources: Sources) -> tuple[dict[str, Entry], list[str]]:
    """Every entry, and what is wrong with them."""
    entries: dict[str, Entry] = {}
    problems = _file_entries(sources, entries)
    _registry_entries(sources, entries)
    _form_entries(sources, entries)
    problems += _function_entries(sources, entries)
    problems += _command_entries(sources, entries)
    problems += [f"{name}: the entry has no text" for name, entry in entries.items() if not entry.text.strip()]
    problems += [
        f"{name}: ENTRY_SYSTEMS gives no system for this kind of entry"
        for name in entries
        if name.partition(":")[0] not in ENTRY_SYSTEMS
    ]
    return entries, problems


def _system_of(name: str, sources: Sources) -> str:
    kind, _, path = name.partition(":")
    if system := ENTRY_SYSTEMS[kind]:
        return system
    if kind == "function":
        return path.split(".")[1]
    return sources.registry.decisions[path.split(".")[0]].owner


def _of_finished(entries: dict[str, Entry], sources: Sources, systems: Sequence[Any]) -> dict[str, Entry]:
    """The entries of finished systems. A rule goes with the field it stands beside."""
    finished = {system.name for system in systems if system.complete}
    owners = {name: _system_of(name, sources) for name in entries}
    known = {system.name for system in systems}
    if unknown := [f"{name}: there is no system `{owner}`" for name, owner in owners.items() if owner not in known]:
        raise RefusedError("\n".join(unknown))
    kept = {name: entry for name, entry in entries.items() if owners[name] in finished}
    for rule in sources.rules.values():
        prefix = RULE_FILES.get(rule.file)
        if prefix and f"{prefix}:{rule.fields[0]}" not in kept:
            kept.pop(f"rule:{rule.name}", None)
    return kept


@cache
def _of_package() -> Sources:
    return Sources()


def entries(sources: Sources | None = None) -> list[tuple[str, str]]:
    """Name and text of every entry of the code."""
    found, problems = collect(sources or _of_package())
    if problems:
        raise RefusedError("\n".join(problems))
    return [(name, entry.text) for name, entry in found.items()]


def _answer(entry: Entry) -> dict[str, Any]:
    return {
        "text": entry.text,
        "allowed": entry.allowed,
        "default": entry.default,
        "value_version": entry.value_version,
        "roots": {root.name: _digest(root.source) for root in entry.roots},
    }


def now(name: str, sources: Sources | None = None) -> dict[str, Any]:
    """What the entry `name` is at present; `RefusedError` when there is no such entry."""
    sources = sources or _of_package()
    kind, _, path = name.partition(":")
    if kind in ("script", "file"):
        file = sources.root / path
        if not file.is_file():
            raise RefusedError(f"{name}: there is no such file")
        content = file.read_text(encoding="utf-8")
        if kind == "file":
            return _answer(Entry(name, content))
        text = ast.get_docstring(ast.parse(content)) or ""
        return _answer(Entry(name, text, roots=[Root(path, content)]))
    found, _ = collect(sources)
    if name not in found:
        raise RefusedError(f"{name}: there is no such entry")
    return _answer(found[name])


# Pages.


def _prose(text: str) -> str:
    """A text of the code as Markdown: nothing outside plain code is taken for HTML."""
    return "".join(
        part if part.startswith("`") else part.replace("<", "&lt;") for part in re.split(r"(`+[^`]*`+)", text)
    )


def _anchor(name: str) -> str:
    return f'<a id="{html.escape(name)}"></a>'


def _block(entry: Entry, title: str, level: str = "##") -> list[str]:
    """An entry with its anchor, heading, text and facts."""
    lines = [_anchor(entry.name), "", f"{level} `{title}`", "", _prose(entry.text), ""]
    facts = [("Allowed", entry.allowed), ("Default", entry.default), ("Value version", entry.value_version)]
    facts += entry.facts
    if entry.roots:
        facts.append(("Behind it", _listed(root.name for root in entry.roots)))
    lines += [f"- {label}: {_prose(str(value))}" for label, value in facts if value is not None]
    return [*lines, ""]


def _page(title: str, source: str, body: list[str]) -> str:
    return "\n".join([f"# {title}", "", f"Source: {source}.", "", *body])


def _file_page(sources: Sources, entries: dict[str, Entry], prefix: str) -> tuple[list[str], list[str]]:
    """The fields of one kind of file, each rule beside the first of its fields."""
    rules = [
        rule
        for rule in sources.rules.values()
        if RULE_FILES.get(rule.file) == prefix and f"rule:{rule.name}" in entries
    ]
    body, shown = [], []
    for name, entry in entries.items():
        if not name.startswith(f"{prefix}:"):
            continue
        field_name = name.partition(":")[2]
        body += _block(entry, field_name)
        shown.append(name)
        for rule in rules:
            if rule.fields[0] == field_name:
                body += _block(entries[f"rule:{rule.name}"], f"rule {rule.name}", "###")
                body += ["- Fields: " + _listed(rule.fields), ""]
                shown.append(f"rule:{rule.name}")
            elif field_name in rule.fields:
                body += [f'<p><a href="#rule:{rule.name}">Rule <code>{rule.name}</code></a></p>', ""]
    return body, shown


def _types_linked(signature: str, names: Mapping[str, str]) -> list[str]:
    full = re.sub(r"\b(np|pd|xr)\.", lambda match: f"{LIBRARY_ALIASES[match[1]]}.", signature)
    found = dict.fromkeys(re.findall(r"\b(?:numpy|pandas|xarray)(?:\.\w+)+", full))
    return [f"[`{name}`]({names[name]})" for name in found if name in names]


def _docstring(found: griffe.Object) -> list[str]:
    """The sections of a docstring in the Google form."""
    if found.docstring is None:
        return []  # which `collect` reports
    lines: list[str] = []
    for section in found.docstring.parse("google", warnings=False):
        kind = section.kind.value
        if kind == "text":
            lines += [_prose(section.value), ""]
        elif kind in ("parameters", "other parameters", "attributes", "raises", "warns", "returns", "yields"):
            lines += [f"**{kind.capitalize()}**", ""]
            for item in section.value:
                label = getattr(item, "name", "") or str(item.annotation or "")
                text = " ".join(item.description.split())
                lines.append(f"- `{label}`: {_prose(text)}" if label else f"- {_prose(text)}")
            lines.append("")
        elif kind == "examples":
            for form, value in section.value:
                lines += [value if form.value == "text" else f"```python\n{value}\n```", ""]
        elif kind == "admonition":
            lines += [f"**{section.title}**", "", _prose(section.value.description), ""]
    return lines


def _function_page(sources: Sources, entry: Entry, names: Mapping[str, str]) -> str:
    name = entry.name.partition(":")[2]
    found = sources.find(name)
    body = [_anchor(entry.name), "", "```text", entry.allowed, "```", ""]
    if types := _types_linked(entry.allowed, names):
        body += ["Types of other libraries: " + ", ".join(types) + ".", ""]
    body += _docstring(found)
    facts = dict(entry.facts)
    body += [f"- Needs: {facts['Needs']}"]
    return _page(f"`{name}`", facts["Source"], body)


def function_page(name: str) -> str:
    return f"reference/functions/{name}.md"


def _source_of(models: Sequence[type[BaseModel]]) -> str:
    return _listed(dict.fromkeys(f"src/{model.__module__.replace('.', '/')}.py" for model in models))


def _pages(
    sources: Sources, entries: dict[str, Entry], names: Mapping[str, str], left_out: Iterable[str] = ()
) -> tuple[list[Made], dict, list[str]]:
    """The made pages, their texts, and the entries that are on none of them."""
    texts: dict[str, str] = {}
    pages: list[Made] = []
    gone = {name.partition(":")[0] for name in left_out}

    def add(page: str, title: str, source: str, body: list[str], shown: list[str], children=()) -> None:
        texts[page] = _page(title, source, body)
        pages.append(Made(page, title, shown, list(children)))

    def simple(page: str, title: str, source: str, prefixes: tuple[str, ...], empty: str = "") -> None:
        shown = [name for name in entries if name.partition(":")[0] in prefixes]
        if not shown and gone.intersection(prefixes):
            return
        body = []
        for name in shown:
            kind, _, label = name.partition(":")
            level = "###" if kind in ("option", "setting") else "##"
            body += _block(entries[name], label if len(prefixes) == 1 else f"{kind} {label}", level)
        add(page, title, source, body or [empty, ""], shown)

    for prefix, title in (
        ("project-file", "Project file"),
        ("store-list", "Store list"),
        ("machine-file", "Machine file"),
    ):
        body, shown = _file_page(sources, entries, prefix)
        if not shown and prefix in gone:
            continue
        add(f"reference/{prefix}.md", title, _source_of(sources.models.get(prefix, ())), body, shown)
    options = "`src/hydro_fetch/product/options.yaml`"
    simple("reference/datasets.md", "Datasets", options, ("dataset",), "The registry lists no dataset yet.")
    simple("reference/method-choices.md", "Method choices", options, ("decision", "option", "setting"))
    profile = "`src/hydro_fetch/product/profile.yaml`"
    simple("reference/classes-and-forms.md", "Product classes and delivery forms", profile, ("class", "form"))
    simple("reference/record.md", "Record of a product", profile, ("record",))
    result = "`src/hydro_fetch/product/result.yaml`"
    simple("reference/result-record.md", "Record of a result", result, ("result-record",))
    scripts = "`[project.scripts]` of `pyproject.toml`"
    simple("reference/commands.md", "Commands", scripts, ("command",), "The package has no command yet.")

    functions = [name.partition(":")[2] for name in entries if name.startswith("function:")]
    children = [(function_page(name), name) for name in functions]
    listing = [f"- [`{name}`]({posixpath.relpath(page, 'reference')})" for page, name in children]
    if functions or "function" not in gone:
        add(FUNCTIONS_PAGE, "Functions", "`scripts/docs/functions.yaml`", listing, [], children)
    for page, name in children:
        entry = entries[f"function:{name}"]
        texts[page] = _function_page(sources, entry, names)
        pages.append(Made(page, name, [entry.name], []))

    below = [(made.page, made.title) for made in pages if posixpath.dirname(made.page) == "reference"]
    listing = [f"- [{title}]({posixpath.basename(page)})" for page, title in below]
    add(INDEX_PAGE, "Reference", "the code and its data files", listing, [], below)

    placed = {name for made in pages for name in made.entries}
    problems = [f"{name}: the entry is on no page" for name in entries if name not in placed]
    return pages, texts, problems


# Links.


def inventory_names(folder: Path = INVENTORY_FOLDER) -> dict[str, str]:
    """Each Python name of the stored lists with its address."""
    names = {}
    for library, base in INVENTORIES.items():
        data = (folder / f"{library}.inv").read_bytes().split(b"\n", 4)[4]
        for line in zlib.decompress(data).decode("utf-8").splitlines():
            if match := re.match(r"(.+?)\s+py:\S+\s+-?\d+\s+(\S+)\s+.*", line):
                name, address = match.groups()
                names[name] = base + (address[:-1] + name if address.endswith("$") else address)
    return names


def _link(
    text: str, page: str, sources: Sources, listed: Mapping[str, str], names: Mapping[str, str], missing: list[str]
) -> str:
    """Link the listed names and the types of other libraries in plain code; report absent names."""

    def linked(match: re.Match[str]) -> str:
        if match["code"] is None:
            return match[0]
        name = match["code"].strip()
        plain = re.sub(r"\(.*\)$", "", name)
        if re.fullmatch(rf"{re.escape(sources.package)}(\.\w+|:\w+)+", plain):
            plain = plain.replace(":", ".")
            if sources.find(plain) is None:
                missing.append(f"{page}: `{name}`: the package does not have this name")
            elif (target := listed.get(plain)) and target != page:
                return f"[{match[0]}]({posixpath.relpath(target, posixpath.dirname(page) or '.')})"
            return match[0]
        full = re.sub(r"^(np|pd|xr)\.", lambda alias: f"{LIBRARY_ALIASES[alias[1]]}.", plain)
        if full.partition(".")[0] in INVENTORIES and full in names:
            return f"[{match[0]}]({names[full]})"
        return match[0]

    lines, fence = [], ""
    for line in text.split("\n"):
        if fence:
            fence = "" if re.match(rf"[ \t]*{re.escape(fence)}[`~]*[ \t]*$", line) else fence
        elif opening := OPENING_FENCE.match(line):
            fence = opening[1]
        elif not line.startswith("#"):
            line = LINK_OR_SPAN.sub(linked, line)
        lines.append(line)
    return "\n".join(lines)


def write(
    copy: Path,
    written: Sequence[str],
    made: bool,
    sources: Sources | None = None,
    systems: Sequence[Any] | None = None,
) -> list[Made]:
    """Put the made pages into `copy` if `made`, and link the names in them and in the written pages.

    With `systems`, each with its `name` and whether it is `complete`, the pages of a version are
    made: entries of unfinished systems are not written, and no name is linked to their pages.
    """
    sources = sources or _of_package()
    names = inventory_names()
    pages: list[Made] = []
    texts: dict[str, str] = {}
    problems: list[str] = []
    listed = [row["name"] for row in sources.functions]
    if systems is not None:
        finished = {system.name for system in systems if system.complete}
        listed = [name for name in listed if _system_of(f"function:{name}", sources) in finished]
    if made:
        entries, problems = collect(sources)
        kept = entries if systems is None or problems else _of_finished(entries, sources, systems)
        pages, texts, absent = _pages(sources, kept, names, entries.keys() - kept.keys())
        problems += absent
    texts.update({page: (copy / page).read_text(encoding="utf-8") for page in written})
    targets = {name: function_page(name) for name in listed}
    linked = {page: _link(text, page, sources, targets, names, problems) for page, text in texts.items()}
    if problems:
        raise RefusedError("\n".join(problems))
    for page, text in linked.items():
        target = copy / page
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return pages
