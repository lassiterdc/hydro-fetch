"""Finding the adapters: refusals, one file for a new source, and what loading them imports."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from hydro_fetch.acquisition import source, sources
from hydro_fetch.failures import ConfigurationError

from . import made_up

HERE = Path(__file__).parent


@pytest.fixture
def folder(tmp_path: Path, monkeypatch):
    """A further folder of source modules, which the search scans beside the package's own."""
    added = tmp_path / "sources"
    added.mkdir()
    monkeypatch.setattr(sources, "__path__", [*sources.__path__, str(added)])
    loaded = set(sys.modules)
    yield added
    for name in set(sys.modules) - loaded:
        if name.startswith(f"{sources.__name__}."):
            del sys.modules[name]
            vars(sources).pop(name.rpartition(".")[2], None)


def test_a_new_source_needs_one_registry_entry_and_one_file(folder: Path, tmp_path: Path):
    shutil.copy(HERE / "made_up.py", folder / "made_up_source.py")

    adapter = source.adapter_for("made_up", registry=made_up.registry(tmp_path), source=object())

    assert type(adapter).__module__ == f"{sources.__name__}.made_up_source"


def test_a_second_adapter_is_refused_with_both_modules_before_a_source_is_made(folder: Path, tmp_path: Path):
    shutil.copy(HERE / "made_up.py", folder / "first_one.py")
    shutil.copy(HERE / "made_up.py", folder / "second_one.py")

    with pytest.raises(ConfigurationError, match=r"first_one and .*second_one"):
        source.adapter_for("made_up", registry=made_up.registry(tmp_path))


@pytest.mark.parametrize(
    ("dataset", "message"), [("made_up", "state enabled_future"), ("nobody", "not in the registry")]
)
def test_a_dataset_that_is_not_supported_is_refused_before_a_source_is_made(
    folder: Path, tmp_path: Path, dataset: str, message: str
):
    shutil.copy(HERE / "made_up.py", folder / "made_up_source.py")
    later = {key: made_up.ENTRY[key] for key in ("text", "classes", "axes", "arose")}
    later = {**later, "state": "enabled_future", "quantities": ["rain"]}
    registry = made_up.registry(tmp_path, made_up=later)

    with pytest.raises(ConfigurationError, match=message):
        source.adapter_for(dataset, registry=registry)
    assert f"{sources.__name__}.made_up_source" not in sys.modules


def test_the_interface_and_the_adapters_load_without_the_libraries_of_the_transfer():
    code = (
        "import sys\n"
        "for name in ('boto3', 'botocore', 'tenacity', 'pydantic'):\n"
        "    sys.modules[name] = None\n"
        "from hydro_fetch.acquisition import source\n"
        "source.adapters()\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)
