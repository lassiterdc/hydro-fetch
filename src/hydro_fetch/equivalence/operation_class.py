"""Measure the operation class of an equivalence item from the calls its reachable code makes.

The measurement walks the stored texts in the order the lift execs them, supporting texts then the
item, starting at each top-level statement, and follows the functions the picker calls. Local
functions are identified by source path and name, and a bare name resolves to the binding in force
in the shared namespace when the call runs: a function definition, import or assignment replaces
whatever earlier binding the name had. Parameters, assignments, loop and with targets and
comprehension variables shadow builtins and earlier bindings. A helper that is defined and never
called is not part of the result.

A local function or a table-classified library function passed as a value is followed or recorded;
another library reference that is only referenced is not a call, except one passed as a call
argument: a library reference in argument position that is in neither the function table nor the
table's known values is an unknown call. A lambda value is an unknown call.

Library calls are classified by ``tests/equivalence/call_classes.toml``: functions by full dotted
name, with import aliases resolved, and methods by method name. Reducing builtins count as
reduction. The classes are elementwise, reduction and resampling. An item with an unknown call, or
with both a reduction and a resampling, is mixed.
"""

from __future__ import annotations

import ast
import builtins
import inspect
import textwrap
import tomllib
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any

from hydro_fetch.equivalence import lift_runner
from hydro_fetch.equivalence.corpus_record import RECORDS
from hydro_fetch.equivalence.lift_runner import Declaration
from hydro_fetch.markers import promotable

CLASSES = ("elementwise", "reduction", "resampling")
MIXED = "mixed"
CALL_CLASSES = f"{RECORDS}/call_classes.toml"

_Function = ast.FunctionDef | ast.AsyncFunctionDef
_BUILTIN_CLASSES: Mapping[str, str] = {
    "all": "reduction",
    "any": "reduction",
    "max": "reduction",
    "min": "reduction",
    "sum": "reduction",
}


@dataclass(frozen=True)
class CallClasses:
    """The library call classes: functions by full dotted name, methods by method name.

    ``values`` names library references that are known constants or type markers rather than
    functions, so passing one as a call argument is not an unknown call.
    """

    functions: Mapping[str, str]
    methods: Mapping[str, str]
    values: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Step:
    """One classified call: the legacy file and line, the looked-up name and its class."""

    path: str
    line: int
    call: str
    operation_class: str


@dataclass(frozen=True)
class UnknownCall:
    """One reachable call the class table does not classify."""

    path: str
    line: int
    call: str


@dataclass(frozen=True)
class Measurement:
    """The operation class of one item, its classified steps and its unknown calls."""

    operation_class: str
    steps: tuple[Step, ...]
    unknown_calls: tuple[UnknownCall, ...]


def _class_map(raw: Any, where: str) -> Mapping[str, str]:
    if not isinstance(raw, dict):
        raise ValueError(f"{where}: expected a table")
    result: dict[str, str] = {}
    for name, value in raw.items():
        if not isinstance(name, str) or not name:
            raise ValueError(f"{where}: a call name must be a non-empty string")
        if value not in CLASSES:
            raise ValueError(f"{where}: {name}: {value!r} is not one of {', '.join(CLASSES)}")
        result[name] = value
    return MappingProxyType(result)


