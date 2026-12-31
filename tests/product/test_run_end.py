"""The end of a run written into the sidecars of the files that run wrote."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest
import xarray as xr

from hydro_fetch.product.emit import (
    Artifact,
    EmitError,
    FromProducts,
    FromRequest,
    Result,
    RunContext,
    emit,
    stamp_run_end,
)
from hydro_fetch.product.identity import SourceEntry
from hydro_fetch.product.names import SIDECAR_SUFFIX, hold_name

from .test_results import AGREE, PHYSICAL, RETRIEVAL, SPAN, product, registry  # noqa: F401

emit_module = importlib.import_module("hydro_fetch.product.emit")

END = {"run_end": "2026-03-01T12:00:00+00:00", "run_duration": "PT1H"}
STAMP = {"run_id": "run-1", **END}
# 06:00 at -05:00 is 11:00 UTC, one hour before the end.
BASE = {"run_id": "run-1", "run_start": "2026-03-01T06:00:00-05:00", "host": "node-1"}


@pytest.fixture(params=["netcdf", "zarr", "result"])
def write(request, tmp_path_factory):
    """Return a writer of one file of the parametrized sort with the given facts of its run."""
    kind = request.param
    source = product(tmp_path_factory.mktemp("source"), "source.nc") if kind == "result" else None

    def write_file(target, facts=BASE, value=1.0):
        if kind == "result":
            data = xr.Dataset({"score": ("x", [value], {"units": "1"})})
            artifact = Result(data, target, "netcdf", ["score"])
            origin = FromProducts({"left": [str(source)]}, (AGREE,), ("2026-01-01/2026-01-02",), (), {"share": 0.5})
        else:
            data = xr.Dataset({"rain": ("x", [value] * 3, {"units": "mm/h"})})
            artifact = Artifact(data, target, "grid", kind, SPAN, SPAN, ["rain"], physical=PHYSICAL)
            origin = FromRequest(SourceEntry("gauges", "1", "observed"), [RETRIEVAL], (), {})
        return emit(artifact, origin=origin, run_context=RunContext("code", "cfg", facts))

    return write_file


def sidecar(path: Path) -> Path:
    return path.with_name(path.name + SIDECAR_SUFFIX)


def state(path: Path) -> tuple:
    """Return the bytes, inode and file time of a file."""
    stat = path.stat()
    return path.read_bytes(), stat.st_ino, stat.st_mtime_ns


def artifact_state(path: Path) -> dict:
    files = [path] if path.is_file() else sorted(item for item in path.rglob("*") if item.is_file())
    return {str(item): state(item) for item in files}


def tree(directory: Path) -> dict:
    return {str(item): item.read_bytes() for item in sorted(directory.rglob("*")) if item.is_file()}


@pytest.mark.parametrize("held", [{}, {"run_end": END["run_end"]}, {"run_duration": END["run_duration"]}])
def test_the_missing_facts_are_added_as_emit_would_have_written_them(tmp_path, write, held):
    path = write(tmp_path / "stamped" / "a", {**BASE, **held})
    full = write(tmp_path / "full" / "a", {**BASE, **END})
    before = artifact_state(path)

    assert stamp_run_end([path], **STAMP) == (path,)

    assert sidecar(path).read_bytes() == sidecar(full).read_bytes()
    assert artifact_state(path) == before


def test_equal_facts_change_nothing(tmp_path, write):
    path = write(tmp_path / "a", {**BASE, **END})
    before = state(sidecar(path))

    assert stamp_run_end([path], **STAMP) == ()

    assert state(sidecar(path)) == before


def test_a_call_after_a_kill_stamps_the_files_that_are_left(tmp_path, write):
    paths = [write(tmp_path / name) for name in ("a", "b", "c")]
    stamp_run_end(paths[:1], **STAMP)
    first = state(sidecar(paths[0]))

    assert stamp_run_end(paths, **STAMP) == tuple(paths[1:])

    assert state(sidecar(paths[0])) == first
    assert stamp_run_end(paths, **STAMP) == ()


@pytest.mark.parametrize(
    "facts",
    [
        {**BASE, "run_end": "2026-03-01T13:00:00+00:00"},
        {**BASE, "run_duration": "PT2H"},
        {**BASE, "run_id": "run-2"},
        {"run_start": BASE["run_start"], "host": "node-1"},
        # 08:00 at -05:00 is 13:00 UTC: after the end, though its clock reads earlier.
        {**BASE, "run_start": "2026-03-01T08:00:00-05:00"},
        {**BASE, "run_start": "2026-03-01T06:00:00"},
        {**BASE, "run_start": "yesterday"},
    ],
    ids=["end", "duration", "run_id", "no_run_id", "start_after_end", "start_no_offset", "start_no_time"],
)
def test_one_refused_file_leaves_every_sidecar_as_it_was(tmp_path, write, facts):
    good = write(tmp_path / "good")
    bad = write(tmp_path / "bad", facts)
    before = tree(tmp_path)

    with pytest.raises(EmitError) as refused:
        stamp_run_end([good, bad], **STAMP)

    assert str(bad) in str(refused.value) and str(good) not in str(refused.value)
    assert tree(tmp_path) == before


@pytest.mark.parametrize("damage", ["no_artifact", "no_sidecar", "unreadable_sidecar"])
def test_a_missing_or_unreadable_file_is_refused_and_no_file_is_made(tmp_path, write, damage):
    good = write(tmp_path / "good")
    bad = write(tmp_path / "bad")
    if damage == "no_artifact":
        bad.rename(tmp_path / "moved")
    elif damage == "no_sidecar":
        sidecar(bad).unlink()
    else:
        sidecar(bad).write_text("{", encoding="utf-8")
    before = tree(tmp_path)

    with pytest.raises(EmitError) as refused:
        stamp_run_end([good, bad], **STAMP)

    assert str(bad) in str(refused.value)
    assert tree(tmp_path) == before


def test_a_file_replaced_during_the_call_is_left_and_named(tmp_path, write, monkeypatch):
    first, second, third = paths = [write(tmp_path / name) for name in ("a", "b", "c")]
    replaced = []

    def replace_then_hold(path, run, **options):
        if path == second:
            with hold_name(path, "other", replace=True) as held:
                write(held, {"run_id": "run-2"}, value=2.0)
            replaced.append(sidecar(second).read_bytes())
        return hold_name(path, run, **options)

    monkeypatch.setattr(emit_module, "hold_name", replace_then_hold)

    with pytest.raises(EmitError) as refused:
        stamp_run_end(paths, **STAMP)

    assert str(second) in str(refused.value)
    assert str(first) not in str(refused.value) and str(third) not in str(refused.value)
    assert sidecar(second).read_bytes() == replaced[0]
    assert stamp_run_end([first, third], **STAMP) == ()


@pytest.mark.parametrize(
    "facts",
    [{**STAMP, "run_end": "2026-03-01T12:00:00"}, {**STAMP, "run_id": ""}, {**STAMP, "run_duration": ""}],
    ids=["end_no_offset", "empty_run_id", "empty_duration"],
)
def test_a_bad_fact_is_refused_before_any_file_is_read(tmp_path, facts):
    absent = tmp_path / "absent.nc"

    with pytest.raises(EmitError) as refused:
        stamp_run_end([absent], **facts)

    assert str(absent) not in str(refused.value)
    assert list(tmp_path.iterdir()) == []
