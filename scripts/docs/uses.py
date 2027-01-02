"""What the roots of an entry use, and the calls that cannot be followed.

The package is read with `ast` and not run. A unit is a function, a class or a constant of the
package; a method counts as a unit where it is a root itself. A unit uses every unit it names, and
for a method name every class of the package that has a method of that name. `Uses.follow` gives
the code of the roots of an entry, what they use directly and what is below that.

A function held in a variable, or fetched by a name worked out at run time, cannot be followed.
`docs/calls.yaml` gives each such call its possible functions, with one row:

    - in: hydro_fetch.delivery.deliver._applied      # the function the call stands in
      call: option.function(series)                  # the call
      functions: [hydro_fetch.delivery.changes.hold] # or one of the three below
      # options_of: [delivery]     every option the registry has of that owner
      # formats: reader            the reader, or writer, of every delivery form
      # from_caller: REASON        the function comes from the caller, which names it

`Observed` says which of the calls that happened are missing, as `check_env/observe.py` records them:
in this process with `observed_calls`, or in the processes of a documentation step.
"""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

import passages
import reference
import yaml
from check_env import observe

CALLS = Path("docs", "calls.yaml")
_KINDS = ("options_of", "formats", "functions", "from_caller")
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_SCOPES = (*_FUNCTIONS, ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
# Methods that run because their class is used to make an object.
_CONSTRUCTION = ("__init__", "__new__", "__post_init__")
# A field that holds a function may carry the name of a method of a built-in value, as `values` does.
_BUILT_IN = frozenset(name for kind in (dict, list, set, str, bytes, tuple) for name in dir(kind))


class Followed(NamedTuple):
    """The roots of an entry and what they use, each with the digest of its code."""

    code: dict[str, str]
    uses: dict[str, str]
    below: dict[str, str]
    # Calls on the way that have no row, each as `function: call`.
    unlisted: list[str]


@dataclass
class _Module:
    name: str
    path: Path
    tree: ast.Module
    package: bool
    # Each name of the module with the dotted name it stands for.
    bindings: dict[str, str] = field(default_factory=dict)


@dataclass
class _Unit:
    name: str
    module: _Module
    kind: str
    nodes: list[ast.stmt]


@dataclass
class _Read:
    """What a piece of code names, and its calls that cannot be followed as (function, call)."""

    names: set[str] = field(default_factory=set)
    calls: set[tuple[str, str]] = field(default_factory=set)


def _statements(body: Iterable[ast.stmt]) -> Iterator[ast.stmt]:
    """The statements of a module, those under `if`, `try` and `with` included."""
    for node in body:
        if isinstance(node, ast.If | ast.Try | ast.With):
            for part in ("body", "orelse", "finalbody"):
                yield from _statements(getattr(node, part, []))
            for handler in getattr(node, "handlers", []):
                yield from _statements(handler.body)
        else:
            yield node


def _imports(node: ast.Import | ast.ImportFrom, module: _Module) -> Iterator[tuple[str, str]]:
    if isinstance(node, ast.Import):
        for alias in node.names:
            first = alias.name.partition(".")[0]
            yield (alias.asname, alias.name) if alias.asname else (first, first)
        return
    base = node.module or ""
    if node.level:
        parts = module.name.split(".")
        parts = parts[: len(parts) - node.level + module.package]
        base = ".".join([*parts, base] if base else parts)
    for alias in node.names:
        yield alias.asname or alias.name, f"{base}.{alias.name}"


def _locals(scope: ast.AST) -> set[str]:
    """The names a function or a comprehension binds itself, imports and inner definitions aside."""
    found: set[str] = set()
    if isinstance(scope, (*_FUNCTIONS, ast.Lambda)):
        arguments = scope.args
        every = [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs, arguments.vararg, arguments.kwarg]
        found.update(argument.arg for argument in every if argument is not None)
    pending = list(ast.iter_child_nodes(scope))
    while pending:
        node = pending.pop()
        if isinstance(node, (*_SCOPES, ast.ClassDef)):
            continue
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            found.add(node.id)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            found.add(node.name)
        pending += ast.iter_child_nodes(node)
    return found


class Uses:
    """The units of the package of `sources`, and the rows of `docs/calls.yaml`."""

    def __init__(self, sources: reference.Sources | None = None, calls: list | None = None) -> None:
        self.sources = sources or reference._of_package()
        if calls is None:
            path = self.sources.root / CALLS
            calls = (yaml.safe_load(path.read_text(encoding="utf-8")) or []) if path.is_file() else []
        self.modules: dict[str, _Module] = {}
        self.units: dict[str, _Unit] = {}
        self.methods: dict[str, set[str]] = {}
        self.fields: set[str] = set()
        # What the methods of each class assign on `self`.
        self.assigned: dict[str, set[str]] = {}
        self._reads: dict[str, _Read] = {}
        self._index()
        self.rows: dict[tuple[str, str], tuple[set[str], str | None]] = {}
        self.row_problems: list[str] = []
        for row in calls:
            self._row(row)

    # The index of the package.

    def _index(self) -> None:
        top = Path(self.sources.search_path).resolve()
        for path in sorted((top / self.sources.package).rglob("*.py")):
            parts = path.relative_to(top).with_suffix("").parts
            package = parts[-1] == "__init__"
            name = ".".join(parts[:-1] if package else parts)
            module = self.modules[name] = _Module(name, path, ast.parse(path.read_bytes()), package)
            for node in _statements(module.tree.body):
                self._define(module, node)

    def _define(self, module: _Module, node: ast.stmt) -> None:
        if isinstance(node, ast.Import | ast.ImportFrom):
            module.bindings.update(_imports(node, module))
            return
        if isinstance(node, (*_FUNCTIONS, ast.ClassDef)):
            kind, names = "class" if isinstance(node, ast.ClassDef) else "function", [node.name]
        elif isinstance(node, ast.Assign | ast.AnnAssign | ast.AugAssign | ast.TypeAlias):
            targets = node.targets if isinstance(node, ast.Assign) else [getattr(node, "target", None)]
            targets = [node.name] if isinstance(node, ast.TypeAlias) else targets
            kind = "constant"
            # `TABLE[key] = function` adds to the table, so it is part of it.
            names = [
                found.id
                for target in targets
                for found in ast.walk(target)
                if isinstance(found, ast.Name) and not found.id.startswith("__")
            ]
        else:
            return
        for name in names:
            full = f"{module.name}.{name}"
            module.bindings[name] = full
            if full in self.units:
                self.units[full].nodes.append(node)
            else:
                self.units[full] = _Unit(full, module, kind, [node])
        if isinstance(node, ast.ClassDef):
            full = f"{module.name}.{node.name}"
            for member in _statements(node.body):
                if isinstance(member, _FUNCTIONS):
                    method = f"{full}.{member.name}"
                    if method in self.units:
                        self.units[method].nodes.append(member)
                    else:
                        self.units[method] = _Unit(method, module, "method", [member])
                    if not member.name.startswith("__"):
                        self.methods.setdefault(member.name, set()).add(full)
                    self.assigned.setdefault(full, set()).update(
                        found.attr
                        for found in ast.walk(member)
                        if isinstance(found, ast.Attribute)
                        and isinstance(found.ctx, ast.Store)
                        and isinstance(found.value, ast.Name)
                        and found.value.id == "self"
                    )
                elif (
                    isinstance(member, ast.AnnAssign)
                    and isinstance(member.target, ast.Name)
                    and "Callable" in ast.unparse(member.annotation)
                ):
                    self.fields.add(member.target.id)

    def resolve(self, dotted: str, seen: frozenset[str] = frozenset()) -> str | None:
        """The unit or module that a dotted name stands for, through imports."""
        if dotted in self.units or dotted in self.modules:
            return dotted
        head, _, last = dotted.rpartition(".")
        if not head or dotted in seen:
            return None
        owner = self.resolve(head, seen | {dotted})
        if owner in self.modules:
            target = self.modules[owner].bindings.get(last)
            return None if target is None or target == dotted else self.resolve(target, seen | {dotted})
        found = f"{owner}.{last}"
        return found if found in self.units else None

    # Reading a piece of code.

    def _walk(
        self,
        node: ast.AST,
        module: _Module,
        found: _Read,
        where: str,
        owner: str | None,
        scopes: tuple[set[str], ...] = (),
        imported: dict[str, str] | None = None,
    ) -> None:
        """Collect what `node` names. `where` is the function it stands in, `owner` its class."""
        imported = {} if imported is None else imported
        if isinstance(node, ast.Import | ast.ImportFrom):
            imported.update(_imports(node, module))
            for _, target in _imports(node, module):
                self._name(self.resolve(target), found)
            return
        if isinstance(node, ast.ClassDef):
            owner = f"{module.name}.{node.name}" if not scopes else owner
            where = owner if not scopes else where
        elif isinstance(node, _SCOPES):
            if isinstance(node, _FUNCTIONS):
                if not scopes:
                    where = f"{owner}.{node.name}" if owner else f"{module.name}.{node.name}"
                imported = dict(imported)
                for inner in ast.walk(node):
                    if isinstance(inner, ast.Import | ast.ImportFrom):
                        imported.update(_imports(inner, module))
            scopes = (*scopes, _locals(node))
        local = any(isinstance(node, ast.Name) and node.id in names for names in scopes)

        def standing(name: str) -> str | None:
            """What a plain name stands for here, or nothing."""
            if any(name in names for names in scopes) and name not in imported:
                return None
            target = imported.get(name) or module.bindings.get(name)
            return self.resolve(target) if target else None

        if isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load) and not local:
                self._name(standing(node.id), found)
        elif isinstance(node, ast.Attribute):
            chain, base = [node.attr], node.value
            while isinstance(base, ast.Attribute):
                chain.append(base.attr)
                base = base.value
            chain.reverse()
            target = standing(base.id) if isinstance(base, ast.Name) else None
            while chain and target in self.modules:
                target = self.resolve(f"{target}.{chain.pop(0)}")
            self._name(target, found)
            own = isinstance(base, ast.Name) and base.id in ("self", "cls") and owner and chain
            if own and f"{owner}.{chain[0]}" in self.units:
                self._name(owner, found)
                chain = chain[1:]
            for name in chain:
                found.names.update(self.methods.get(name, ()))
        elif isinstance(node, ast.Call):
            self._call(node, module, found, where, owner, scopes, imported)
        for child in ast.iter_child_nodes(node):
            self._walk(child, module, found, where, owner, scopes, imported)

    def _name(self, target: str | None, found: _Read) -> None:
        if target in self.units:
            unit = self.units[target]
            # A method named through its class counts as the class.
            found.names.add(target.rpartition(".")[0] if unit.kind == "method" else target)

    def _call(
        self,
        node: ast.Call,
        module: _Module,
        found: _Read,
        where: str,
        owner: str | None,
        scopes: tuple[set[str], ...],
        imported: dict[str, str],
    ) -> None:
        called = node.func
        if isinstance(called, ast.Name):
            if called.id == "cls" and owner:
                found.names.add(owner)
                return
            held = called.id not in imported and any(called.id in names for names in scopes)
        elif isinstance(called, ast.Attribute):
            # A function of the package, or of an imported library, is no held one.
            base = called.value
            while isinstance(base, ast.Attribute):
                base = base.value
            named = isinstance(base, ast.Name) and (base.id in imported or base.id in module.bindings)
            held = called.attr in self.fields - _BUILT_IN and called.attr not in self.methods and not named
            if isinstance(called.value, ast.Name) and called.value.id == "self" and owner:
                held = held or self._assigned(owner, called.attr)
        elif isinstance(called, ast.Call) and ast.unparse(called) == "type(self)" and owner:
            found.names.add(owner)
            return
        else:
            held = True
        if held:
            found.calls.add((where, ast.unparse(node)))

    def _assigned(self, owner: str, attribute: str) -> bool:
        """Whether `self.attribute` of the class `owner` is what a method assigned, and no method."""
        pending, seen = [owner], set()
        assigned = False
        while pending:
            name = pending.pop()
            if name in seen or name not in self.units:
                continue
            seen.add(name)
            if f"{name}.{attribute}" in self.units:
                return False
            assigned = assigned or attribute in self.assigned.get(name, ())
            unit = self.units[name]
            for node in unit.nodes:
                for base in getattr(node, "bases", ()):
                    target = unit.module.bindings.get(ast.unparse(base).partition(".")[0])
                    if target:
                        dotted = ".".join([target, *ast.unparse(base).split(".")[1:]])
                        pending.append(self.resolve(dotted) or "")
        return assigned

    def read(self, name: str) -> _Read:
        """What the unit `name` names and which of its calls cannot be followed."""
        if name not in self._reads:
            unit, found = self.units[name], _Read()
            owner = name.rpartition(".")[0] if unit.kind == "method" else None
            for node in unit.nodes:
                self._walk(node, unit.module, found, name, owner)
            found.names.discard(name)
            self._reads[name] = found
        return self._reads[name]

    def _script(self, path: str, source: str) -> _Read:
        """A script outside the package, which counts as a whole."""
        module = _Module(path, Path(path), ast.parse(source), False)
        for node in _statements(module.tree.body):
            if isinstance(node, ast.Import | ast.ImportFrom):
                module.bindings.update(_imports(node, module))
        found = _Read()
        self._walk(module.tree, module, found, path, None)
        return found

    # The rows of `docs/calls.yaml`.

    def _row(self, row: object) -> None:
        kinds = [kind for kind in _KINDS if isinstance(row, dict) and kind in row]
        if not isinstance(row, dict) or set(row) != {"in", "call", *kinds} or len(kinds) != 1:
            self.row_problems.append(f"calls.yaml: a row has `in`, `call` and one of {', '.join(_KINDS)}: {row}")
            return
        where, kind, value = str(row["in"]), kinds[0], row[kinds[0]]
        label = f"calls.yaml: {where}: {row['call']}"
        try:
            call = ast.unparse(ast.parse(str(row["call"]), mode="eval"))
        except SyntaxError:
            self.row_problems.append(f"{label}: the call is no Python")
            return
        targets: list[str] = []
        reason = None
        if kind == "from_caller":
            if isinstance(value, str) and value.strip():
                reason = value
            else:
                self.row_problems.append(f"{label}: `from_caller` needs its reason")
        elif kind == "functions":
            targets = [str(name) for name in value or ()]
        elif kind == "options_of":
            decisions = self.sources.registry.decisions.values()
            for system in value or ():
                options = [
                    option.implementation.replace(":", ".")
                    for decision in decisions
                    if decision.owner == system
                    for option in decision.options.values()
                    if option.implementation
                ]
                if not options:
                    self.row_problems.append(f"{label}: the registry has no option of `{system}`")
                targets += options
        elif value in ("reader", "writer"):
            targets = [getattr(form, value).replace(":", ".") for form in self.sources.profile.formats.values()]
        else:
            self.row_problems.append(f"{label}: `formats` is `reader` or `writer`")
        units = set()
        for target in targets:
            unit = self.resolve(target)
            if unit in self.units:
                units.add(unit)
            else:
                self.row_problems.append(f"{label}: the package has no function `{target}`")
        if reason is None and not units:
            self.row_problems.append(f"{label}: the row names no function")
        if (where, call) in self.rows:
            self.row_problems.append(f"{label}: the call has two rows")
        self.rows[where, call] = (units, reason)

    def stale_rows(self) -> list[str]:
        """The rows whose call the code does not have."""
        calls: set[tuple[str, str]] = set()
        for name, unit in self.units.items():
            if unit.kind != "method":
                calls |= self.read(name).calls
        # A call in a script stands in `path`, or in `path.function`.
        for path in {found[1] for where, _ in self.rows if (found := re.match(r"(.+?\.py)(?:\.|$)", where))}:
            file = self.sources.root / path
            if file.is_file():
                calls |= self._script(path, file.read_text(encoding="utf-8")).calls
        return [
            f"calls.yaml: {where}: {call}: there is no such call"
            for where, call in self.rows
            if (where, call) not in calls
        ]

    # Following.

    def _next(self, found: _Read, unlisted: set[str]) -> set[str]:
        """What is named, with the functions the rows give the calls."""
        names = set(found.names)
        for where, call in found.calls:
            if (where, call) in self.rows:
                names |= self.rows[where, call][0]
            else:
                unlisted.add(f"{where}: {call}")
        return names

    def _unit_digest(self, name: str) -> str:
        return reference.digest(self.units[name].nodes)

    def follow(self, roots: Iterable[reference.Root]) -> Followed:
        """The code of the roots, what they use directly and what is below."""
        code: dict[str, str] = {}
        started: set[str] = set()
        direct: set[str] = set()
        unlisted: set[str] = set()
        for root in roots:
            code[root.name] = reference._digest(root.source)
            if root.name.endswith(".py"):
                direct |= self._next(self._script(root.name, root.source), unlisted)
                continue
            # A function inside a function belongs to the outer one.
            unit = self.resolve(root.name.partition(".<locals>")[0])
            if unit in self.units:
                started.add(unit)
                direct |= self._next(self.read(unit), unlisted)
        direct -= started
        below: set[str] = set()
        pending = list(direct)
        while pending:
            new = self._next(self.read(pending.pop()), unlisted) - direct - started - below
            below |= new
            pending += new
        return Followed(
            code,
            {name: self._unit_digest(name) for name in sorted(direct)},
            {name: self._unit_digest(name) for name in sorted(below)},
            sorted(unlisted),
        )

    def held(self, name: str) -> set[str]:
        """What a function may call: what it names and its rows give, and what the constants and the
        class bodies among these name."""
        found = self._next(self.read(name), set())
        pending = list(found)
        while pending:
            unit = self.units[pending.pop()]
            if unit.kind == "constant":
                more = self._next(self.read(unit.name), set())
            elif unit.kind == "class":
                body = _Read()
                for node in unit.nodes:
                    for part in (*node.decorator_list, *node.bases, *node.body):
                        if not isinstance(part, _FUNCTIONS):
                            self._walk(part, unit.module, body, unit.name, unit.name)
                        else:
                            for decorator in part.decorator_list:
                                self._walk(decorator, unit.module, body, unit.name, unit.name)
                more = body.names
            else:
                continue
            new = more - found
            found |= new
            pending += new
        return found


