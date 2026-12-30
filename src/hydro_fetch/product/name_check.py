"""Race two runs for one name on two machines and summarize the answer.

Run on each machine, with the same shared directory:

    python -m hydro_fetch.product.name_check run DIR --rank 0|1 --starts N

Then on one machine:

    python -m hydro_fetch.product.name_check summary DIR

For each start the two ranks wait for each other and do two tests. First, both ask for the
same name at the same moment: one must get it and the other must wait for it. Second, one
rank starts a holder on its machine, the other rank asks for the name while the holder is
alive, and the holder is then killed: the asker must wait and then get the name. Each rank
writes its host and the outcome of every start to
``result-{rank}.json``.

``summary`` reads the two result files, prints both hosts and the counts, and prints
``supported`` or ``not supported`` for each of the two cases, then the verdict for both.
``supported`` and ``not supported`` exit with 0, ``no verdict`` with 3, a wrong argument with
2 and any failure to run with 1.

Standard library only, so the probe runs on a cluster without the science packages.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hydro_fetch.product.names import NameWaitTimeout, hold_name

__all__ = ["KILLED_OUTCOMES", "MOMENT_OUTCOMES", "Verdict", "hold_child", "main", "run_rank", "summarize"]

MOMENT_OUTCOMES = ("won", "waited")
KILLED_OUTCOMES = ("holder", "freed", "stuck", "not-held")
_POLL = 0.002
_WAIT = 1800.0
_KILL_WAIT = 60.0
_HOLD = 0.05
_KILL_MARGIN = 1.0


@dataclass(frozen=True)
class Verdict:
    """The verdict of a probe directory: its text, its exit code and the lines ``summary`` prints."""

    text: str
    code: int
    lines: tuple[str, ...]
    moment: str
    killed: str


def _write_result(directory: Path, rank: int, host: str, starts: int, moment: list[str], killed: list[str]) -> None:
    path = directory / f"result-{rank}.json"
    temp = directory / f".result-{rank}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    data = {
        "schema": 1,
        "rank": rank,
        "host": host,
        "starts": starts,
        "moment": list(moment),
        "killed": list(killed),
    }
    text = json.dumps(data, sort_keys=True, separators=(",", ":"))
    try:
        with open(temp, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _signal(path: Path) -> None:
    temp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    try:
        temp.write_text("", encoding="utf-8")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _wait_for(path: Path) -> None:
    deadline = time.monotonic() + _WAIT
    while not path.exists():
        if time.monotonic() >= deadline:
            raise TimeoutError(f"waited {_WAIT:.0f} s for {path}")
        time.sleep(_POLL)


def hold_child(path: str | Path) -> int:
    """Hold the name at `path` until the process is killed."""
    with hold_name(Path(path), "name-check-holder"):
        print("holding", flush=True)
        while True:
            time.sleep(0.5)


def _moment_start(base: Path, sync: Path, index: int, rank: int) -> str:
    other = 1 - rank
    _signal(sync / f"{index:05d}.moment.ready-{rank}")
    _wait_for(sync / f"{index:05d}.moment.ready-{other}")
    target = base / f"moment-{index:05d}" / "product.nc"
    _signal(sync / f"{index:05d}.moment.asking-{rank}")
    with hold_name(target, f"name-check-{rank}") as held:
        outcome = "waited" if held.waited else "won"
        _wait_for(sync / f"{index:05d}.moment.asking-{other}")
        time.sleep(_HOLD)
    _signal(sync / f"{index:05d}.moment.done-{rank}")
    _wait_for(sync / f"{index:05d}.moment.done-{other}")
    return outcome


def _killed_start(base: Path, sync: Path, index: int, rank: int) -> str:
    holder_rank = index % 2
    target = base / f"killed-{index:05d}" / "product.nc"
    if rank == holder_rank:
        child = subprocess.Popen(
            [sys.executable, "-m", "hydro_fetch.product.name_check", "hold", str(target)],
            stdout=subprocess.PIPE,
            text=True,
        )
        assert child.stdout is not None
        line = child.stdout.readline().strip()
        if line != "holding":
            child.kill()
            child.wait(timeout=_KILL_WAIT)
            raise RuntimeError(f"the holder process did not take the name: {line!r}")
        _signal(sync / f"{index:05d}.killed.held")
        _wait_for(sync / f"{index:05d}.killed.asker-ready")
        time.sleep(_KILL_MARGIN)
        child.kill()
        child.wait(timeout=_KILL_WAIT)
        _wait_for(sync / f"{index:05d}.killed.asker-done")
        return "holder"
    _wait_for(sync / f"{index:05d}.killed.held")
    _signal(sync / f"{index:05d}.killed.asker-ready")
    try:
        with hold_name(target, f"name-check-{rank}", timeout=_KILL_WAIT) as held:
            outcome = "freed" if held.waited else "not-held"
    except NameWaitTimeout:
        outcome = "stuck"
    _signal(sync / f"{index:05d}.killed.asker-done")
    return outcome


def run_rank(directory: str | Path, rank: int, starts: int) -> list[str]:
    """Take part as ``rank`` in ``starts`` starts inside ``directory`` and return the moment outcomes."""
    if rank not in (0, 1):
        raise ValueError(f"rank must be 0 or 1, not {rank!r}")
    if not isinstance(starts, int) or isinstance(starts, bool) or starts < 1:
        raise ValueError(f"starts must be an integer of at least 1, not {starts!r}")
    base = Path(directory)
    own_result = base / f"result-{rank}.json"
    if own_result.exists():
        raise FileExistsError(
            f"{own_result} already exists: use a fresh directory, because a name left held by an "
            "earlier run is not fresh and would answer for the file system"
        )
    base.mkdir(parents=True, exist_ok=True)
    sync = base / "sync"
    sync.mkdir(parents=True, exist_ok=True)
    host = socket.gethostname()
    moment: list[str] = []
    killed: list[str] = []
    _write_result(base, rank, host, starts, moment, killed)
    for index in range(starts):
        moment.append(_moment_start(base, sync, index, rank))
        _write_result(base, rank, host, starts, moment, killed)
        killed.append(_killed_start(base, sync, index, rank))
        _write_result(base, rank, host, starts, moment, killed)
    return moment


def _read_result(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    host = data.get("host")
    starts = data.get("starts")
    moment = data.get("moment")
    killed = data.get("killed")
    if not isinstance(host, str) or not host:
        return None
    if not isinstance(starts, int) or isinstance(starts, bool) or starts < 1:
        return None
    if not isinstance(moment, list) or not isinstance(killed, list):
        return None
    if not all(isinstance(item, str) and item in MOMENT_OUTCOMES for item in moment):
        return None
    if not all(isinstance(item, str) and item in KILLED_OUTCOMES for item in killed):
        return None
    return data


def _complete(left: dict[str, Any] | None, right: dict[str, Any] | None, key: str) -> bool:
    if left is None or right is None:
        return False
    if left["host"] == right["host"]:
        return False
    if left["starts"] != right["starts"]:
        return False
    return len(left[key]) == left["starts"] and len(right[key]) == right["starts"]


def _moment_verdict(left: dict[str, Any] | None, right: dict[str, Any] | None) -> str:
    if left is None or right is None:
        return "no verdict"
    a, b = left["moment"], right["moment"]
    if any(x == "won" and y == "won" for x, y in zip(a, b, strict=False)):
        return "not supported"
    if not _complete(left, right, "moment"):
        return "no verdict"
    if all({x, y} == {"won", "waited"} for x, y in zip(a, b, strict=True)):
        return "supported"
    return "no verdict"


def _killed_verdict(left: dict[str, Any] | None, right: dict[str, Any] | None) -> str:
    if left is None or right is None:
        return "no verdict"
    a, b = left["killed"], right["killed"]
    failed = {"stuck", "not-held"}
    if any(x in failed or y in failed for x, y in zip(a, b, strict=False)):
        return "not supported"
    if not _complete(left, right, "killed"):
        return "no verdict"
    if all({x, y} == {"holder", "freed"} for x, y in zip(a, b, strict=True)):
        return "supported"
    return "no verdict"


def summarize(directory: str | Path) -> Verdict:
    """Read the two result files in ``directory`` and work out the verdict and its printed lines."""
    base = Path(directory)
    left = _read_result(base / "result-0.json")
    right = _read_result(base / "result-1.json")
    lines: list[str] = []
    for rank, data in ((0, left), (1, right)):
        if data is None:
            lines.append(f"rank {rank}: unavailable")
        else:
            won = data["moment"].count("won")
            waited = data["moment"].count("waited")
            freed = data["killed"].count("freed")
            stuck = data["killed"].count("stuck")
            not_held = data["killed"].count("not-held")
            lines.append(
                f"rank {rank} host {data['host']}: won {won}, waited {waited}; "
                f"killed holder freed {freed}, stuck {stuck}, not held {not_held}"
            )
    moment = _moment_verdict(left, right)
    killed = _killed_verdict(left, right)
    lines.append(f"two runs at the same moment: {moment}")
    lines.append(f"a holder that is killed: {killed}")
    if moment == "not supported" or killed == "not supported":
        text = "not supported"
    elif moment == "no verdict" or killed == "no verdict":
        text = "no verdict"
    else:
        text = "supported"
    lines.append(text)
    code = 0 if text in ("supported", "not supported") else 3
    return Verdict(text=text, code=code, lines=tuple(lines), moment=moment, killed=killed)


def main(argv: list[str] | None = None) -> int:
    """Run the command line: ``run`` on each machine, ``summary`` on one, ``hold`` as a child."""
    parser = argparse.ArgumentParser(
        prog="python -m hydro_fetch.product.name_check",
        description="Race two runs for one name on two machines and summarize the answer.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser("run", help="take part in the probe on one machine")
    run_parser.add_argument("directory", help="directory shared by both machines")
    run_parser.add_argument("--rank", type=int, choices=(0, 1), required=True)
    run_parser.add_argument("--starts", type=int, required=True)
    summary_parser = commands.add_parser("summary", help="read the two result files and print the verdict")
    summary_parser.add_argument("directory", help="directory shared by both machines")
    hold_parser = commands.add_parser("hold", help="hold a name until killed")
    hold_parser.add_argument("path", help="path of the name to hold")
    args = parser.parse_args(argv)
    if args.command == "hold":
        try:
            return hold_child(args.path)
        except Exception as exc:  # noqa: BLE001 - any failure to hold exits 1
            print(f"name check: {exc}", file=sys.stderr)
            return 1
    if args.command == "run":
        if args.starts < 1:
            parser.error("--starts must be at least 1")
        try:
            run_rank(args.directory, args.rank, args.starts)
        except Exception as exc:  # noqa: BLE001 - any failure to run the probe exits 1
            print(f"name check: {exc}", file=sys.stderr)
            return 1
        return 0
    verdict = summarize(args.directory)
    for line in verdict.lines:
        print(line)
    return verdict.code


if __name__ == "__main__":
    raise SystemExit(main())
