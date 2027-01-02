"""The list of the stored files, and the start-up file that sets the switch in every process."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "docs" / "stored.py"
STORED = ROOT / "scripts" / "docs" / "stored"


def check(folder: Path) -> subprocess.CompletedProcess[str]:
    command = [sys.executable, str(SCRIPT), "check", "--folder", str(folder)]
    return subprocess.run(command, capture_output=True, text=True)


def copy(tmp_path: Path) -> tuple[Path, list[dict]]:
    folder = tmp_path / "stored"
    shutil.copytree(STORED, folder)
    return folder, yaml.safe_load((folder / "files.yaml").read_text(encoding="utf-8"))["files"]


def write(folder: Path, rows: list[dict]) -> None:
    (folder / "files.yaml").write_text(yaml.safe_dump({"files": rows}), encoding="utf-8")


def test_the_stored_files_and_their_list_agree():
    done = check(STORED)
    assert (done.returncode, done.stderr) == (0, "")


@pytest.mark.parametrize("fact", ["dataset", "address", "version", "terms", "size", "sha256"])
def test_a_file_without_a_full_row_fails(tmp_path: Path, fact: str):
    folder, rows = copy(tmp_path)
    del rows[1][fact]
    write(folder, rows)
    done = check(folder)
    assert done.returncode == 1
    assert done.stderr == f"{rows[1]['file']}: the row lacks {fact}\n"


def test_a_row_without_a_file_and_a_file_without_a_row_fail(tmp_path: Path):
    folder, rows = copy(tmp_path)
    (folder / rows[0]["file"]).rename(folder / "unlisted.gz")
    done = check(folder)
    assert done.returncode == 1
    assert f"{rows[0]['file']}: the row has no file" in done.stderr
    assert "unlisted.gz: the file has no row" in done.stderr


@pytest.mark.parametrize("change", [lambda data: data + b"x", lambda data: data[:-1] + bytes([data[-1] ^ 1])])
def test_a_changed_file_fails(tmp_path: Path, change):
    folder, rows = copy(tmp_path)
    path = folder / rows[2]["file"]
    path.write_bytes(change(path.read_bytes()))
    done = check(folder)
    assert done.returncode == 1
    assert f"{rows[2]['file']}: the file is changed" in done.stderr


# The first process starts a second one, which says what the switch is and which source an adapter gets.
SECOND = """
import subprocess, sys
code = '''
from hydro_fetch.acquisition import source
print(source.stored_files)
print(type(source.adapter_for("mrms_v12").source()).__name__)
'''
sys.exit(subprocess.run([sys.executable, "-c", code]).returncode)
"""


@pytest.mark.parametrize(
    ("value", "expected"), [(str(STORED), [str(STORED), "StoredSource"]), (None, ["None", "S3Source"])]
)
def test_the_start_up_file_sets_the_switch_in_a_second_process(value: str | None, expected: list[str]):
    path = os.pathsep.join([str(ROOT / "scripts" / "docs" / "check_env"), str(ROOT / "src")])
    env = {key: item for key, item in os.environ.items() if key != "HYDRO_FETCH_CHECK_STORED"}
    env["PYTHONPATH"] = path
    if value is not None:
        env["HYDRO_FETCH_CHECK_STORED"] = value
    done = subprocess.run([sys.executable, "-c", SECOND], env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines() == expected