def check(found: Iterable[passages.Passage], uses: Uses | None = None) -> list[str]:
    """What is wrong with what the passages rely on and with the rows of the calls."""
    uses = uses or Uses()
    entries, problems = reference.collect(uses.sources)
    problems = [*problems, *uses.row_problems, *uses.stale_rows()]
    unlisted: set[str] = set()
    for passage in found:
        for name in passage.relies:
            kind, _, path = name.partition(":")
            where = f"{passage.page}:{passage.line}: passage `{passage.name}`"
            if kind in ("script", "file"):
                file = uses.sources.root / path
                if not file.is_file():
                    problems.append(f"{where}: there is no file `{path}`")
                elif kind == "script":
                    root = reference.Root(path, file.read_text(encoding="utf-8"))
                    unlisted.update(uses.follow([root]).unlisted)
            elif name not in entries:
                problems.append(f"{where}: there is no entry `{name}`")
            else:
                unlisted.update(uses.follow(entries[name].roots).unlisted)
    return problems + [f"{call}: the call has no row in calls.yaml" for call in sorted(unlisted)]


# The calls that really happen.


@dataclass
class Observed:
    """Calls between functions of the package: the one called, and those that led to it, nearest first."""

    uses: Uses
    calls: set[tuple[str, tuple[str, ...], bool]] = field(default_factory=set)
    # Every function that ran outside an import, also one that no function of the package called.
    reached: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        self.package = str(Path(self.uses.sources.search_path).resolve() / self.uses.sources.package)
        self._spans: dict[str, list[tuple[int, int, str]]] = {}
        for name, unit in self.uses.units.items():
            path = str(unit.module.path.relative_to(self.package))
            for node in unit.nodes:
                first = min([node.lineno, *(item.lineno for item in getattr(node, "decorator_list", []))])
                self._spans.setdefault(path, []).append((first, node.end_lineno, name))

    def _unit(self, frame: observe.Frame) -> str | None:
        """The narrowest unit around a function of the record, or nothing."""
        path, line, _ = frame
        spans = self._spans.get(path, ())
        around = [(last - first, name) for first, last, name in spans if first <= line <= last]
        return min(around)[1] if around else None

    def add(self, callee: observe.Frame, callers: Iterable[observe.Frame], generator: bool) -> None:
        """Take one call of the recorder."""
        unit = self._unit(callee)
        if unit is None:
            return
        outer = []
        for frame in callers:
            name = self._unit(frame)
            if name is None:
                return  # code that runs at import
            if name != unit:
                outer.append(name)
        # A lambda that runs while its function does, also when it was handed further down, is that
        # function's own code and no call of it.
        if callee[2] == "<lambda>" and any(self._unit(frame) == unit for frame in callers):
            return
        self.reached.add(unit)
        if outer:
            self.calls.add((unit, tuple(outer), generator))

    def _overrides(self, callee: str, caller: str) -> bool:
        """Whether a method of `caller`'s class, called on `self`, reached the one of a subclass."""
        owner, _, method = callee.rpartition(".")
        base = caller.rpartition(".")[0]
        if f"{base}.{method}" not in self.uses.units or owner not in self.uses.units:
            return False
        unit = self.uses.units[owner]
        return any(
            self.uses.resolve(unit.module.bindings.get(ast.unparse(parent), "")) == base
            for node in unit.nodes
            for parent in getattr(node, "bases", ())
        )

    def read(self, folder: Path) -> None:
        """Take the calls that the processes of a run have written into `folder`."""
        path = folder / observe.FILE
        if path.is_file():
            with path.open(encoding="utf-8") as lines:
                for line in lines:
                    self.add(*json.loads(line))

    def unlisted(self) -> list[str]:
        """The calls that neither the code of the caller names nor a row gives it."""
        held: dict[str, set[str]] = {}

        def holds(caller: str, callee: str) -> bool:
            if caller not in held:
                held[caller] = self.uses.held(caller)
            owner = callee.rpartition(".")[0]
            return callee in held[caller] or (self.uses.units[callee].kind == "method" and owner in held[caller])

        found = set()
        for callee, callers, generator in self.calls:
            caller = callers[0]
            unit = self.uses.units[caller]
            # A call inside one unit or one class.
            own = callee.rpartition(".")[0] if self.uses.units[callee].kind == "method" else callee
            if own == caller or own == (caller.rpartition(".")[0] if unit.kind == "method" else caller):
                continue
            if holds(caller, callee) or self._overrides(callee, caller):
                continue
            # A function handed on is named further out; a generator starts where it is first used.
            handed = any(where == caller and reason is not None for (where, _), (_, reason) in self.uses.rows.items())
            if (handed or generator) and any(holds(outer, callee) for outer in callers[1:]):
                continue
            found.add(f"{caller} calls {callee}")
        return sorted(found)


@contextmanager
def observed_calls(uses: Uses | None = None) -> Iterator[Observed]:
    """Record which functions of the package call each other while the block runs."""
    observed = Observed(uses or Uses())
    stop = observe.record(observed.package, observed.add)
    try:
        yield observed
    finally:
        stop()