def load_table(path: Path) -> CallClasses:
    """Read the library call classes from ``path``."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"{path}: {error}") from error
    extra = sorted(set(data) - {"functions", "methods", "values"})
    if extra:
        raise ValueError(f"{path}: unknown tables: {', '.join(extra)}")
    raw_values = data.get("values", [])
    if not isinstance(raw_values, list) or any(not isinstance(value, str) or not value for value in raw_values):
        raise ValueError(f"{path}: values: expected a list of non-empty strings")
    return CallClasses(
        _class_map(data.get("functions", {}), f"{path}: functions"),
        _class_map(data.get("methods", {}), f"{path}: methods"),
        frozenset(raw_values),
    )


def _argument_names(arguments: ast.arguments) -> set[str]:
    names = {argument.arg for argument in [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]}
    if arguments.vararg is not None:
        names.add(arguments.vararg.arg)
    if arguments.kwarg is not None:
        names.add(arguments.kwarg.arg)
    return names


def _nested_defs(statements: Iterable[ast.stmt]) -> dict[str, _Function]:
    found: dict[str, _Function] = {}

    def visit(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, _Function):
                found[child.name] = child
            elif not isinstance(child, ast.ClassDef | ast.Lambda):
                visit(child)

    for statement in statements:
        if isinstance(statement, _Function):
            found[statement.name] = statement
        elif not isinstance(statement, ast.ClassDef | ast.Lambda):
            visit(statement)
    return found


def _picker_function(picker: Callable[..., Any]) -> _Function:
    try:
        source = textwrap.dedent(inspect.getsource(picker))
    except (OSError, TypeError) as error:
        raise ValueError(f"the picker {picker!r}: its source cannot be read") from error
    tree = ast.parse(source)
    node = tree.body[0]
    if not isinstance(node, _Function):
        raise ValueError(f"the picker {picker!r}: its source is not a function")
    return node


def _calls_in(nodes: Iterable[ast.AST]) -> Iterator[ast.Call]:
    for node in nodes:
        if isinstance(node, _Function | ast.Lambda):
            continue
        if isinstance(node, ast.Call):
            yield node
        yield from _calls_in(ast.iter_child_nodes(node))


def _string_key(node: ast.AST) -> str | None:
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
        return node.slice.value
    return None


def _picker_aliases(node: _Function) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for statement in ast.walk(node):
        if (
            isinstance(statement, ast.Assign)
            and len(statement.targets) == 1
            and isinstance(statement.targets[0], ast.Name)
            and (key := _string_key(statement.value)) is not None
        ):
            aliases[statement.targets[0].id] = key
    return aliases


def _picker_call_name(func: ast.AST, aliases: Mapping[str, str]) -> str | None:
    if isinstance(func, ast.Name):
        return aliases.get(func.id, func.id)
    return _string_key(func)


def _attribute_chain(node: ast.Attribute) -> tuple[str | None, list[str]]:
    attrs = [node.attr]
    value: ast.AST = node.value
    while isinstance(value, ast.Attribute):
        attrs.append(value.attr)
        value = value.value
    attrs.reverse()
    if isinstance(value, ast.Name):
        return value.id, attrs
    return None, attrs


@dataclass
class _Scope:
    path: str
    modules: dict[str, str]
    symbols: dict[str, str]
    nested: dict[str, tuple[str, _Function]] = field(default_factory=dict)
    variables: set[str] = field(default_factory=set)


class _Measurer:
    def __init__(self, texts: list[tuple[str, ast.Module]], classes: CallClasses) -> None:
        self.classes = classes
        self.defs_by_path: dict[str, dict[str, _Function]] = {}
        self.stems: dict[str, str] = {}
        for path, tree in texts:
            defs = self.defs_by_path.setdefault(path, {})
            for node in tree.body:
                if isinstance(node, _Function):
                    defs[node.name] = node
            self.stems.setdefault(Path(path).stem, path)
        self.functions: dict[str, tuple[str, _Function]] = {}
        self.modules: dict[str, str] = {}
        self.symbols: dict[str, str] = {}
        self.variables: set[str] = set()
        self.steps: dict[tuple[str, int, str], Step] = {}
        self.unknown_calls: dict[tuple[str, int, str], UnknownCall] = {}
        self.visited: set[tuple[Any, ...]] = set()

    def _symbol_local(self, target: str) -> tuple[str, _Function] | None:
        parts = target.split(".")
        for index in range(len(parts) - 1, 0, -1):
            module = ".".join(parts[:index])
            if module in self.stems:
                path = self.stems[module]
                node = self.defs_by_path.get(path, {}).get(".".join(parts[index:]))
                if node is not None:
                    return path, node
        return None

    def _record_step(self, path: str, line: int, call: str, operation_class: str) -> None:
        self.steps.setdefault((path, line, call), Step(path, line, call, operation_class))

    def _record_unknown(self, path: str, line: int, call: str) -> None:
        self.unknown_calls.setdefault((path, line, call), UnknownCall(path, line, call))

    def _clear_name(self, scope: _Scope, top_level: bool, name: str) -> None:
        scope.nested.pop(name, None)
        scope.modules.pop(name, None)
        scope.symbols.pop(name, None)
        scope.variables.discard(name)
        if top_level:
            self.functions.pop(name, None)
            self.modules.pop(name, None)
            self.symbols.pop(name, None)
            self.variables.discard(name)

    def _bind_function(self, scope: _Scope, top_level: bool, node: _Function) -> None:
        self._clear_name(scope, top_level, node.name)
        if top_level:
            self.functions[node.name] = (scope.path, node)
        else:
            scope.nested[node.name] = (scope.path, node)

    def _bind_import(self, scope: _Scope, top_level: bool, node: ast.Import) -> None:
        for alias in node.names:
            if alias.asname:
                name, target = alias.asname, alias.name
            else:
                name = target = alias.name.split(".")[0]
            self._clear_name(scope, top_level, name)
            scope.modules[name] = target

    def _bind_from(self, scope: _Scope, top_level: bool, node: ast.ImportFrom) -> None:
        if node.level or not node.module:
            return
        for alias in node.names:
            if alias.name == "*":
                continue
            name = alias.asname or alias.name
            self._clear_name(scope, top_level, name)
            scope.symbols[name] = f"{node.module}.{alias.name}"

    def _bind_value(self, scope: _Scope, top_level: bool, name: str, binding: tuple[str, Any] | None) -> None:
        self._clear_name(scope, top_level, name)
        if binding is not None and binding[0] == "local":
            if top_level:
                self.functions[name] = binding[1]
            else:
                scope.nested[name] = binding[1]
        elif binding is not None and binding[0] == "function":
            scope.symbols[name] = binding[1]
        else:
            scope.variables.add(name)

    def _bind_target(self, target: ast.AST, binding: tuple[str, Any] | None, scope: _Scope, top_level: bool) -> None:
        if isinstance(target, ast.Name):
            self._bind_value(scope, top_level, target.id, binding)
        elif isinstance(target, ast.Tuple | ast.List):
            for element in target.elts:
                self._bind_target(element, None, scope, top_level)
        elif isinstance(target, ast.Starred):
            self._bind_target(target.value, None, scope, top_level)
        else:
            self._visit(target, scope, False)

    def _callable_binding(self, resolved: tuple[str, Any]) -> tuple[str, Any] | None:
        return resolved if resolved[0] in ("local", "function") else None

    def _value_binding(self, value: ast.AST, scope: _Scope) -> tuple[str, Any] | None:
        if isinstance(value, ast.Name):
            return self._callable_binding(self._resolve_name(value.id, scope))
        if isinstance(value, ast.Attribute):
            base, _ = _attribute_chain(value)
            if base is not None and (base in scope.modules or base in scope.symbols):
                return self._callable_binding(self._resolve_attribute(value, scope))
        return None

    def seed_text(self, path: str, tree: ast.Module) -> None:
        scope = _Scope(path, self.modules, self.symbols, variables=self.variables)
        for statement in tree.body:
            self._visit(statement, scope, True)

    def seed_picker(self, picker: Callable[..., Any]) -> None:
        node = _picker_function(picker)
        aliases = _picker_aliases(node)
        for call in _calls_in(node.body):
            name = _picker_call_name(call.func, aliases)
            if name is None:
                continue
            found = self.functions.get(name)
            if found is not None:
                self._follow(*found)

    def _binding_signature(self) -> tuple[Any, ...]:
        return (
            tuple(sorted((name, path, node.lineno) for name, (path, node) in self.functions.items())),
            tuple(sorted(self.modules.items())),
            tuple(sorted(self.symbols.items())),
            tuple(sorted(self.variables)),
        )

    def _follow(self, path: str, node: _Function) -> None:
        key = (path, node.name, node.lineno, self._binding_signature())
        if key in self.visited:
            return
        self.visited.add(key)
        nested = {name: (path, nested_node) for name, nested_node in _nested_defs(node.body).items()}
        scope = _Scope(path, dict(self.modules), dict(self.symbols), nested, _argument_names(node.args))
        for statement in node.body:
            self._visit(statement, scope, False)

    def _visit(self, node: ast.AST, scope: _Scope, top_level: bool, in_argument: bool = False) -> None:
        if isinstance(node, _Function):
            self._bind_function(scope, top_level, node)
            return
        if isinstance(node, ast.ClassDef):
            for child in node.body:
                if not isinstance(child, _Function):
                    self._visit(child, scope, False)
            return
        if isinstance(node, ast.Import):
            self._bind_import(scope, top_level, node)
            return
        if isinstance(node, ast.ImportFrom):
            self._bind_from(scope, top_level, node)
            return
        if isinstance(node, ast.Assign):
            self._visit(node.value, scope, False)
            binding = self._value_binding(node.value, scope)
            for target in node.targets:
                self._bind_target(target, binding if isinstance(target, ast.Name) else None, scope, top_level)
            return
        if isinstance(node, ast.AnnAssign):
            if node.value is not None:
                self._visit(node.value, scope, False)
            binding = self._value_binding(node.value, scope) if node.value is not None else None
            self._bind_target(node.target, binding if isinstance(node.target, ast.Name) else None, scope, top_level)
            return
        if isinstance(node, ast.AugAssign):
            self._visit(node.value, scope, False)
            self._bind_target(node.target, None, scope, top_level)
            return
        if isinstance(node, ast.NamedExpr):
            self._visit(node.value, scope, False)
            self._bind_target(node.target, self._value_binding(node.value, scope), scope, top_level)
            return
        if isinstance(node, ast.For | ast.AsyncFor):
            self._visit(node.iter, scope, False)
            self._bind_target(node.target, None, scope, top_level)
            for child in [*node.body, *node.orelse]:
                self._visit(child, scope, top_level)
            return
        if isinstance(node, ast.With | ast.AsyncWith):
            for item in node.items:
                self._visit(item.context_expr, scope, False)
                if item.optional_vars is not None:
                    self._bind_target(item.optional_vars, None, scope, top_level)
            for child in node.body:
                self._visit(child, scope, top_level)
            return
        if isinstance(node, ast.ExceptHandler):
            if node.type is not None:
                self._visit(node.type, scope, False)
            if node.name:
                self._bind_value(scope, top_level, node.name, None)
            for child in node.body:
                self._visit(child, scope, top_level)
            return
        if isinstance(node, ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp):
            local = _Scope(
                scope.path, dict(scope.modules), dict(scope.symbols), dict(scope.nested), set(scope.variables)
            )
            for generator in node.generators:
                self._visit(generator.iter, scope, False, in_argument)
                self._bind_target(generator.target, None, local, False)
                for condition in generator.ifs:
                    self._visit(condition, local, False, in_argument)
            if isinstance(node, ast.DictComp):
                self._visit(node.key, local, False, in_argument)
                self._visit(node.value, local, False, in_argument)
            else:
                self._visit(node.elt, local, False, in_argument)
            return
        if isinstance(node, ast.Lambda):
            self._record_unknown(scope.path, node.lineno, "lambda")
            local = _Scope(
                scope.path,
                scope.modules,
                scope.symbols,
                dict(scope.nested),
                set(scope.variables) | _argument_names(node.args),
            )
            self._visit(node.body, local, False)
            return
        if isinstance(node, ast.Call):
            self._classify_call(node, scope)
            for argument in node.args:
                self._visit(argument, scope, False, True)
            for keyword in node.keywords:
                self._visit(keyword.value, scope, False, True)
            self._walk_callee(node.func, scope, in_argument)
            return
        if isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load):
                self._reference_name(node, scope, in_argument)
            return
        if isinstance(node, ast.Attribute):
            self._reference_attribute(node, scope, in_argument)
            return
        for child in ast.iter_child_nodes(node):
            self._visit(child, scope, top_level, in_argument)

    def _walk_callee(self, func: ast.AST, scope: _Scope, in_argument: bool) -> None:
        if isinstance(func, ast.Name):
            return
        if isinstance(func, ast.Attribute):
            base, _ = _attribute_chain(func)
            if base is not None and (base in scope.modules or base in scope.symbols):
                return
        self._visit(func, scope, False, in_argument)

    def _record_function_reference(self, dotted: str, path: str, line: int, in_argument: bool) -> None:
        operation_class = self.classes.functions.get(dotted)
        if operation_class is not None:
            self._record_step(path, line, dotted, operation_class)
        elif in_argument and dotted not in self.classes.values:
            self._record_unknown(path, line, dotted)

    def _reference_name(self, node: ast.Name, scope: _Scope, in_argument: bool) -> None:
        resolved = self._resolve_name(node.id, scope)
        if resolved[0] == "local":
            self._follow(*resolved[1])
        elif resolved[0] == "function":
            self._record_function_reference(resolved[1], scope.path, node.lineno, in_argument)
        elif resolved[0] == "builtin":
            operation_class = _BUILTIN_CLASSES.get(resolved[1])
            if operation_class is not None:
                self._record_step(scope.path, node.lineno, resolved[1], operation_class)

    def _reference_attribute(self, node: ast.Attribute, scope: _Scope, in_argument: bool) -> None:
        if isinstance(node.ctx, ast.Load):
            base, _ = _attribute_chain(node)
            if base is not None and (base in scope.modules or base in scope.symbols):
                resolved = self._resolve_attribute(node, scope)
                if resolved[0] == "local":
                    self._follow(*resolved[1])
                else:
                    self._record_function_reference(resolved[1], scope.path, node.lineno, in_argument)
                return
        self._visit(node.value, scope, False, in_argument)

    def _classify_call(self, call: ast.Call, scope: _Scope) -> None:
        func = call.func
        if isinstance(func, ast.Name):
            self._apply(self._resolve_name(func.id, scope), scope.path, call.lineno)
        elif isinstance(func, ast.Attribute):
            self._apply(self._resolve_attribute(func, scope), scope.path, call.lineno)
        else:
            self._record_unknown(scope.path, call.lineno, ast.unparse(func))

    def _apply(self, resolved: tuple[str, Any], path: str, line: int) -> None:
        kind, value = resolved
        if kind == "local":
            local_path, node = value
            self._follow(local_path, node)
        elif kind == "function":
            operation_class = self.classes.functions.get(value)
            if operation_class is None:
                self._record_unknown(path, line, value)
            else:
                self._record_step(path, line, value, operation_class)
        elif kind == "method":
            operation_class = self.classes.methods.get(value)
            if operation_class is None:
                self._record_unknown(path, line, value)
            else:
                self._record_step(path, line, value, operation_class)
        elif kind == "builtin":
            operation_class = _BUILTIN_CLASSES.get(value)
            if operation_class is not None:
                self._record_step(path, line, value, operation_class)
        elif kind in ("unknown", "value"):
            self._record_unknown(path, line, value)

    def _resolve_name(self, name: str, scope: _Scope) -> tuple[str, Any]:
        if name in scope.variables:
            return "value", name
        if name in scope.nested:
            return "local", scope.nested[name]
        if name in scope.modules:
            return "function", scope.modules[name]
        if name in scope.symbols:
            target = scope.symbols[name]
            local = self._symbol_local(target)
            return ("local", local) if local is not None else ("function", target)
        if name in self.functions:
            return "local", self.functions[name]
        if name in self.variables:
            return "value", name
        if hasattr(builtins, name):
            return "builtin", name
        return "unknown", name

    def _resolve_attribute(self, node: ast.Attribute, scope: _Scope) -> tuple[str, Any]:
        base, attrs = _attribute_chain(node)
        if base is not None and base in scope.modules:
            module = scope.modules[base]
            if len(attrs) == 1 and module in self.stems:
                path = self.stems[module]
                defs = self.defs_by_path.get(path, {})
                if attrs[0] in defs:
                    return "local", (path, defs[attrs[0]])
            return "function", ".".join([module, *attrs])
        if base is not None and base in scope.symbols:
            full = ".".join([scope.symbols[base], *attrs])
            local = self._symbol_local(full)
            return ("local", local) if local is not None else ("function", full)
        return "method", attrs[-1]

    def measurement(self) -> Measurement:
        steps = tuple(sorted(self.steps.values(), key=lambda step: (step.path, step.line, step.call)))
        unknown = tuple(sorted(self.unknown_calls.values(), key=lambda call: (call.path, call.line, call.call)))
        classes = {step.operation_class for step in steps}
        if unknown or {"reduction", "resampling"} <= classes:
            overall = MIXED
        elif "reduction" in classes:
            overall = "reduction"
        elif "resampling" in classes:
            overall = "resampling"
        else:
            overall = "elementwise"
        return Measurement(overall, steps, unknown)


@promotable("equivalence")
def measure(
    root: Path,
    declaration: Declaration,
    picker: Callable[..., Any],
    *,
    table: Path | None = None,
) -> Measurement:
    """Measure the operation class of ``declaration`` from the calls its reachable code makes.

    Every text's top-level statements run in the lift's exec order (supporting texts then the item)
    over one shared namespace, and the functions ``picker`` calls are followed after them. Calls
    into local functions are identified by source path and name; calls into libraries are looked up
    in ``table`` (default ``root/tests/equivalence/call_classes.toml``). The stored text is read, or
    the adapted copy when the declaration declares one and the copy exists, exactly as the lift
    runs it.
    """
    keys = (*declaration.supporting, declaration.item)
    reads, _ = lift_runner._read_texts(root, keys, use_adapted=declaration.adapted)
    texts: list[tuple[str, ast.Module]] = []
    for item, running in reads:
        try:
            tree = ast.parse("\n" * (item.first - 1) + running, item.path)
        except SyntaxError as error:
            raise ValueError(f"{item.key}: the text does not parse as Python: {error}") from error
        texts.append((item.path, tree))
    classes = load_table(table if table is not None else root / CALL_CLASSES)
    measurer = _Measurer(texts, classes)
    for path, tree in texts:
        measurer.seed_text(path, tree)
    measurer.seed_picker(picker)
    return measurer.measurement()
