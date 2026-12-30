"""Run a stored legacy text with declared names, cases and stand-ins to get the old value.

A declaration has three parts: ``prepare`` returns the names the legacy text needs and, where needed,
stand-ins for outside objects by dotted name; the decorated test function is the picker and turns the
finished namespace into named outputs; and each named case gives plain values and a builder that turns
them into objects or files. Every old value carries five digests: the texts that ran, ``prepare``, the
picker, the case (its plain values and the source of ``build``), and the environment.
"""

from __future__ import annotations

import ast
import builtins
import copy
import difflib
import dis
import hashlib
import importlib
import importlib.util
import inspect
import os
import subprocess
import sys
import tempfile
import textwrap
import types
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from hydro_fetch.equivalence import register
from hydro_fetch.equivalence.corpus_record import Item, parse_key
from hydro_fetch.equivalence.environment import identity
from hydro_fetch.equivalence.extraction_store import text_path
from hydro_fetch.markers import promotable

_OPTIMIZED = 0x0001  # set on function code, clear on module and class bodies
_LOADS = {"LOAD_NAME", "LOAD_GLOBAL", "LOAD_FROM_DICT_OR_GLOBALS"}
_UNSET = object()


class LiftError(Exception):
    """A lift that was refused, or whose legacy text ended the process."""


@dataclass(frozen=True)
class Case:
    """One named set of plain input values and the builder that turns them into objects or files."""

    values: Callable[[], Any]
    build: Callable[[Any, Path], Any]


@dataclass(frozen=True)
class Digests:
    """The five digests that tie an old value to everything that produced it."""

    texts: str
    prepare: str
    picker: str
    case: str
    environment: str


@dataclass(frozen=True)
class Declaration:
    """One legacy item, its supporting items, its named cases and its preparation.

    ``lines`` names the ranges of lines this comparison covers; empty means the lines the
    register row keeps for itself (every line no part names).
    """

    item: str
    supporting: tuple[str, ...]
    cases: Mapping[str, Case]
    adapted: bool
    prepare: Callable[..., Any]
    lines: tuple[tuple[int, int], ...] = ()


@dataclass(frozen=True)
class OldSide:
    """The old side: named outputs, a fresh build of the inputs, and the five digests."""

    outputs: Mapping[str, Any]
    build: Callable[[Path], Any]
    digests: Digests


def _empty_values() -> dict[str, Any]:
    return {}


def _empty_build(values: Any, folder: Path) -> dict[str, Any]:
    return {}


def lift(
    item: str,
    supporting: Iterable[str] = (),
    cases: Mapping[str, Case] | None = None,
    adapted: bool = False,
    lines: Iterable[Iterable[int]] | None = (),
) -> Callable[[Callable[..., Any]], Declaration]:
    """Declare the legacy item and its ``prepare`` function."""
    chosen = dict(cases) if cases is not None else {"default": Case(_empty_values, _empty_build)}
    if not chosen:
        raise LiftError("a declaration needs at least one named case")
    try:
        chosen_lines = register.line_ranges(lines)
    except ValueError as error:
        raise LiftError(f"{item}: {error}") from error

    def decorate(function: Callable[..., Any]) -> Declaration:
        return Declaration(item, tuple(supporting), chosen, adapted, function, chosen_lines)

    return decorate


def _function(function: Callable[..., Any]) -> Callable[..., Any]:
    if isinstance(function, staticmethod | classmethod):
        function = function.__func__
    return getattr(function, "__func__", function)


