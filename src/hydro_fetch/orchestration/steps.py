"""The one thing a step runs, how it ended, and the exit status of a run.

A step calls one function of another system and writes its ending: done, failed with its status and
cause, or not possible because of a named earlier step. It exits with 0 once it has an ending, so
the workflow goes on. Without an ending it exits with 1, and nothing that waits for it starts.

A function takes one ``Call`` and says what class a failure has by the ``exit_status`` of the error it
raises; an error without one is a failure in processing. An error whose ``halts`` is true stops the
whole run.
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from hydro_fetch.failures import ProcessingError
from hydro_fetch.product.canonical import canonical_json
from hydro_fetch.product.record import lasting_digest

__all__ = ["ENDINGS", "HALT", "Call", "Ending", "Step", "exit_status", "read_endings", "settle"]

ENDINGS = "endings"
HALT = "halt.json"
STARTED = ".started"


@dataclass(frozen=True)
class Step:
    """One step of the workflow file: its name, what it is for, and the steps it comes after."""

    name: str
    kind: str
    label: str
    after: tuple[str, ...]


@dataclass(frozen=True)
class Call:
    """What a step hands to the function it calls. All of it stands in ``params`` of the step.

    ``target`` is the product to write, and None for a unit. ``products`` are the paths of the
    products read, those of this run and those held. ``most_bytes`` is what a unit may take on disk.
    """

    label: str
    values: Mapping[str, Any]
    target: str | None = None
    products: tuple[str, ...] = ()
    units: tuple[str, ...] = ()
    most_bytes: int | None = None
    requests: int = 1
    cores: int = 1
    memory: int = 0


@dataclass(frozen=True)
class Ending:
    """How a step ended. ``because_of`` is the step that failed when this one was not possible."""

    step: str
    state: str
    status: int
    cause: str | None = None
    because_of: str | None = None
    started: str | None = None
    ended: str | None = None


def _write(path: Path, content: Mapping[str, Any]) -> None:
    # Two steps may halt the run at once, and each needs a part file of its own.
    part = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    part.write_text(canonical_json(content) + "\n", encoding="utf-8")
    os.replace(part, path)


def _read(path: Path) -> Ending:
    return Ending(**json.loads(path.read_text(encoding="utf-8")))


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _function(name: str) -> Any:
    module, _, function = name.partition(":")
    return getattr(importlib.import_module(module), function)


def _check_held(held: Sequence[Mapping[str, str]]) -> None:
    for item in held:
        product, record = Path(item["product"]), Path(item["record"])
        if not product.exists():
            raise ProcessingError(f"the held product {product} is gone")
        try:
            digest = lasting_digest(record)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            raise ProcessingError(f"the record of the held product {product} cannot be read: {error}") from error
        if digest != item["digest"]:
            raise ProcessingError(f"the record of the held product {product} is not the one it was judged by")


def run_step(
    kind: str, output: Path, after: Sequence[Path], waits: Sequence[Path], work: Mapping[str, Any], tries_left: int
) -> int:
    """Carry out one step and return what its process exits with."""
    folder = output.parent.parent
    if (folder / HALT).exists():
        print(f"{output.stem}: not started, because the run was halted", file=sys.stderr)
        return 1
    if tries_left < 0:
        # The rule of a kind repeats as often as its most patient step, and this one has had its tries.
        return 1
    if any(_read(path).state != "done" for path in waits):
        print(f"{output.stem}: not started, because raw files it waits for were not deleted", file=sys.stderr)
        return 1
    started = _now()
    output.with_suffix(STARTED).write_text(started + "\n", encoding="utf-8")

    def end(state: str, status: int = 0, cause: str | None = None, because_of: str | None = None) -> int:
        _write(output, asdict(Ending(output.stem, state, status, cause, because_of, started, _now())))
        return 0

    if kind != "delete":
        for before in map(_read, after):
            if before.state != "done":
                return end("not_possible", 0, before.cause, before.because_of or before.step)
    try:
        _check_held(work.get("held", ()))
        fields = {name: value for name, value in work.items() if name not in ("call", "held")}
        fields |= {name: tuple(fields[name]) for name in ("products", "units") if name in fields}
        function = _function(work["call"])
        if (folder / HALT).exists():
            # Loading the function can take seconds, and the run may have been halted meanwhile.
            output.with_suffix(STARTED).unlink()
            return 1
        function(Call(**fields))
    except Exception as error:
        status = getattr(error, "exit_status", 3)
        cause = f"{type(error).__name__}: {error}"
        print(f"{output.stem}: {cause}", file=sys.stderr)
        if getattr(error, "halts", False):
            end("failed", status, cause)
            _write(folder / HALT, {"step": output.stem, "cause": cause})
            return 0
        return end("failed", status, cause) if not tries_left else 1
    return end("done")


def read_endings(folder: Path) -> dict[str, Ending]:
    """The endings a start has left in its folder, by step."""
    return {path.stem: _read(path) for path in sorted((folder / ENDINGS).glob("*.json"))}


def settle(folder: Path, steps: Iterable[Step]) -> list[Ending]:
    """The ending of every step once the workflow is over, also of those that wrote none.

    A step that had started, or whose earlier steps all have an ending in a run that was not halted,
    was ended from outside: that is a failure in processing. Any other was not started.
    """
    found = read_endings(folder)
    halted = (folder / HALT).exists()
    out: list[Ending] = []
    for step in steps:
        ending = found.get(step.name)
        if ending is None:
            begun = (folder / ENDINGS / step.name).with_suffix(STARTED).exists()
            waiting = [
                name
                for name in step.after
                if name not in found or (step.kind == "fetch" and found[name].state != "done")
            ]
            if begun or not (waiting or halted):
                ending = Ending(step.name, "failed", 3, "it was ended from outside and left no ending")
            else:
                cause = "the run was halted" if halted else f"it waited for {', '.join(waiting)}"
                ending = Ending(step.name, "not_started", 0, cause)
        out.append(ending)
    return out


def exit_status(endings: Iterable[Ending]) -> int:
    """The status of the run: configuration before retrieval before processing, 0 without a failure."""
    return min((ending.status for ending in endings if ending.state == "failed"), default=0)


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m hydro_fetch.orchestration.steps")
    parser.add_argument("kind", choices=("fetch", "make", "delete"))
    parser.add_argument("--ending", type=Path, required=True)
    parser.add_argument("--after", type=Path, nargs="*", default=[])
    parser.add_argument("--waits", type=Path, nargs="*", default=[])
    parser.add_argument("--work", type=json.loads, required=True)
    parser.add_argument("--tries-left", type=int, required=True)
    given = parser.parse_args(arguments)
    return run_step(given.kind, given.ending, given.after, given.waits, given.work, given.tries_left)


if __name__ == "__main__":
    sys.exit(main())
