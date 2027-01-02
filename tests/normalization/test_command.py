"""The command: one product after the other, refusals, exit status and two runs at once."""

from __future__ import annotations

import json
import os
import threading
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pytest

from hydro_fetch.failures import ConfigurationError
from hydro_fetch.normalization import command, values
from hydro_fetch.product import names
from hydro_fetch.product.record import SIDECAR_SUFFIX
from tests.normalization.test_normalize import World, field, read

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")

DAYS = [date(2024, 1, n) for n in (1, 2, 3)]
HOURS = ((0, 0), (23, 58))


def arguments(world: World, folder: Path, format: str = "zarr", *more: str) -> list[str]:
    """The arguments of the command for the request of the world, saved with its plan."""
    listing = world.listing("mrms_v12", DAYS[0], DAYS[-1])
    world.request("mrms_v12", DAYS[0], DAYS[-1], listing).save(folder / "request.json")
    (folder / "plan.json").write_text(json.dumps(world.plan), encoding="utf-8")
    return [
        "--request", str(folder / "request.json"),
        "--label", "rain",
        "--plan", str(folder / "plan.json"),
        "--root", str(world.root),
        "--output", str(folder / "out"),
        "--format", format,
        "--run", "run-a",
        *more,
    ]  # fmt: skip


def nothing_stands(target: Path) -> bool:
    """Whether no product, record or temporary file of the name is left."""
    hidden = target.parent / ".hydro-fetch" / target.name
    return not (
        os.path.lexists(target)
        or os.path.lexists(f"{target}{SIDECAR_SUFFIX}")
        or (hidden / "new").exists()
        or (hidden / "replacing").exists()
    )


@pytest.mark.parametrize("format", ["zarr", "netcdf"])
@pytest.mark.parametrize("bad", HOURS, ids=["first-block", "last-block"])
def test_a_refused_day_leaves_nothing_and_the_others_are_made(tmp_path, monkeypatch, capsys, format, bad):
    world = World(tmp_path, monkeypatch)
    wrong = field("mrms_v12", datetime(2024, 1, 2, *bad))
    wrong[3, 4] = -2
    for day in DAYS:
        world.grib("mrms_v12", day, HOURS, changed={bad: wrong} if day == DAYS[1] else None)
    args = arguments(world, tmp_path, format)
    suffix = "nc" if format == "netcdf" else "zarr"

    status = command.main(args)

    assert status == 3
    printed = capsys.readouterr().out
    assert f"2024-01-02T{bad[0]:02d}:{bad[1]:02d}:00" in printed
    assert f"20240102-{bad[0]:02d}{bad[1]:02d}00.grib2.gz: at" in printed
    assert "the value -2.0 " in printed and "in 1 cell(s)" in printed
    out = tmp_path / "out" / "rain"
    assert nothing_stands(out / f"20240102.{suffix}")
    for day in ("20240101", "20240103"):
        assert np.isfinite(read(out / f"{day}.{suffix}").rainfall_rate.values).any()

    assert command.main([*args, "--days", "3"]) == 3
    assert nothing_stands(out / f"20240101-20240103.{suffix}")


def test_the_status_is_that_of_the_first_class_and_refused_products_are_listed_again(tmp_path, monkeypatch, capsys):
    world = World(tmp_path, monkeypatch)
    for day in DAYS:
        world.grib("mrms_v12", day, HOURS)
    args = arguments(world, tmp_path)
    assert command.main(args) == 0
    assert capsys.readouterr().out.count(": made\n") == 3
    assert command.main(args) == 0
    assert capsys.readouterr().out.count(": already made\n") == 3

    # Another product under one name (1) beside a raw file that is gone (2).
    world.grib("mrms_v12", DAYS[0], HOURS, shift=1.0)
    (tmp_path / "out" / "rain" / "20240103.zarr").rename(tmp_path / "moved.zarr")
    Path(tmp_path / "out" / "rain" / f"20240103.zarr{SIDECAR_SUFFIX}").unlink()
    (world.root / world.units["mrms_v12-20240103"][0].path).unlink()

    assert command.main(args) == 1

    captured = capsys.readouterr()
    assert "20240102.zarr: already made" in captured.out
    assert "2 refused:" in captured.err
    assert "20240101.zarr: refused:" in captured.err and "20240103.zarr: refused:" in captured.err
    assert command.main([*args, "--first", "2024-01-03"]) == 2
    assert command.main([*args[:3], "nothing", *args[4:]]) == 1


def test_a_name_that_cannot_be_given_is_a_failure_to_write_and_the_next_run_makes_it(tmp_path, monkeypatch, capsys):
    world = World(tmp_path, monkeypatch)
    for day in DAYS:
        world.grib("mrms_v12", day, HOURS)
    args = [*arguments(world, tmp_path), "--last", "2024-01-01"]
    target = tmp_path / "out" / "rain" / "20240101.zarr"
    replace = os.replace

    def failing(source, destination):
        if Path(destination) == target:
            raise OSError("no room for the name")
        replace(source, destination)

    with monkeypatch.context() as patched:
        patched.setattr(names.os, "replace", failing)
        assert command.main(args) == 3
    printed = capsys.readouterr().out
    assert "cannot be written" in printed and "no room for the name" in printed
    assert not target.exists()

    assert command.main(args) == 0
    assert target.is_dir()


@pytest.mark.parametrize("same", [True, False], ids=["same-bytes", "other-bytes"])
def test_of_two_runs_on_one_product_one_writes_and_the_other_compares(tmp_path, monkeypatch, same):
    world = World(tmp_path / "first", monkeypatch)
    world.grib("mrms_v12", DAYS[0], HOURS)
    request = world.request("mrms_v12", DAYS[0], DAYS[0], world.listing("mrms_v12", DAYS[0], DAYS[0]))
    other = world
    if not same:
        other = World(tmp_path / "second", monkeypatch)
        other.grib("mrms_v12", DAYS[0], HOURS, shift=1.0)
    target = tmp_path / "p.zarr"
    writing, waiting = threading.Event(), threading.Event()
    clean = values._clean
    holder = names._read_holder

    def held_back(*args, **kwargs):
        writing.set()
        assert waiting.wait(30)
        return clean(*args, **kwargs)

    def noticed(path):
        waiting.set()
        return holder(path)

    monkeypatch.setattr(values, "_clean", held_back)
    monkeypatch.setattr(names, "_read_holder", noticed)
    results: dict[str, object] = {}

    def run(key: str, source: World) -> None:
        try:
            results[key] = source.make(request, [DAYS[0]], target).state
        except ConfigurationError as error:
            results[key] = error

    first = threading.Thread(target=run, args=("first", world))
    first.start()
    assert writing.wait(30)
    second = threading.Thread(target=run, args=("second", other))
    with pytest.warns(RuntimeWarning, match="waiting for the name"):
        second.start()
        second.join(30)
    first.join(30)

    assert results["first"] == "made"
    if same:
        assert results["second"] == "kept"
    else:
        assert isinstance(results["second"], ConfigurationError)
        assert results["second"].exit_status == 1 and "source file" in str(results["second"])
