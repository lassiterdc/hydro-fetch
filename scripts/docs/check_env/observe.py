"""Record which functions of a package call each other, in the process this runs in.

It uses the standard library only, because the environment of the documentation steps holds no
library of the site. A function is told by its file relative to the package, its first line and its
name; `uses.Observed` of `uses.py` gives each its unit of the package.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from importlib.util import find_spec

Frame = tuple[str, int, str]
# Takes the function called, those that led to it, nearest first, and whether it is a generator.
Found = Callable[[Frame, tuple[Frame, ...], bool], None]

FILE = "calls.jsonl"
PACKAGE = "hydro_fetch"
# Methods that run because their class is used to make an object.
_CONSTRUCTION = ("__init__", "__new__", "__post_init__")
# No debugger, coverage tool, profiler or optimizer reserves this number of `sys.monitoring`.
_TOOL = 4
# Flags of a code object. The code of a module or a class body is not optimized.
_OPTIMIZED = 0x1
_GENERATOR = 0x20


def record(package: str, found: Found) -> Callable[[], None]:
    """Hand each new call between functions of the folder `package` to `found`; return what stops it.

    What runs while a module is imported is left out. A call that no function of the package led to
    is handed on with no callers.
    """
    inside = os.path.join(package, "")
    seen: set[tuple] = set()
    monitoring = sys.monitoring

    def frame_of(code) -> Frame:
        return code.co_filename[len(inside) :], code.co_firstlineno, code.co_name

    def started(code, _offset):
        if not code.co_filename.startswith(inside):
            return monitoring.DISABLE
        name = code.co_name
        if not code.co_flags & _OPTIMIZED or (name.startswith("__") and name not in _CONSTRUCTION):
            return None
        callers: list[Frame] = []
        frame = sys._getframe(1).f_back
        while frame is not None:
            if frame.f_code.co_filename.startswith(inside):
                if not frame.f_code.co_flags & _OPTIMIZED:
                    return None  # an import
                callers.append(frame_of(frame.f_code))
            frame = frame.f_back
        call = (frame_of(code), tuple(callers), bool(code.co_flags & _GENERATOR))
        if call not in seen:
            seen.add(call)
            found(*call)
        return None

    monitoring.use_tool_id(_TOOL, "observed_calls")
    monitoring.register_callback(_TOOL, monitoring.events.PY_START, started)
    monitoring.restart_events()
    monitoring.set_events(_TOOL, monitoring.events.PY_START)

    def stop() -> None:
        monitoring.set_events(_TOOL, monitoring.events.NO_EVENTS)
        monitoring.register_callback(_TOOL, monitoring.events.PY_START, None)
        monitoring.free_tool_id(_TOOL)

    return stop


def write_to(folder: str) -> None:
    """Record the calls of the installed package until the process ends, into a file of `folder`.

    Each call is written as it happens, so a process that is killed loses none, and every process of
    a page appends to the same file.
    """
    (package,) = find_spec(PACKAGE).submodule_search_locations
    descriptor = os.open(os.path.join(folder, FILE), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)

    def write(callee: Frame, callers: tuple[Frame, ...], generator: bool) -> None:
        os.write(descriptor, (json.dumps([callee, callers, generator]) + "\n").encode())

    record(package, write)
