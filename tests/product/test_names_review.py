"""Review checks of the held name, the two-machine command and the records of `acquisition`."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from hydro_fetch.product import name_check
from hydro_fetch.product.container import payload_digest
from hydro_fetch.product.emit import EmitError, FromParents, ParentArtifact, emit, origin_from_records
from hydro_fetch.product.identity import SourceEntry
from hydro_fetch.product.names import HoldingError, hold_name
from hydro_fetch.product.record import Selection

from .test_names import _SRC, RUN, artifact, registry, request, sidecar  # noqa: F401


def _replace(held, target: Path) -> None:
    emit(
        artifact(held, value=2.0, physical={"quantity_kind": "rate"}),
        origin=FromParents([ParentArtifact(target)], lost_days={}),
        run_context=RUN,
    )


def test_a_replacement_that_fails_while_it_publishes_leaves_the_old_pair_under_the_name(tmp_path, monkeypatch):
    target = tmp_path / "product.nc"
    emit(artifact(target), origin=request(), run_context=RUN)
    old_digest = payload_digest(target)
    old_sidecar = sidecar(target).read_bytes()
    real_replace = os.replace

    def fail_on_new_product(source, destination):
        if Path(source).parent.name == "new" and Path(destination) == target:
            raise OSError("interrupted")
        real_replace(source, destination)

    monkeypatch.setattr(os, "replace", fail_on_new_product)
    with hold_name(target, "replacing-run", replace=True) as held, pytest.raises(OSError, match="interrupted"):
        _replace(held, target)
    monkeypatch.setattr(os, "replace", real_replace)

    assert target.exists()
    assert payload_digest(target) == old_digest
    assert sidecar(target).read_bytes() == old_sidecar


def test_a_name_whose_hold_has_ended_is_not_written_through(tmp_path):
    target = tmp_path / "product.nc"
    with hold_name(target, "run-a") as held:
        pass
    with pytest.raises((HoldingError, EmitError)):
        emit(artifact(held), origin=request(), run_context=RUN)
    assert not target.exists()


def _run_both(directory: Path) -> name_check.Verdict:
    threads = [threading.Thread(target=name_check.run_rank, args=(directory, rank, 1)) for rank in (0, 1)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=90)
    assert not any(thread.is_alive() for thread in threads)
    # Both ranks ran on this machine; a second host name lets the summary judge them.
    result = json.loads((directory / "result-1.json").read_text(encoding="utf-8"))
    result["host"] = "another-host"
    (directory / "result-1.json").write_text(json.dumps(result), encoding="utf-8")
    return name_check.summarize(directory)


def test_a_late_start_signal_on_a_working_lock_is_not_reported_as_unsupported(tmp_path, monkeypatch):
    """A shared file system shows one machine's signal to the other late. The lock here works."""
    real_wait = name_check._wait_for

    def late(path: Path) -> None:
        real_wait(path)
        if path.name.endswith("moment.ready-0"):
            time.sleep(0.5)

    monkeypatch.setattr(name_check, "_wait_for", late)
    assert _run_both(tmp_path / "probe").moment != "not supported"


def test_a_lock_the_other_machine_cannot_see_does_not_pass_the_killed_holder_case(tmp_path, monkeypatch):
    """The asker is given the name at once whatever the holder does, as under a node-local lock."""
    real_hold = name_check.hold_name

    @contextmanager
    def node_local(path, run, **kwargs):
        if Path(path).parent.name.startswith("killed-"):
            yield SimpleNamespace(waited_for=None, waited=False)
        else:
            with real_hold(path, run, **kwargs) as held:
                yield held

    monkeypatch.setattr(name_check, "hold_name", node_local)
    assert _run_both(tmp_path / "probe").killed != "supported"


def test_records_written_by_acquisition_in_another_process_give_the_origin(tmp_path):
    code = (
        "import sys\n"
        "from hydro_fetch.acquisition.records import RetrievalRecord, RetrievedFile, append\n"
        "item = RetrievedFile(name='unit.grib', address='https://example.org/unit.grib',\n"
        "    retrieved_at='2026-02-02T00:00:00Z', length=10, sha256='0' * 64, mark=None,\n"
        "    days=('2026-01-01',), area='coverage of the gauges', path='files/unit.grib')\n"
        "record = RetrievalRecord(archive='gauges', unit='u1', claim=1, run='run-1', job='j1',\n"
        "    kept=True, previous=None, files=(item,))\n"
        "print(append(sys.argv[1], 'gauges', record, 1))\n"
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(_SRC), env.get("PYTHONPATH")]))
    written = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path)], check=True, capture_output=True, text=True, env=env
    )
    record = json.loads(Path(written.stdout.strip()).read_text(encoding="utf-8"))
    origin = origin_from_records(
        [Selection(record, ["unit.grib"])], source=SourceEntry("gauges", "1", "observed"), lost_days={}
    )
    (retrieval,) = origin.retrievals
    assert (retrieval.name, retrieval.sha256, retrieval.mark) == ("unit.grib", "0" * 64, None)
    assert emit(artifact(tmp_path / "product.nc"), origin=origin, run_context=RUN).exists()
