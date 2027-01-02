"""Holding the name of a product: one holder at a time, recovery, replacement and listings."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import replace
from datetime import date
from pathlib import Path

import numpy as np
import pytest
import xarray as xr

from hydro_fetch.product import options
from hydro_fetch.product.container import payload_digest
from hydro_fetch.product.emit import (
    Artifact,
    EmitError,
    FromParents,
    FromProducts,
    FromRequest,
    ParentArtifact,
    Result,
    RunContext,
    emit,
)
from hydro_fetch.product.identity import MethodStep, SourceEntry, reconstruct_identity
from hydro_fetch.product.names import (
    HIDDEN,
    SIDECAR_SUFFIX,
    SameThreadHoldError,
    Standing,
    hold_name,
    name_folder,
    recover,
)
from hydro_fetch.product.names import NameWaitTimeout as WaitTimeout
from hydro_fetch.product.projection import open_file
from hydro_fetch.product.record import ROOT_ID, Retrieval
from hydro_fetch.product.relation import stored_files
from hydro_fetch.product.result import is_result_file

REGISTRY = """
decisions:
  estimator:
    text: an entry of a test
    owner: correction
    policy: selection_required
    options:
      ratio:
        text: an entry of a test
        state: supported
        gives: product
        value_version: "1"
        implementation: "m:f"
        window_dependence: {temporal: independent, spatial: independent}
        margins:
          input: {cells: 0, days_before: 0, days_after: 0}
        result_grid: {input: input}
        kinds:
          - accepts: {input: {kind: rate, time: period}}
            gives: {kind: rate, time: period}
  compare:
    text: an entry of a test
    owner: test
    policy: selection_required
    options:
      agreement:
        text: an entry of a test
        state: supported
        gives: result
        value_version: "1"
        implementation: "m:f"
        roles: {left: one, right: one}
        kinds:
          - accepts: {left: {kind: rate, time: period}, right: {kind: rate, time: period}}
        vertical_datum: refused
datasets:
  gauges:
    text: an entry of a test
    state: supported
    quantities:
      rain: {kind: rate, time: period, closing_file: same_day}
    classes: [grid]
    axes: [valid_time]
    arose: observed
    version: "1"
    first_day: "2026-01-01"
    grid: {crs: EPSG:4326, x: [0, 1], y: [0, 1], nx: 2, ny: 2}
shared:
  value_version: "1"
  libraries:
    numpy: ["2.0"]
    xarray: ["2026.9.0"]
    zarr: ["3.1.6"]
    netcdf4: ["1.7.6"]
    shapely: ["2.2.0"]
    rioxarray: ["0.19.0"]
    rasterio: ["0.19.0"]
    pandas: ["3.1.2"]
    pint: ["0.25.3"]
    geopandas: ["1.2.1"]
    eccodes: ["2.51.0"]
    eccodeslib: ["2.50.2.38"]
    pyproj: ["3.8.0"]
units:
  rate: mm/h
  amount: mm
  level: m
