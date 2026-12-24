"""Run a stored legacy text with declared names and inputs to get the old value.

A declaration is a function marked with ``lift``. It receives the loaded inputs and returns two things:
the names the text needs, and a function that takes the finished namespace and returns the old value.
"""

from __future__ import annotations

import ast
import builtins
import difflib
import dis
import hashlib
import inspect
import sys
import textwrap
import types
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hydro_fetch.equivalence.corpus_record import Item, parse_key
from hydro_fetch.equivalence.extraction_store import text_path
from hydro_fetch.markers import promotable

_OPTIMIZED = 0x0001  # set on function code, clear on module and class bodies
_LOADS = {"LOAD_NAME", "LOAD_GLOBAL", "LOAD_FROM_DICT_OR_GLOBALS"}


class LiftError(Exception):
    """A lift that was refused, or whose legacy text ended the process."""


class InputChangedError(LiftError):
    """An input read from disk no longer has its declared digest."""


@dataclass(frozen=True)
class DiskInput:
    """A file or directory under the repository root, or at an absolute path."""

    path: str
    digest: str
    load: Callable[[Path], Any]


@dataclass(frozen=True)
class BuiltInput:
    """A value that test code builds."""

    make: Callable[[], Any]


@dataclass(frozen=True)
class Declaration:
    item: str
    supporting: tuple[str, ...]
    inputs: Mapping[str, DiskInput | BuiltInput]
    adapted: bool
    function: Callable[..., Any]


@dataclass(frozen=True)
class OldSide:
    """The old value, a loader that gives fresh inputs, and the digest of what produced the value."""

    value: Any
    load: Callable[[], dict[str, Any]]
    digest: str


def lift(
    item: str,
    supporting: Iterable[str] = (),
    inputs: Mapping[str, DiskInput | BuiltInput] | None = None,
    adapted: bool = False,
) -> Callable[[Callable[..., Any]], Declaration]:
    def decorate(function: Callable[..., Any]) -> Declaration:
        return Declaration(item, tuple(supporting), dict(inputs or {}), adapted, function)

    return decorate


@promotable("equivalence")
def digest_path(path: Path) -> str:
    """The sha256 of a file, or of a directory's sorted relative paths and file digests."""
    if path.is_file():
        return hashlib.sha256(path.read_bytes()).hexdigest()
    if not path.is_dir():
        raise InputChangedError(f"input changed: {path} does not exist")
    listing = "".join(
        f"{file.relative_to(path).as_posix()}\0{hashlib.sha256(file.read_bytes()).hexdigest()}\n"
        for file in sorted(path.rglob("*"))
        if file.is_file()
    )
    return hashlib.sha256(listing.encode()).hexdigest()


def load_inputs(root: Path, inputs: Mapping[str, DiskInput | BuiltInput]) -> dict[str, Any]:
    loaded = {}
    for name, source in inputs.items():
        if isinstance(source, BuiltInput):
            loaded[name] = source.make()
            continue
        path = root / source.path
        if digest_path(path) != source.digest:
            raise InputChangedError(f"input changed: {source.path}")
        loaded[name] = source.load(path)
    return loaded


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


def _parsed(function: Callable[..., Any]) -> ast.Module:
    tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) or len(node.body) < 2:
            continue
        head = node.body[0]
        if isinstance(head, ast.Expr) and isinstance(head.value, ast.Constant) and isinstance(head.value.value, str):
            del node.body[0]
    return tree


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
    if own := _module_definitions(function, tree):
        raise LiftError(f"the declaration reads names its module defines: {', '.join(own)}")
    return hashlib.sha256(_canonical(tree).encode()).hexdigest()


def old_side(
    function: Callable[..., Any],
    inputs: Mapping[str, DiskInput | BuiltInput] | None = None,
    root: Path | None = None,
) -> OldSide:
    """The old side of a test that imports legacy code directly."""
    root = root or Path.cwd()
    digest = declaration_digest(function)
    load = lambda: load_inputs(root, inputs or {})  # noqa: E731
    try:
        value = function(load())
    except SystemExit as error:
        raise LiftError(f"the legacy code called exit({error.code!r})") from error
    return OldSide(value, load, digest)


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
def check_names(texts: list[tuple[str, ast.Module]], declared: set[str]) -> None:
    """Refuse a name no earlier text, declaration or builtin supplies, and a declared name nobody reads."""
    supplied = set(declared)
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
    if unread := sorted(declared - used):
        raise LiftError(f"declared names nothing reads: {', '.join(unread)}")


def _module_stores(code: types.CodeType) -> set[str]:
    return {i.argval for i in dis.get_instructions(code) if i.opname in ("STORE_NAME", "STORE_GLOBAL")}


def adapted_diff(original: str, adapted: str) -> str:
    """The diff stored beside an adapted copy."""
    return "".join(difflib.unified_diff(original.splitlines(True), adapted.splitlines(True), "stored", "adapted"))


def _source(root: Path, item: Item, adapted: bool) -> str:
    stored = text_path(root, item)
    if not stored.is_file():
        raise LiftError(f"{item.key}: no stored text")
    text = stored.read_bytes().decode("utf-8-sig")
    copy, diff = text_path(root, item, ".adapted.txt"), text_path(root, item, ".diff")
    if not adapted or not copy.is_file():
        return text
    changed = copy.read_bytes().decode("utf-8-sig")
    if not diff.is_file() or diff.read_bytes().decode("utf-8") != adapted_diff(text, changed):
        raise LiftError(f"{item.key}: the stored diff is not the difference between the two copies")
    return changed


def _parse(root: Path, key: str, adapted: bool) -> tuple[str, ast.Module]:
    item = parse_key(key)
    padded = "\n" * (item.first - 1) + _source(root, item, adapted)
    tree = ast.parse(padded, item.path)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and any(alias.name == "*" for alias in node.names):
            raise LiftError(f"{item.path}:{node.lineno}: a star import needs a declared, adapted copy")
    return item.path, tree


@promotable("equivalence")
def run_lift(root: Path, declaration: Declaration) -> OldSide:
    """Check every text, then run the supporting texts and the item in one namespace."""
    digest = declaration_digest(declaration.function)
    load = lambda: load_inputs(root, declaration.inputs)  # noqa: E731
    names, finish = declaration.function(load())
    keys = (*declaration.supporting, declaration.item)
    texts = [_parse(root, key, declaration.adapted) for key in keys]
    if declaration.adapted and not any(text_path(root, parse_key(key), ".adapted.txt").is_file() for key in keys):
        raise LiftError(f"{declaration.item}: declared adapted and no adapted copy exists")
    check_names(texts, set(names))
    namespace = {"__name__": "lifted", "__builtins__": builtins, **names}
    try:
        for path, tree in texts:
            exec(compile(tree, path, "exec", dont_inherit=True), namespace)
        value = finish(namespace)
    except SystemExit as error:
        raise LiftError(f"{declaration.item}: the legacy text called exit({error.code!r})") from error
    return OldSide(value, load, digest)
