"""The machine file and the store list: their models, their schemas and one message for all faults."""

from __future__ import annotations

from pathlib import Path

import jsonschema
import pytest
import yaml

from hydro_fetch.failures import ConfigurationError
from hydro_fetch.query.config import main, schema_bytes
from hydro_fetch.query.machine_file import MachineFile
from hydro_fetch.query.project import load_project
from hydro_fetch.query.store_list import StoreList

from .test_project import _DEFAULT_FETCH, _DEFAULT_MACHINE, REGISTRY, _write_estate

HERE = Path(__file__).parent

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")

CLUSTER = """\
description: the shared cluster
outputs_root: /scratch/someone/hydro-fetch
stores: {}
slurm: {account: lab, partition: standard}
run:
  image: /scratch/someone/hydro-fetch/images/hydro-fetch.sif
  step: {time: P7D, memory: 768 GB}
  modes:
    batch_job:
      main_process: {time: P7D, memory: 4 GB}
    1_job_many_srun_tasks:
      cores: 96
      memory: 768 GB
      time: P7D
      main_process: {memory: 4 GB}
"""

DESKTOP = """\
description: the development machine
outputs_root: /home/someone/data/hydro-fetch
stores: {}
run:
  raw_limit: 10 GB
  requests_per_source: {default: 4}
  modes:
    local: {cores: 8, memory: 16 GB}
"""


def _schema(name: str) -> dict:
    return yaml.safe_load((HERE / f"{name}.schema.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", ["stores", "machine"])
def test_the_command_prints_the_schema_the_tests_hold(name: str, capsysbinary: pytest.CaptureFixture[bytes]):
    assert main([name]) == 0

    assert capsysbinary.readouterr().out == (HERE / f"{name}.schema.json").read_bytes() == schema_bytes(name)


def test_the_command_refuses_a_word_it_does_not_know():
    assert main(["other"]) == 2


@pytest.mark.parametrize("text", [CLUSTER, DESKTOP], ids=["cluster", "desktop"])
def test_both_forms_of_a_machine_file_are_read_by_the_model_and_the_schema(text: str):
    raw = yaml.safe_load(text)

    MachineFile.model_validate(raw)
    jsonschema.validate(raw, _schema("machine"))


@pytest.mark.parametrize(
    "change",
    [
        {"stores": {"Not A Name": "/x"}},
        {"stores": {"raw": "relative"}},
        {"outputs_root": "/out\n"},
        {"run": {"modes": {}}},
        {"run": {"modes": {"local": {"cores": 1, "memory": "1GB"}}}},
        {"run": {"modes": {"local": {"cores": 1, "memory": "1 GB"}}, "requests_per_source": {"mrms": 1}}},
        {"run": {"modes": {"local": {"cores": 1, "memory": "1 GB"}}, "requests_per_source": {"default": 1, "A": 1}}},
        {"run": {"modes": {"batch_job": {"main_process": {"time": "P1D", "memory": "1 GB"}}}}},
    ],
)
def test_the_model_and_the_schema_refuse_the_same_machine_file(change: dict):
    raw = {**yaml.safe_load(DESKTOP), **change}

    with pytest.raises(ValueError):
        MachineFile.model_validate(raw)
    # Python's `$` also matches before a last newline; the model is the stricter of the two there.
    if change.get("outputs_root") != "/out\n":
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(raw, _schema("machine"))


@pytest.mark.parametrize("stores", [{}, {"Raw": "derived"}, {"raw": "other"}], ids=["empty", "name", "class"])
def test_the_model_and_the_schema_refuse_the_same_store_list(stores: dict):
    with pytest.raises(ValueError):
        StoreList.model_validate({"stores": stores})
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"stores": stores}, _schema("stores"))


def test_faults_of_three_files_stand_in_one_message(tmp_path: Path):
    fetch = _DEFAULT_FETCH.replace("retain_raw: false", "retain_raw: maybe").replace(
        "timestep: PT2M", "timestep: often"
    )
    stores = "stores:\n  mrms_raw: raw-retrieval\n  Faulty: derived\n  mrms_daily: somewhere\n"
    machine = _DEFAULT_MACHINE.replace("description: test machine\n", "").replace("/tmp/out", "out")
    machine += "  Faulty: /data/faulty\n"
    estate = _write_estate(tmp_path, fetch=fetch, stores=stores, machine=machine)

    with pytest.raises(ConfigurationError) as caught:
        load_project("norfolk", "norfolk", estate=estate, machine="desktop", registry=REGISTRY)

    assert sorted(problem.where for problem in caught.value.problems) == sorted(
        [
            "products.rain.timestep",
            "retain_raw",
            "stores_file.stores",
            "stores_file.stores.mrms_daily",
            "description",
            "outputs_root",
            "stores",
        ]
    )