"""
SPAN = {"valid_time": ["2026-01-01T00:00Z", "2026-02-01T00:00Z"]}
RUN = RunContext("abc123", "def456", {"host": "node-1"})
RETRIEVAL = Retrieval(
    "https://example.org/unit.grib",
    "2026-02-02T00:00:00Z",
    10,
    "0" * 64,
    "gauges",
    "unit.grib",
    ("2026-01-01", "2026-01-01"),
    "coverage of the gauges",
    "mark-1",
)
PHYSICAL = {
    "units": "mm/h",
    "quantity_kind": "rate",
    "timestep": "PT1H",
    "timezone": "UTC",
    "crs": "EPSG:4326",
    "time_stamp_position": "interval_start",
}
_SRC = Path(__file__).resolve().parents[2] / "src"


@pytest.fixture(autouse=True)
def registry(tmp_path_factory, monkeypatch):
    path = tmp_path_factory.mktemp("registry") / "options.yaml"
    path.write_text(REGISTRY, encoding="utf-8")
    monkeypatch.setattr(options, "REGISTRY_PATH", path)


def artifact(path, format="netcdf", product_class="grid", physical=PHYSICAL, value=1.0):
    data = xr.Dataset({"rain": ("x", np.full(3, value, dtype="float32"))})
    return Artifact(data, path, product_class, format, SPAN, SPAN, ["rain"], physical=physical)


def request():
    return FromRequest(SourceEntry("gauges", "1", "observed"), [RETRIEVAL], (), {})


def result_payload(path, format="netcdf", value=1.0):
    data = xr.Dataset({"rain": ("x", np.full(3, value, dtype="float32"), {"units": "mm/h"})})
    return Result(data, path, format, ["rain"])


def result_origin(directory: Path):
    source = directory / "inputs" / "source.nc"
    if not source.exists():
        emit(artifact(source), origin=request(), run_context=RUN)
    step = MethodStep("compare", "agreement", produces=("rain",))
    return FromProducts({"left": [str(source)]}, (step,), [], [], {})


def sidecar(path: Path) -> Path:
    return path.with_name(path.name + SIDECAR_SUFFIX)


def holder_child(path: Path, run: str, seconds: float) -> subprocess.Popen[str]:
    code = (
        "import sys, time\n"
        "from hydro_fetch.product.names import hold_name\n"
        "with hold_name(sys.argv[1], sys.argv[2]):\n"
        "    print('held', flush=True)\n"
        "    time.sleep(float(sys.argv[3]))\n"
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(_SRC), env.get("PYTHONPATH")]))
    process = subprocess.Popen(
        [sys.executable, "-c", code, str(path), run, str(seconds)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    assert process.stdout is not None
    assert process.stdout.readline().strip() == "held"
    return process


def test_a_held_name_stands_empty_then_finished_and_a_plain_emit_refuses_it(tmp_path, capsys):
    target = tmp_path / "product.nc"
    with hold_name(target, "run-a") as held:
        assert held.standing is None
        assert not os.path.lexists(target)
        written = emit(artifact(held), origin=request(), run_context=RUN)
        assert written == target
        assert held.standing == Standing(product=target, record=sidecar(target))
    assert target.exists() and sidecar(target).exists()
    assert recover(target, name_folder(target)) == Standing(product=target, record=sidecar(target))
    assert (name_folder(target) / "lock").is_file()

    before_bytes = target.read_bytes()
    before_sidecar = sidecar(target).read_bytes()
    before_time = target.stat().st_mtime_ns
    with pytest.raises(EmitError, match="already exists"):
        emit(artifact(target, value=2.0), origin=request(), run_context=RUN)
    assert target.read_bytes() == before_bytes
    assert sidecar(target).read_bytes() == before_sidecar
    assert target.stat().st_mtime_ns == before_time
    assert capsys.readouterr().out == ""


def test_a_second_request_in_the_same_thread_is_refused(tmp_path):
    target = tmp_path / "product.nc"
    with (
        hold_name(target, "run-a"),
        pytest.raises(SameThreadHoldError, match="this thread"),
        hold_name(target, "run-b"),
    ):
        pass
    with hold_name(target, "run-c") as held:
        assert held.standing is None


def test_runs_that_hold_different_names_do_not_wait(tmp_path):
    with hold_name(tmp_path / "a.nc", "run-a") as first, hold_name(tmp_path / "b.nc", "run-b") as second:
        assert first.standing is None and second.standing is None


def test_a_waiting_run_reports_the_holder_and_gets_the_name_after(tmp_path, capsys):
    target = tmp_path / "product.nc"
    child = holder_child(target, "holder-run", 0.8)
    try:
        started = time.monotonic()
        with hold_name(target, "waiter-run") as held:
            elapsed = time.monotonic() - started
            assert held.waited_for is not None
            assert held.waited_for.run == "holder-run"
            assert held.standing is None
    finally:
        child.wait(timeout=30)
    assert elapsed >= 0.4
    message = capsys.readouterr().err
    assert "holder-run" in message and "waiting for the name" in message


def test_a_wait_past_its_timeout_is_refused_naming_the_holder(tmp_path):
    target = tmp_path / "product.nc"
    child = holder_child(target, "holder-run", 5.0)
    try:
        with pytest.raises(WaitTimeout, match="holder-run"), hold_name(target, "waiter-run", timeout=0.2):
            pass
    finally:
        child.kill()
        child.wait(timeout=30)


def test_a_killed_holder_gives_the_name_free_and_keeps_the_lock_file(tmp_path):
    target = tmp_path / "product.nc"
    child = holder_child(target, "doomed-run", 30.0)
    child.kill()
    child.wait(timeout=30)
    assert (name_folder(target) / "lock").is_file()
    with hold_name(target, "next-run") as held:
        assert held.waited_for is None
        assert held.standing is None


def test_two_threads_asking_for_one_plain_path_write_once_and_the_other_refuses(tmp_path):
    target = tmp_path / "product.nc"
    outcomes: list[str] = []

    def run(index: int) -> None:
        try:
            emit(artifact(target, value=float(index)), origin=request(), run_context=RUN)
            outcomes.append("written")
        except EmitError:
            outcomes.append("refused")

    threads = [threading.Thread(target=run, args=(index,)) for index in (1, 2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert sorted(outcomes) == ["refused", "written"]
    assert target.exists() and sidecar(target).exists()


@pytest.mark.parametrize("format", ["netcdf", "zarr"])
def test_a_new_pair_left_in_new_is_removed_and_the_old_pair_stands(tmp_path, format):
    target = tmp_path / "product.nc" if format == "netcdf" else tmp_path / "product.zarr"
    emit(artifact(target, format), origin=request(), run_context=RUN)
    old_digest = payload_digest(target)
    old_sidecar = sidecar(target).read_bytes()
    new_path = tmp_path / f"new.{format}"
    emit(artifact(new_path, format, value=2.0), origin=request(), run_context=RUN)
    name_dir = name_folder(target)
    (name_dir / "new").mkdir(parents=True)
    for item in (new_path, sidecar(new_path)):
        os.replace(item, name_dir / "new" / item.name.replace(".new", ""))
    with hold_name(target, "next-run") as held:
        assert held.standing == Standing(product=target, record=sidecar(target))
        assert not (name_dir / "new").exists()
    assert payload_digest(target) == old_digest
    assert sidecar(target).read_bytes() == old_sidecar
    assert not (name_dir / "aside").exists()


def _copy(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source.is_dir():
        import shutil

        shutil.copytree(source, destination)
    else:
        destination.write_bytes(source.read_bytes())


@pytest.mark.parametrize("format", ["netcdf", "zarr"])
@pytest.mark.parametrize("step", [0, 1, 2, 3, 4, 5])
def test_recovery_after_a_kill_at_each_step_of_a_replacement(tmp_path, format, step):
    target = tmp_path / "product.nc" if format == "netcdf" else tmp_path / "product.zarr"
    emit(artifact(target, format), origin=request(), run_context=RUN)
    old_digest = payload_digest(target)
    old_sidecar = sidecar(target).read_bytes()
    control = tmp_path / "control" / target.name
    control.parent.mkdir()
    emit(
        artifact(control, format, value=2.0, physical={"quantity_kind": "rate"}),
        origin=FromParents([ParentArtifact(target)], lost_days={}),
        run_context=RUN,
    )
    new_digest = payload_digest(control)
    new_sidecar = sidecar(control).read_bytes()
    assert new_digest != old_digest

    name_dir = name_folder(target)
    new_dir = name_dir / "new"
    replacing = name_dir / "replacing"
    aside = name_dir / "aside"
    record = sidecar(target)
    if step == 0:
        _copy(control, new_dir / target.name)
        _copy(sidecar(control), new_dir / (target.name + SIDECAR_SUFFIX))
    elif step == 1:
        replacing.mkdir(parents=True)
        os.replace(target, replacing / target.name)
        _copy(control, new_dir / target.name)
        _copy(sidecar(control), new_dir / (target.name + SIDECAR_SUFFIX))
    elif step == 2:
        replacing.mkdir(parents=True)
        os.replace(target, replacing / target.name)
        os.replace(record, replacing / (target.name + SIDECAR_SUFFIX))
        _copy(control, new_dir / target.name)
        _copy(sidecar(control), new_dir / (target.name + SIDECAR_SUFFIX))
    elif step == 3:
        replacing.mkdir(parents=True)
        os.replace(target, replacing / target.name)
        os.replace(record, replacing / (target.name + SIDECAR_SUFFIX))
        _copy(sidecar(control), record)
        _copy(control, new_dir / target.name)
    elif step == 4:
        replacing.mkdir(parents=True)
        os.replace(target, replacing / target.name)
        os.replace(record, replacing / (target.name + SIDECAR_SUFFIX))
        _copy(sidecar(control), record)
        _copy(control, target)
    else:
        replacing.mkdir(parents=True)
        os.replace(target, replacing / target.name)
        os.replace(record, replacing / (target.name + SIDECAR_SUFFIX))
        _copy(sidecar(control), record)
        _copy(control, target)
        aside.mkdir(parents=True)
        os.replace(replacing, aside / "1")

    with hold_name(target, "next-run") as held:
        assert held.standing == Standing(product=target, record=record)
        assert not new_dir.exists() and not replacing.exists()
    kept = sorted(aside.iterdir()) if aside.exists() else []
    if step in (0, 1, 2, 3):
        assert payload_digest(target) == old_digest
        assert record.read_bytes() == old_sidecar
        assert kept == []
    else:
        assert payload_digest(target) == new_digest
        assert record.read_bytes() == new_sidecar
        assert [item.name for item in kept] == ["1"]
        assert payload_digest(kept[0] / target.name) == old_digest
        assert (kept[0] / (target.name + SIDECAR_SUFFIX)).read_bytes() == old_sidecar
        assert stored_files(tmp_path) == [target]
    assert reconstruct_identity(target) is not None


@pytest.mark.parametrize("format", ["netcdf", "zarr"])
def test_a_replacement_keeps_each_older_product_aside_and_a_refusal_keeps_the_old_pair(tmp_path, format):
    target = tmp_path / "product.nc" if format == "netcdf" else tmp_path / "product.zarr"
    emit(artifact(target, format), origin=request(), run_context=RUN)
    old_digest = payload_digest(target)
    old_sidecar = sidecar(target).read_bytes()
    before_time = target.stat().st_mtime_ns

    bad = dict(PHYSICAL)
    bad["units"] = "mm"
    with hold_name(target, "refusing-run", replace=True) as held, pytest.raises(EmitError):
        emit(
            artifact(held, format, value=9.0, physical=bad),
            origin=FromParents([ParentArtifact(target)], lost_days={}),
            run_context=RUN,
        )
    assert payload_digest(target) == old_digest
    assert sidecar(target).read_bytes() == old_sidecar
    assert target.stat().st_mtime_ns == before_time
    assert not (name_folder(target) / "aside").exists()

    digests = [old_digest]
    sidecars = [old_sidecar]
    for number in (2, 3):
        with hold_name(target, f"replace-{number}", replace=True) as held:
            emit(
                artifact(held, format, value=float(number), physical={"quantity_kind": "rate"}),
                origin=FromParents([ParentArtifact(target)], lost_days={}),
                run_context=RUN,
            )
        digests.append(payload_digest(target))
        sidecars.append(sidecar(target).read_bytes())
    aside = name_folder(target) / "aside"
    kept = sorted(aside.iterdir(), key=lambda item: int(item.name))
    assert [item.name for item in kept] == ["1", "2"]
    for item, digest, record in zip(kept, digests[:2], sidecars[:2], strict=True):
        assert payload_digest(item / target.name) == digest
        assert (item / (target.name + SIDECAR_SUFFIX)).read_bytes() == record
    assert payload_digest(target) == digests[2]
    assert sidecar(target).read_bytes() == sidecars[2]
    assert stored_files(tmp_path) == [target]


def test_a_write_through_a_held_name_without_replace_refuses_a_finished_product(tmp_path):
    target = tmp_path / "product.nc"
    emit(artifact(target), origin=request(), run_context=RUN)
    before = target.read_bytes()
    with hold_name(target, "reader", replace=False) as held:
        assert held.standing is not None
    with hold_name(target, "reader", replace=False) as held, pytest.raises(EmitError, match="already exists"):
        emit(artifact(held, value=2.0), origin=request(), run_context=RUN)
    assert target.read_bytes() == before


def test_stored_files_lists_finished_products_and_passes_over_hidden_names(tmp_path):
    first = emit(artifact(tmp_path / "a.nc"), origin=request(), run_context=RUN)
    second = emit(artifact(tmp_path / "b.nc"), origin=request(), run_context=RUN)
    (tmp_path / "unfinished.nc").write_bytes(b"partial")
    hidden = tmp_path / ".hidden.nc"
    hidden.write_bytes(b"partial")
    sidecar(hidden).write_text("{}", encoding="utf-8")
    sidecar(tmp_path / "lone.provenance.json").write_text("{}", encoding="utf-8")
    assert stored_files(tmp_path) == [first, second]
    assert stored_files(tmp_path / "absent") == []
    record = sidecar(first).read_text(encoding="utf-8")
    assert ROOT_ID in record and HIDDEN not in {p.name for p in stored_files(tmp_path)}


def test_name_check_runs_both_cases_and_summarizes_them(tmp_path):
    from hydro_fetch.product import name_check

    directory = tmp_path / "probe"
    threads = [threading.Thread(target=name_check.run_rank, args=(directory, rank, 2)) for rank in (0, 1)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)
    assert all(not thread.is_alive() for thread in threads)
    result = json.loads((directory / "result-1.json").read_text(encoding="utf-8"))
    result["host"] = "another-host"
    (directory / "result-1.json").write_text(json.dumps(result), encoding="utf-8")
    verdict = name_check.summarize(directory)
    assert verdict.moment == "supported" and verdict.killed == "supported"
    assert verdict.text == "supported" and verdict.code == 0
    text = "\n".join(verdict.lines)
    assert "two runs at the same moment: supported" in text
    assert "a holder that is killed: supported" in text
    assert "another-host" in text
    with pytest.raises(FileExistsError, match="fresh directory"):
        name_check.run_rank(directory, 0, 1)


def test_name_check_refuses_two_hosts_that_both_take_the_name_or_a_stuck_asker(tmp_path):
    from hydro_fetch.product import name_check

    def write(directory: Path, rank: int, host: str, moment: list[str], killed: list[str]) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        data = {"schema": 1, "rank": rank, "host": host, "starts": len(moment), "moment": moment, "killed": killed}
        (directory / f"result-{rank}.json").write_text(json.dumps(data), encoding="utf-8")

    good = tmp_path / "good"
    write(good, 0, "host-a", ["won"], ["holder"])
    write(good, 1, "host-b", ["waited"], ["freed"])
    assert name_check.summarize(good).text == "supported"

    both = tmp_path / "both"
    write(both, 0, "host-a", ["won"], ["holder"])
    write(both, 1, "host-b", ["won"], ["freed"])
    verdict = name_check.summarize(both)
    assert verdict.moment == "not supported" and verdict.text == "not supported"

    stuck = tmp_path / "stuck"
    write(stuck, 0, "host-a", ["won"], ["holder"])
    write(stuck, 1, "host-b", ["waited"], ["stuck"])
    verdict = name_check.summarize(stuck)
    assert verdict.killed == "not supported" and verdict.text == "not supported"

    same_host = tmp_path / "same"
    write(same_host, 0, "host-a", ["won"], ["holder"])
    write(same_host, 1, "host-a", ["waited"], ["freed"])
    assert name_check.summarize(same_host).text == "no verdict"
    assert name_check.summarize(same_host).code == 3


def test_a_result_is_refused_under_a_finished_name_and_replaces_only_when_asked(tmp_path):
    target = tmp_path / "result.nc"
    emit(result_payload(target), origin=result_origin(tmp_path), run_context=RUN)
    before = target.read_bytes()
    record_path = sidecar(target)
    before_sidecar = record_path.read_bytes()
    before_time = target.stat().st_mtime_ns
    with pytest.raises(EmitError, match="already exists"):
        emit(result_payload(target, value=2.0), origin=result_origin(tmp_path), run_context=RUN)
    assert target.read_bytes() == before
    assert record_path.read_bytes() == before_sidecar
    with hold_name(target, "reader", replace=False) as held:
        assert held.standing == Standing(product=target, record=record_path)
    with hold_name(target, "reader", replace=False) as held, pytest.raises(EmitError, match="already exists"):
        emit(result_payload(held, value=3.0), origin=result_origin(tmp_path), run_context=RUN)
    assert target.read_bytes() == before

    old_digest = payload_digest(target)
    with hold_name(target, "replacer", replace=True) as held:
        emit(result_payload(held, value=4.0), origin=result_origin(tmp_path), run_context=RUN)
    assert target.read_bytes() != before
    assert payload_digest(target) != old_digest
    aside = name_folder(target) / "aside" / "1"
    assert payload_digest(aside / target.name) == old_digest
    assert (aside / (target.name + SIDECAR_SUFFIX)).read_bytes() == before_sidecar
    assert target.stat().st_mtime_ns > before_time
    assert stored_files(tmp_path) == []


@pytest.mark.parametrize("format", ["netcdf", "zarr"])
@pytest.mark.parametrize("step", [0, 1, 2, 3, 4, 5])
def test_recovery_after_a_kill_at_each_step_of_a_replacement_of_a_result(tmp_path, format, step):
    target = tmp_path / "result.nc" if format == "netcdf" else tmp_path / "result.zarr"
    emit(result_payload(target, format), origin=result_origin(tmp_path), run_context=RUN)
    old_digest = payload_digest(target)
    old_sidecar = sidecar(target).read_bytes()
    control = tmp_path / "control" / target.name
    control.parent.mkdir()
    emit(result_payload(control, format, value=2.0), origin=result_origin(tmp_path), run_context=RUN)
    new_digest = payload_digest(control)
    new_sidecar = sidecar(control).read_bytes()
    assert new_digest != old_digest

    name_dir = name_folder(target)
    new_dir = name_dir / "new"
    replacing = name_dir / "replacing"
    aside = name_dir / "aside"
    record = sidecar(target)
    if step == 0:
        _copy(control, new_dir / target.name)
        _copy(sidecar(control), new_dir / (target.name + SIDECAR_SUFFIX))
    elif step == 1:
        replacing.mkdir(parents=True)
        os.replace(target, replacing / target.name)
        _copy(control, new_dir / target.name)
        _copy(sidecar(control), new_dir / (target.name + SIDECAR_SUFFIX))
    elif step == 2:
        replacing.mkdir(parents=True)
        os.replace(target, replacing / target.name)
        os.replace(record, replacing / (target.name + SIDECAR_SUFFIX))
        _copy(control, new_dir / target.name)
        _copy(sidecar(control), new_dir / (target.name + SIDECAR_SUFFIX))
    elif step == 3:
        replacing.mkdir(parents=True)
        os.replace(target, replacing / target.name)
        os.replace(record, replacing / (target.name + SIDECAR_SUFFIX))
        _copy(sidecar(control), record)
        _copy(control, new_dir / target.name)
    elif step == 4:
        replacing.mkdir(parents=True)
        os.replace(target, replacing / target.name)
        os.replace(record, replacing / (target.name + SIDECAR_SUFFIX))
        _copy(sidecar(control), record)
        _copy(control, target)
    else:
        replacing.mkdir(parents=True)
        os.replace(target, replacing / target.name)
        os.replace(record, replacing / (target.name + SIDECAR_SUFFIX))
        _copy(sidecar(control), record)
        _copy(control, target)
        aside.mkdir(parents=True)
        os.replace(replacing, aside / "1")

    with hold_name(target, "next-run") as held:
        assert held.standing == Standing(product=target, record=record)
        assert not new_dir.exists() and not replacing.exists()
    kept = sorted(aside.iterdir()) if aside.exists() else []
    if step in (0, 1, 2, 3):
        assert payload_digest(target) == old_digest
        assert record.read_bytes() == old_sidecar
        assert kept == []
    else:
        assert payload_digest(target) == new_digest
        assert record.read_bytes() == new_sidecar
        assert [item.name for item in kept] == ["1"]
        assert payload_digest(kept[0] / target.name) == old_digest
        assert (kept[0] / (target.name + SIDECAR_SUFFIX)).read_bytes() == old_sidecar
    assert stored_files(tmp_path) == []
    with open_file(target) as opened:
        assert opened.sort == "result"
        assert is_result_file(opened.values)


def test_a_killed_holder_gives_a_result_name_free_and_keeps_the_lock_file(tmp_path):
    target = tmp_path / "result.nc"
    child = holder_child(target, "doomed-run", 30.0)
    child.kill()
    child.wait(timeout=30)
    assert (name_folder(target) / "lock").is_file()
    with hold_name(target, "next-run") as held:
        assert held.waited_for is None
        assert held.standing is None
        emit(result_payload(held), origin=result_origin(tmp_path), run_context=RUN)
    with open_file(target) as opened:
        assert opened.sort == "result"
        assert is_result_file(opened.values)


def test_stored_files_of_given_days_are_those_whose_recorded_span_meets_them(tmp_path):
    """The record decides, not the file name; a result meets no days."""
    store = tmp_path / "store"
    store.mkdir()
    spans = {
        "a_around": ("2026-01-01T00:00Z", "2026-01-09T00:00Z", "interval_start"),
        "b_20260101_inside": ("2026-01-03T05:00Z", "2026-01-03T06:00Z", "interval_start"),
        "c_into": ("2026-01-02T23:00Z", "2026-01-03T00:00Z", "interval_start"),
        "d_ends_before": ("2026-01-02T00:00Z", "2026-01-03T00:00Z", "interval_end"),
        "e_after": ("2026-01-05T00:00Z", "2026-01-05T01:00Z", "interval_start"),
    }
    paths = {}
    for name, (first, last, position) in spans.items():
        span = {"valid_time": [first, last]}
        made = artifact(store / f"{name}.nc", physical={**PHYSICAL, "time_stamp_position": position})
        paths[name] = emit(replace(made, extent=span, requested_extent=span), origin=request(), run_context=RUN)
    emit(result_payload(store / "f_result.nc"), origin=result_origin(tmp_path), run_context=RUN)

    days = (date(2026, 1, 3), date(2026, 1, 4))

    assert stored_files(store, days=days) == [paths["a_around"], paths["b_20260101_inside"], paths["c_into"]]
    assert stored_files(store) == list(paths.values())
