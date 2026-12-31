"""Race two starts for a raw store on two machines and summarize the answer.

Run on each machine, with the same shared directory:

    python -m hydro_fetch.acquisition.claim_check run DIR --rank 0|1 --starts N

Then on one machine:

    python -m hydro_fetch.acquisition.claim_check summary DIR

For each start the two ranks wait for each other and then claim a fresh store inside ``DIR`` as
the same run. Each rank writes its host and the outcome of every start to ``result-{rank}.json``:
``won`` when it got the claim, ``lost`` when it lost the race for the claim's number at
``os.link``, and ``refused`` when it read an open claim and was refused. The winning claim is
left open, so the loser meets it.

``summary`` reads the two result files, prints both hosts and the counts, and prints the verdict
as its last line: the first row of the test table that fits. ``supported`` and ``not supported``
exit with 0, ``no verdict`` with 3, a wrong argument with 2 and any failure to run with 1.

Standard library only, so the probe runs on a cluster without the science packages.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import socket
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hydro_fetch.acquisition.claim import StoreClaimed, claim_store

__all__ = ["OUTCOMES", "Verdict", "main", "run_rank", "summarize"]

RUN = "claim-check"
OUTCOMES = ("won", "lost", "refused")
_POLL = 0.002
_WAIT = 1800.0


@dataclass(frozen=True)
class Verdict:
    """The verdict of a probe directory: its text, its exit code and the lines ``summary`` prints."""

    text: str
    code: int
    lines: tuple[str, ...]


def _write_result(directory: Path, rank: int, host: str, starts: int, results: list[str]) -> None:
    path = directory / f"result-{rank}.json"
    temp = directory / f".result-{rank}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    data = {"schema": 1, "rank": rank, "host": host, "starts": starts, "results": list(results)}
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


def run_rank(directory: str | Path, rank: int, starts: int) -> list[str]:
    """Take part as ``rank`` in ``starts`` races inside ``directory`` and return the outcomes."""
    if rank not in (0, 1):
        raise ValueError(f"rank must be 0 or 1, not {rank!r}")
    if not isinstance(starts, int) or isinstance(starts, bool) or starts < 1:
        raise ValueError(f"starts must be an integer of at least 1, not {starts!r}")
    base = Path(directory)
    own_result = base / f"result-{rank}.json"
    if own_result.exists():
        raise FileExistsError(
            f"{own_result} already exists: use a fresh directory, because a store left claimed by an "
            "earlier run is not fresh and would answer for the file system"
        )
    base.mkdir(parents=True, exist_ok=True)
    sync = base / "sync"
    sync.mkdir(parents=True, exist_ok=True)
    host = socket.gethostname()
    other = 1 - rank
    results: list[str] = []
    _write_result(base, rank, host, starts, results)
    for index in range(starts):
        _signal(sync / f"{index:05d}.rank-{rank}.ready")
        _wait_for(sync / f"{index:05d}.rank-{other}.ready")
        try:
            claim_store(base / f"start-{index:05d}", RUN)
        except StoreClaimed as exc:
            outcome = "lost" if exc.lost_creation else "refused"
        else:
            outcome = "won"
        results.append(outcome)
        _write_result(base, rank, host, starts, results)
        _signal(sync / f"{index:05d}.rank-{rank}.done")
        _wait_for(sync / f"{index:05d}.rank-{other}.done")
    return results


def _read_result(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    host = data.get("host")
    starts = data.get("starts")
    results = data.get("results")
    if not isinstance(host, str) or not host:
        return None
    if not isinstance(starts, int) or isinstance(starts, bool) or starts < 1:
        return None
    if not isinstance(results, list):
        return None
    if not all(isinstance(item, str) and item in OUTCOMES for item in results):
        return None
    return data


def _verdict(left: dict[str, Any] | None, right: dict[str, Any] | None) -> tuple[str, int]:
    if left is None or right is None:
        return "no verdict", 3
    a: list[str] = left["results"]
    b: list[str] = right["results"]
    # Two winners of one start are proof enough, whatever else is lacking.
    if any(x == "won" and y == "won" for x, y in zip(a, b, strict=False)):
        return "not supported", 0
    if len(a) != left["starts"] or len(b) != right["starts"] or left["starts"] != right["starts"]:
        return "no verdict", 3
    if left["host"] == right["host"]:
        return "no verdict", 3
    if any(x != "won" and y != "won" for x, y in zip(a, b, strict=False)):
        return "not supported", 0
    if not any(x == "lost" or y == "lost" for x, y in zip(a, b, strict=False)):
        return "no verdict", 3
    return "supported", 0


def summarize(directory: str | Path) -> Verdict:
    """Read the two result files in ``directory`` and work out the verdict and its printed lines."""
    base = Path(directory)
    left = _read_result(base / "result-0.json")
    right = _read_result(base / "result-1.json")
    lines = []
    for rank, data in ((0, left), (1, right)):
        if data is None:
            lines.append(f"rank {rank}: unavailable")
        else:
            counts = {outcome: data["results"].count(outcome) for outcome in OUTCOMES}
            lines.append(
                f"rank {rank} host {data['host']}: won {counts['won']}, "
                f"lost {counts['lost']}, refused {counts['refused']}"
            )
    text, code = _verdict(left, right)
    lines.append(text)
    return Verdict(text=text, code=code, lines=tuple(lines))


def main(argv: list[str] | None = None) -> int:
    """Run the command line: ``run`` on each machine, then ``summary`` on one."""
    parser = argparse.ArgumentParser(
        prog="python -m hydro_fetch.acquisition.claim_check",
        description="Race two starts for a raw store on two machines and summarize the answer.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser("run", help="take part in the race on one machine")
    run_parser.add_argument("directory", help="directory shared by both machines")
    run_parser.add_argument("--rank", type=int, choices=(0, 1), required=True)
    run_parser.add_argument("--starts", type=int, required=True)
    summary_parser = commands.add_parser("summary", help="read the two result files and print the verdict")
    summary_parser.add_argument("directory", help="directory shared by both machines")
    args = parser.parse_args(argv)
    if args.command == "run":
        if args.starts < 1:
            parser.error("--starts must be at least 1")
        try:
            results = run_rank(args.directory, args.rank, args.starts)
        except Exception as exc:  # noqa: BLE001 - any failure to run the probe exits 1
            print(f"claim_check: {exc}", file=sys.stderr)
            return 1
        print(f"rank {args.rank} host {socket.gethostname()}: {len(results)} starts")
        return 0
    verdict = summarize(args.directory)
    for line in verdict.lines:
        print(line)
    return verdict.code


if __name__ == "__main__":
    raise SystemExit(main())