def _parsed(function: Callable[..., Any]) -> ast.Module:
    """Parse a function's source without a top-level decorator or docstrings."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(_function(function))))
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            node.decorator_list = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) or len(node.body) < 2:
            continue
        head = node.body[0]
        if isinstance(head, ast.Expr) and isinstance(head.value, ast.Constant) and isinstance(head.value.value, str):
            del node.body[0]
    return tree


def _canonical(node: Any) -> str:
    """A form of a syntax tree without positions that does not depend on the Python version."""
    if isinstance(node, ast.AST):
        parts = []
        for name in node._fields:
            value = getattr(node, name, None)
            if value is None or value == []:
                continue
            parts.append(f"{name}={_canonical(value)}")
        return f"{type(node).__name__}({','.join(parts)})"
    if isinstance(node, list):
        return f"[{','.join(map(_canonical, node))}]"
    return repr(node)


def _plain_canonical(value: Any) -> str:
    """A deterministic text form of plain arrays, numbers and text."""
    if value is None:
        return "none"
    # numpy scalars subclass Python's numbers and strings, whose repr changed between numpy 1 and 2; read
    # the dtype and bytes instead so the same case gets one digest under every lock.
    if isinstance(value, np.generic):
        return f"scalar:{value.dtype.str}:{value.tobytes().hex()}"
    if isinstance(value, bool):
        return f"bool:{value}"
    if isinstance(value, int | float | complex):
        return f"{type(value).__name__}:{value!r}"
    if isinstance(value, str):
        return f"str:{value!r}"
    if isinstance(value, bytes):
        return f"bytes:{value.hex()}"
    if isinstance(value, np.ndarray):
        if type(value) is not np.ndarray:
            raise LiftError(f"case values must be plain arrays, numbers and text: {type(value).__name__}")
        if value.dtype.names is not None:
            raise LiftError("case values must be plain arrays, numbers and text: structured array")
        if value.dtype == object:
            elements = ",".join(_plain_canonical(item) for item in value.flat)
            return f"array:object:{list(value.shape)}:[{elements}]"
        body = hashlib.sha256(np.ascontiguousarray(value).tobytes()).hexdigest()
        return f"array:{value.dtype.str}:{list(value.shape)}:{body}"
    if isinstance(value, list | tuple):
        return f"{type(value).__name__}:[{','.join(_plain_canonical(item) for item in value)}]"
    if isinstance(value, Mapping):
        entries = sorted((_plain_canonical(key), _plain_canonical(item)) for key, item in value.items())
        return "dict:{" + ",".join(f"{key}={item}" for key, item in entries) + "}"
    if isinstance(value, set | frozenset):
        return f"{type(value).__name__}:{','.join(sorted(_plain_canonical(item) for item in value))}"
    raise LiftError(f"case values must be plain arrays, numbers and text: {type(value).__name__}")


def _module_definitions(function: Callable[..., Any], tree: ast.Module) -> list[str]:
    """Names the declaration reads that its own module defines by anything but an import."""
    module = sys.modules.get(function.__module__)
    if module is None:
        return []
    imported = {
        (alias.asname or alias.name).split(".")[0]
        for node in ast.walk(ast.parse(inspect.getsource(module)))
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in node.names
    }
    read = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
    bound = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
    bound |= {n.arg for n in ast.walk(tree) if isinstance(n, ast.arg)}
    definitions = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
    bound |= {n.name for top in tree.body for n in ast.walk(top) if n is not top and isinstance(n, definitions)}
    bound |= {n.name for n in ast.walk(tree) if isinstance(n, ast.ExceptHandler) and n.name}
    return sorted(name for name in read - imported - bound if name in vars(module))


def declaration_digest(function: Callable[..., Any]) -> str:
    """The digest of a function's parsed source. A function that reads its module's names is refused."""
    tree = _parsed(function)
    if own := _module_definitions(_function(function), tree):
        raise LiftError(f"the declaration reads names its module defines: {', '.join(own)}")
    return hashlib.sha256(_canonical(tree).encode()).hexdigest()


@promotable("equivalence")
def environment_digest() -> str:
    """Digest of the four facts that identify the environment this process runs in."""
    facts = identity().as_dict()
    return hashlib.sha256(_plain_canonical(facts).encode()).hexdigest()


def _choose_case(declaration: Declaration, name: str | None) -> tuple[str, Case]:
    if name is None:
        if len(declaration.cases) != 1:
            raise LiftError(f"{declaration.item}: declare which case: {', '.join(sorted(declaration.cases))}")
        name = next(iter(declaration.cases))
    if name not in declaration.cases:
        raise LiftError(f"{declaration.item}: unknown case {name!r}")
    return name, declaration.cases[name]


def _case_spec(case: Case) -> tuple[Any, str]:
    values = case.values()
    plain = _plain_canonical(values)
    source = declaration_digest(case.build)
    digest = hashlib.sha256(f"values\0{plain}\0build\0{source}".encode()).hexdigest()
    return values, digest


def _build_callable(values: Any, case: Case) -> Callable[[Path], Any]:
    def build(folder: Path) -> Any:
        return case.build(copy.deepcopy(values), folder)

    return build


def _prepared(prepare: Callable[..., Any], built: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    result = prepare(built)
    if isinstance(result, Mapping):
        return dict(result), {}
    if isinstance(result, tuple) and len(result) == 2:
        names, stand_ins = result
        if not isinstance(names, Mapping) or (stand_ins is not None and not isinstance(stand_ins, Mapping)):
            raise LiftError("prepare must return names and a mapping of stand-ins")
        return dict(names), dict(stand_ins or {})
    raise LiftError("prepare must return names, or names and stand-ins")


def _read_texts(root: Path, keys: Iterable[str], use_adapted: bool) -> tuple[list[tuple[Item, str]], str]:
    reads: list[tuple[Item, str]] = []
    entries: list[list[Any]] = []
    for key in keys:
        item = parse_key(key)
        target = text_path(root, item)
        if not target.is_file():
            raise LiftError(f"{item.key}: no stored text")
        stored = target.read_bytes().decode("utf-8-sig")
        running = stored
        adapted_text = None
        copy = text_path(root, item, ".adapted.txt")
        if use_adapted and copy.is_file():
            adapted_text = copy.read_bytes().decode("utf-8-sig")
            diff = text_path(root, item, ".diff")
            if not diff.is_file() or diff.read_bytes().decode("utf-8") != adapted_diff(stored, adapted_text):
                raise LiftError(f"{item.key}: the stored diff is not the difference between the two copies")
            running = adapted_text
        entry: list[Any] = [item.path, item.first, item.last, stored]
        if adapted_text is not None:
            entry.append(adapted_text)
        entries.append(entry)
        reads.append((item, running))
    digest = hashlib.sha256(_canonical(entries).encode()).hexdigest()
    return reads, digest


def _parse_texts(reads: Iterable[tuple[Item, str]], stand_ins: Mapping[str, Any]) -> list[tuple[str, ast.Module]]:
    texts = []
    for item, running in reads:
        tree = ast.parse("\n" * (item.first - 1) + running, item.path)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and any(alias.name == "*" for alias in node.names):
                module = node.module or ""
                if module not in stand_ins:
                    raise LiftError(f"{item.path}:{node.lineno}: a star import needs its module supplied as a stand-in")
        texts.append((item.path, tree))
    return texts


def _public_names(module: Any) -> set[str]:
    if isinstance(module, Mapping):
        return {str(name) for name in module}
    exported = getattr(module, "__all__", None)
    if exported is not None:
        return {str(name) for name in exported}
    attributes = getattr(module, "__dict__", None)
    if isinstance(attributes, Mapping):
        return {name for name in attributes if isinstance(name, str) and not name.startswith("_")}
    return {name for name in dir(module) if not name.startswith("_")}


def _star_modules(texts: Iterable[tuple[str, ast.Module]]) -> set[str]:
    modules: set[str] = set()
    for _, tree in texts:
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and any(alias.name == "*" for alias in node.names):
                modules.add(node.module or "")
    return modules


def _star_names(texts: Iterable[tuple[str, ast.Module]], stand_ins: Mapping[str, Any]) -> set[str]:
    return {name for module in _star_modules(texts) for name in _public_names(stand_ins[module])}


def _module_exists(name: str) -> bool:
    if name in sys.modules:
        return True
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _resolve_parent(dotted: str) -> tuple[Any, str]:
    parent, _, attribute = dotted.rpartition(".")
    parts = parent.split(".")
    for index in range(len(parts), 0, -1):
        try:
            obj = importlib.import_module(".".join(parts[:index]))
        except ImportError:
            continue
        for name in parts[index:]:
            if not hasattr(obj, name):
                raise LiftError(f"stand-in {dotted!r}: an adapted copy is needed")
            obj = getattr(obj, name)
        return obj, attribute
    raise LiftError(f"stand-in {dotted!r}: an adapted copy is needed")


def _raw_attribute(parent: Any, attribute: str) -> Any:
    """The raw entry a parent stores for an attribute, or _UNSET when it only inherits one."""
    try:
        return vars(parent).get(attribute, _UNSET)
    except TypeError:
        return getattr(parent, attribute, _UNSET)


@contextmanager
def _installed(stand_ins: Mapping[str, Any], modules: set[str]) -> Iterator[None]:
    saved: list[tuple[str, Any, str, Any, Any]] = []
    try:
        for name, value in stand_ins.items():
            if "." in name and name not in modules:
                parent, attribute = _resolve_parent(name)
                previous = _raw_attribute(parent, attribute)
                previous_value = getattr(parent, attribute, _UNSET)
                setattr(parent, attribute, value)
                saved.append(("attribute", parent, attribute, previous, previous_value))
            else:
                previous = sys.modules.get(name, _UNSET)
                sys.modules[name] = value
                saved.append(("module", name, "", previous, _UNSET))
        yield
    finally:
        for kind, target, attribute, previous, previous_value in reversed(saved):
            if kind == "attribute":
                if previous is not _UNSET:
                    setattr(target, attribute, previous)
                    continue
                try:
                    delattr(target, attribute)
                except AttributeError:
                    # A data descriptor such as a property keeps no own entry, so setattr wrote through
                    # it; write the value it read back, or the stand-in stays after the old side runs.
                    if previous_value is not _UNSET:
                        setattr(target, attribute, previous_value)
            elif previous is _UNSET:
                sys.modules.pop(target, None)
            else:
                sys.modules[target] = previous


_IMMEDIATE = ("<listcomp>", "<setcomp>", "<dictcomp>")


def _walk(
    code: types.CodeType, local: set[str], missing: dict[str, int], used: set[str], deferred: list, gone: set[str]
) -> None:
    """Read the instructions in order, entering class bodies where they run. Function bodies are kept for later."""
    line = code.co_firstlineno
    deleted: set[tuple[str, int]] = set()
    seen: set[tuple] = set()
    for instruction in dis.get_instructions(code):
        position = getattr(instruction, "positions", None)
        line = position.lineno if position and position.lineno else line
        name = instruction.argval
        operation = instruction.opname
        if (isinstance(name, types.CodeType) or operation in _LOADS) and position and position.lineno:
            read = (operation, name, position)  # a `finally` body is compiled twice
            if read in seen:
                continue
            seen.add(read)
        if isinstance(name, types.CodeType):
            if not name.co_flags & _OPTIMIZED or name.co_name in _IMMEDIATE:
                _walk(name, set(local), missing, used, deferred, gone)
            else:
                deferred.append(name)
        elif operation in _LOADS:
            used.add(name)
            if name not in local and not hasattr(builtins, name) and name != "__annotations__":
                missing.setdefault(name, line)
        elif operation in ("STORE_NAME", "STORE_GLOBAL"):
            local.add(name)
        elif operation == "DELETE_NAME":
            # a `finally` body is compiled twice, so the same delete can be read twice
            if name not in local and (name, line) not in deleted:
                missing.setdefault(name, line)
            deleted.add((name, line))
            local.discard(name)
            gone.add(name)


def _function_reads(code: types.CodeType, supplied: set[str], missing: dict[str, int], used: set[str]) -> None:
    for instruction in dis.get_instructions(code):
        name = instruction.argval
        if isinstance(name, types.CodeType):
            if name.co_flags & _OPTIMIZED:
                _function_reads(name, supplied, missing, used)
            else:
                deferred: list[types.CodeType] = []
                _walk(name, set(supplied), missing, used, deferred, set())
                for body in deferred:
                    _function_reads(body, supplied, missing, used)
        elif instruction.opname in ("LOAD_GLOBAL", "LOAD_NAME"):
            used.add(name)
            if name not in supplied and not hasattr(builtins, name):
                missing.setdefault(name, code.co_firstlineno)


def _assigned_globals(code: types.CodeType) -> set[str]:
    found = {i.argval for i in dis.get_instructions(code) if i.opname == "STORE_GLOBAL"}
    for constant in code.co_consts:
        if isinstance(constant, types.CodeType):
            found |= _assigned_globals(constant)
    return found


def _statements(tree: ast.Module) -> list[types.CodeType]:
    """Each top-level statement compiled alone, so that a later `del` is not read before an earlier handler."""
    future = [n for n in tree.body if isinstance(n, ast.ImportFrom) and n.module == "__future__"]
    return [
        compile(ast.Module([*future, n] if n not in future else future, []), "<check>", "exec", dont_inherit=True)
        for n in tree.body
    ]


@promotable("equivalence")
def check_names(texts: list[tuple[str, ast.Module]], declared: set[str], *, star_names: Iterable[str] = ()) -> None:
    """Refuse a name no earlier text, declaration, stand-in or builtin supplies, and an unread declared name."""
    supplied = set(declared) | set(star_names)
    used: set[str] = set()
    for path, tree in texts:
        code = compile(tree, path, "exec", dont_inherit=True)
        missing: dict[str, int] = {}
        deferred: list[types.CodeType] = []
        gone: set[str] = set()
        supplied |= _assigned_globals(code) - _module_stores(code)
        for statement in _statements(tree):
            _walk(statement, supplied, missing, used, deferred, gone)
        for body in deferred:  # a function may be called before a later `del`
            _function_reads(body, supplied | gone, missing, used)
        if missing:
            where = ", ".join(f"{name} (line {line})" for name, line in missing.items())
            raise LiftError(f"{path}: names used before anything supplies them: {where}")
    if unread := sorted(set(declared) - used):
        raise LiftError(f"declared names nothing reads: {', '.join(unread)}")


def _module_stores(code: types.CodeType) -> set[str]:
    return {i.argval for i in dis.get_instructions(code) if i.opname in ("STORE_NAME", "STORE_GLOBAL")}


def adapted_diff(original: str, adapted: str) -> str:
    """The diff stored beside an adapted copy."""
    return "".join(difflib.unified_diff(original.splitlines(True), adapted.splitlines(True), "stored", "adapted"))


def _adapted_declared(root: Path, keys: Iterable[str], declaration: Declaration) -> None:
    if declaration.adapted and not any(text_path(root, parse_key(key), ".adapted.txt").is_file() for key in keys):
        raise LiftError(f"{declaration.item}: declared adapted and no adapted copy exists")


def _outputs(declaration: Declaration, picker: Callable[..., Any], namespace: Mapping[str, Any]) -> dict[str, Any]:
    outputs = picker(namespace)
    if not isinstance(outputs, Mapping):
        raise LiftError(f"{declaration.item}: the picker must return a mapping of named outputs")
    return dict(outputs)


@promotable("equivalence")
def run_lift(
    root: Path,
    declaration: Declaration,
    picker: Callable[[Mapping[str, Any]], Mapping[str, Any]],
    case: str | None = None,
    *,
    unedited: bool = False,
    environment: str | None = None,
) -> OldSide:
    """Run one case of the old text and pick its named outputs, with five digests.

    Stand-ins are installed while the legacy texts run and while the picker runs, because the picker
    may call functions the texts defined; they are restored before this returns, so the new side never
    sees them. ``unedited=True`` is the old run: it takes the stored text even when the declaration
    has an adapted copy.
    """
    _, chosen = _choose_case(declaration, case)
    values, case_digest = _case_spec(chosen)
    prepare_digest = declaration_digest(declaration.prepare)
    picker_digest = declaration_digest(picker)
    env_digest = environment or environment_digest()
    keys = (*declaration.supporting, declaration.item)
    use_adapted = declaration.adapted and not unedited
    _adapted_declared(root, keys, declaration)
    build = _build_callable(values, chosen)
    with tempfile.TemporaryDirectory() as tmp:
        built = build(Path(tmp))
        names, stand_ins = _prepared(declaration.prepare, built)
        reads, texts_digest = _read_texts(root, keys, use_adapted)
        texts = _parse_texts(reads, stand_ins)
        modules = _star_modules(texts)
        for stand_in in stand_ins:
            if "." not in stand_in and stand_in not in modules and not _module_exists(stand_in):
                raise LiftError(f"stand-in {stand_in!r}: an adapted copy is needed")
        check_names(texts, set(names), star_names=_star_names(texts, stand_ins))
        namespace: dict[str, Any] = {"__name__": "lifted", "__builtins__": builtins, **names}
        try:
            with _installed(stand_ins, modules):
                for path, tree in texts:
                    exec(compile(tree, path, "exec", dont_inherit=True), namespace)
                outputs = _outputs(declaration, picker, namespace)
        except SystemExit as error:
            raise LiftError(f"{declaration.item}: the legacy text called exit({error.code!r})") from error
        digests = Digests(texts_digest, prepare_digest, picker_digest, case_digest, env_digest)
        return OldSide(outputs, build, digests)


@promotable("equivalence")
def run_script(
    root: Path,
    declaration: Declaration,
    picker: Callable[[Mapping[str, Any]], Mapping[str, Any]],
    case: str | None = None,
    *,
    unedited: bool = False,
    environment: str | None = None,
) -> OldSide:
    """Run one case of a stored shell item with bash in a temporary folder and pick its named outputs.

    ``prepare`` returns environment variables as names, and the case builds its files into the folder.
    The supporting texts and the item are written in the folder under their file names, the item runs
    with bash, and the picker receives a mapping with ``folder``, ``stdout`` and ``stderr``.
    """
    _, chosen = _choose_case(declaration, case)
    values, case_digest = _case_spec(chosen)
    prepare_digest = declaration_digest(declaration.prepare)
    picker_digest = declaration_digest(picker)
    env_digest = environment or environment_digest()
    keys = (*declaration.supporting, declaration.item)
    use_adapted = declaration.adapted and not unedited
    _adapted_declared(root, keys, declaration)
    reads, texts_digest = _read_texts(root, keys, use_adapted)
    build = _build_callable(values, chosen)
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        built = build(folder)
        names, stand_ins = _prepared(declaration.prepare, built)
        if stand_ins:
            raise LiftError(f"{declaration.item}: a shell item has no dotted stand-ins")
        environment_vars = {}
        for name, value in names.items():
            if not isinstance(name, str) or not isinstance(value, str):
                raise LiftError(f"{declaration.item}: shell names must map text to text")
            environment_vars[name] = value
        script = None
        for key, (item, text) in zip(keys, reads, strict=True):
            target = folder / Path(item.path).name
            target.write_text(text, encoding="utf-8")
            if key == declaration.item:
                script = target.name
        if script is None:
            raise LiftError(f"{declaration.item}: the item has no stored text")
        completed = subprocess.run(
            ["bash", script],
            cwd=folder,
            env={**os.environ, **environment_vars},
            capture_output=True,
            text=True,
            check=False,
        )
        if completed.returncode != 0:
            lines = completed.stderr.strip().splitlines()
            detail = f": {lines[-1]}" if lines else ""
            raise LiftError(f"{declaration.item}: bash exited with status {completed.returncode}{detail}")
        outputs = _outputs(
            declaration, picker, {"folder": folder, "stdout": completed.stdout, "stderr": completed.stderr}
        )
        digests = Digests(texts_digest, prepare_digest, picker_digest, case_digest, env_digest)
        return OldSide(outputs, build, digests)
