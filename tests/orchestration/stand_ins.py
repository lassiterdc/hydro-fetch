"""Made-up functions for the steps, and a bench that runs a made-up piece of work in Snakemake.

The functions use the real transfer, claim and records of ``acquisition``. They say what they did in
a log file, which the tests read. ``Bench`` keeps a store, a source folder with one folder for each
unit, and a fresh start folder for each start.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import time
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest import mock

from hydro_fetch.acquisition.claim import claim_store, join_claim
from hydro_fetch.acquisition.records import RetrievedFile, clear_unit, file_path, newest_record, publish_unit
from hydro_fetch.acquisition.transfer import Listed, LocalSource, Repetition, fetch_files
from hydro_fetch.failures import ConfigurationError, Problem, ProcessingError
from hydro_fetch.orchestration import graph, machine, space, steps
from hydro_fetch.orchestration.work import Held, Task, Unit, Work

HERE = "tests.orchestration.stand_ins"
CHECKOUT = Path(__file__).resolve().parents[2]
ARCHIVE = "archive"
RUN = "run-1"


def note(values: Any, what: str, **more: Any) -> None:
    with open(values["log"], "a", encoding="utf-8") as log:
        log.write(json.dumps({"what": what, "at": time.time(), **more}) + "\n")


def entries(log: str | Path, *wanted: str) -> list[dict[str, Any]]:
    """The lines of the log with one of the ``wanted`` words, in the order they were written."""
    path = Path(log)
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    return [entry for entry in map(json.loads, lines) if entry["what"] in wanted]


def most_requests(log: str | Path) -> int:
    """The most requests that downloads had open at once."""
    now = most = 0
    for entry in sorted(entries(log, "requests+", "requests-"), key=lambda entry: entry["at"]):
        now += entry["count"] if entry["what"] == "requests+" else -entry["count"]
        most = max(most, now)
    return most


def _transfer(source: LocalSource, files: list[Listed], folder: Path, most_bytes: int | None) -> list[Any]:
    return fetch_files(
        source,
        files,
        folder,
        repetition=Repetition(attempts=1),
        most_bytes=most_bytes,
        sleep=time.sleep,
        clock=lambda: datetime.now(UTC),
    )


def _die() -> None:
    time.sleep(0.2)  # long enough for the watcher to see what is on disk
    os.kill(os.getpid(), 9)


def fetch(call: steps.Call) -> None:
    values = call.values
    note(values, "fetch", step=f"fetch-{call.label}", call=asdict(call))
    note(values, "requests+", count=call.requests)
    try:
        if "until_requests" in values:
            # Downloads wait for each other, so that the limit on requests is reached.
            deadline = time.monotonic() + 20
            while most_requests(values["log"]) < values["until_requests"] and time.monotonic() < deadline:
                time.sleep(0.02)
        time.sleep(values.get("sleep", 0))
        _retrieve(call)
    finally:
        note(values, "requests-", count=call.requests)


def _retrieve(call: steps.Call) -> None:
    values = call.values
    root = Path(values["store"])
    claim = join_claim(root, RUN)
    assert claim is not None
    record = newest_record(root, ARCHIVE, call.label)
    if record is not None and record.claim == claim.number:
        return
    source = LocalSource(values["source"])
    files = list(source.list(call.label + "/"))
    if values.get("missing"):
        files = [Listed(f"{call.label}/gone", str(Path(values["source"]) / "gone"), None, None)]
    folder = root / "runs" / RUN / "incoming" / ARCHIVE / call.label
    if values.get("clear", True):
        clear_unit(claim, ARCHIVE, call.label, [item.name.replace("/", "-") for item in files])
    where = values.get("kill_once")
    marker = root / f"{call.label}.killed"
    kill = where is not None and not marker.exists()
    if kill and where != "published":
        marker.touch()
        _leave_half_done(root, source, files, folder, call, moved=where == "moved")
        note(values, "killed", step=f"fetch-{call.label}")
        _die()
    note(values, "transfer", step=f"fetch-{call.label}")
    fetched = _transfer(source, files, folder, call.most_bytes)
    publish_unit(
        claim,
        ARCHIVE,
        call.label,
        [
            RetrievedFile(
                name=item.name.replace("/", "-"),
                address=item.address,
                retrieved_at=item.retrieved_at,
                length=item.length,
                sha256=item.sha256,
                mark=item.mark,
                days=("2024-01-01",),
                area="all",
                path=Path(item.path).relative_to(root).as_posix(),
            )
            for item in fetched
        ],
        job="job-1",
        keep=values.get("keep", False),
    )
    if kill:
        marker.touch()
        note(values, "killed", step=f"fetch-{call.label}")
        _die()


def _leave_half_done(
    root: Path, source: LocalSource, files: list[Listed], folder: Path, call: steps.Call, *, moved: bool
) -> None:
    """One whole file and half of the second, as a download leaves them that is killed."""
    first = Path(_transfer(source, files[:1], folder, call.most_bytes)[0].path)
    if moved:
        final = root / "runs" / RUN / "files"
        final.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(first.read_bytes()).hexdigest()
        os.replace(first, final / f"{digest}-{files[0].name.replace('/', '-')}")
    (folder / "0123456789abcdef.part").write_bytes(b"x" * (files[1].length // 2))


def delete(call: steps.Call) -> None:
    values = call.values
    note(values, "delete", step=f"delete-{call.label}", call=asdict(call))
    time.sleep(values.get("delete_sleep", 0))
    if values.get("fail_delete"):
        raise OSError("the file system is read-only")
    root = Path(values["store"])
    shutil.rmtree(root / "runs" / RUN / "incoming" / ARCHIVE / call.label, ignore_errors=True)
    record = newest_record(root, ARCHIVE, call.label)
    for item in record.files if record else ():
        file_path(root, item).unlink(missing_ok=True)


def make(call: steps.Call) -> None:
    values = call.values
    note(values, "make", step=f"make-{call.label}", call=asdict(call))
    if values.get("kill"):
        os.kill(os.getpid(), 9)
    total = values.get("add", 0)
    for unit in call.units:
        record = newest_record(values["store"], ARCHIVE, unit)
        assert record is not None
        for item in record.files:
            total += len(file_path(values["store"], item).read_bytes())
            note(values, "open", step=f"make-{call.label}", unit=unit)
    for product in call.products:
        total += json.loads(Path(product).read_text(encoding="utf-8"))["total"]
    time.sleep(values.get("sleep", 0))
    if values.get("fail") == "configuration":
        raise ConfigurationError([Problem("setting", "is wrong", 1)])
    if "fail" in values:
        raise ProcessingError("damaged file")
    assert call.target is not None
    Path(call.target).parent.mkdir(parents=True, exist_ok=True)
    Path(call.target).write_text(json.dumps({"total": total}), encoding="utf-8")


class Bench:
    """A store, a source with a folder for each unit of ``sizes``, and the starts of one run.

    A unit whose name starts with ``pair`` has two files, of six and four tenths of its size.
    """

    def __init__(self, tmp: Path, sizes: dict[str, int], limit: int | None = 10**9, **settings: Any) -> None:
        self.tmp = tmp
        self.limit = limit
        self.store = tmp / "store"
        self.source = tmp / "source"
        self.log_file = tmp / "log"
        self.store.mkdir(parents=True)
        self.claim = claim_store(self.store, RUN)
        self.sizes = dict(sizes)
        self.starts = 0
        for name, size in self.sizes.items():
            folder = self.source / name
            folder.mkdir(parents=True)
            byte = name.encode()[:1]
            if name.startswith("pair"):
                (folder / "a").write_bytes(byte * (size * 6 // 10))
                (folder / "b").write_bytes(byte * (size * 4 // 10))
            else:
                (folder / "a").write_bytes(byte * size)
        default = {"raw_limit": "1 GB", "requests_per_source": {"default": 4}}
        self.settings = default | {"modes": {"local": {"cores": 4, "memory": "4 GB"}}} | settings

    def values(self, **more: Any) -> dict[str, Any]:
        return {"log": str(self.log_file), "store": str(self.store), **more}

    def unit(self, name: str, *, size: int | None = None, memory: int = 10**8, **more: Any) -> Unit:
        given = {key: more.pop(key) for key in ("requests", "repeats", "cores") if key in more}
        return Unit(
            name,
            "src",
            f"{HERE}:fetch",
            f"{HERE}:delete",
            memory,
            self.values(source=str(self.source), **more),
            size=self.sizes[name] if size is None else size,
            **given,
        )

    def product(self, name: str) -> Path:
        return self.tmp / "products" / f"{name}.json"

    def task(
        self,
        name: str,
        units: list[str] | None = None,
        *,
        needs: list[str] | None = None,
        held: list[Held] | None = None,
        repeats: int = 0,
        cores: int = 1,
        memory: int = 10**8,
        **more: Any,
    ) -> Task:
        return Task(
            name,
            f"{HERE}:make",
            str(self.product(name)),
            memory,
            self.values(**more),
            tuple(units or ()),
            tuple(needs or ()),
            tuple(held or ()),
            cores=cores,
            repeats=repeats,
        )

    def prepare(
        self,
        units: list[Unit],
        tasks: list[Task],
        *,
        keep: bool = False,
        mode: machine.Mode = "local",
        slurm: dict[str, str] | None = None,
    ) -> Bench:
        """Write the machine file and a new start folder with the workflow file and the profile."""
        work = Work(tuple(units), tuple(tasks), keep)
        self.order = space.find_order(work, self.limit)
        self.flow = graph.write_workflow(work, self.order)
        path = self.tmp / "machine.yaml"
        content = {"run": self.settings} | ({"slurm": slurm} if slurm else {})
        path.write_text(json.dumps(content), encoding="utf-8")
        profile = machine.write_profile(machine.read_settings(path, mode, ["src"]), mode, work)
        self.starts += 1
        self.folder = self.tmp / f"start-{self.starts}"
        (self.folder / "profile").mkdir(parents=True)
        (self.folder / steps.ENDINGS).mkdir()
        (self.folder / "Snakefile").write_text(self.flow.text, encoding="utf-8")
        (self.folder / "profile" / "config.yaml").write_text(profile, encoding="utf-8")
        return self

    def environment(self) -> dict[str, str]:
        """What a start adds to the environment: the code under test and a cache folder of its own."""
        return {
            "PYTHONPATH": os.pathsep.join([str(CHECKOUT / "src"), str(CHECKOUT)]),
            "XDG_CACHE_HOME": str(self.folder / "cache"),
        }

    def on_disk(self) -> dict[int, tuple[str, int]]:
        """The raw files in the store, by inode, so a file moved during the look counts once."""
        found: dict[int, tuple[str, int]] = {}
        for area in ("runs", "files"):
            for folder, _, names in os.walk(self.store / area):
                for name in names:
                    try:
                        status = os.stat(os.path.join(folder, name))
                    except FileNotFoundError:
                        continue
                    found[status.st_ino] = (name, status.st_size)
        return found

    def run(self) -> Bench:
        """Run Snakemake on the start folder while a watcher measures the raw bytes on disk."""
        self.peak = 0
        stop = threading.Event()

        def watch() -> None:
            while not stop.is_set():
                self.peak = max(self.peak, sum(size for _, size in self.on_disk().values()))
                time.sleep(0.002)

        watcher = threading.Thread(target=watch)
        watcher.start()
        try:
            with mock.patch.dict(os.environ, self.environment()):
                self.engine = machine.run_engine(self.folder)
        finally:
            stop.set()
            watcher.join()
        self.endings = {ending.step: ending for ending in steps.settle(self.folder, self.flow.steps)}
        self.status = steps.exit_status(self.endings.values())
        return self

    def log(self, *wanted: str) -> list[dict[str, Any]]:
        return entries(self.log_file, *wanted)

    def raw(self) -> list[str]:
        return sorted(name for name, _ in self.on_disk().values())

    def records(self) -> int:
        return len(list((self.store / "records" / ARCHIVE).glob("*.json")))

    def states(self) -> dict[str, str]:
        return {name: ending.state for name, ending in self.endings.items()}

    def not_done(self) -> list[str]:
        return sorted(name for name, state in self.states().items() if state != "done")

    def totals(self) -> dict[str, int]:
        return {
            path.stem: json.loads(path.read_text(encoding="utf-8"))["total"]
            for path in (self.tmp / "products").glob("*.json")
        }
