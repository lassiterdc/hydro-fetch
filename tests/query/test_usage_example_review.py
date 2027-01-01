"""The command and the registry entries of the pages on projects and extending work as written."""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest
import yaml

from hydro_fetch.product.options import REGISTRY_PATH, load_registry
from hydro_fetch.query import command
from tests.query.test_usage_example import PAGE, blocks, printed, run

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")

MODULE = "python -m hydro_fetch.query.command"


def test_the_command_of_the_page_runs_as_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    page = blocks()
    text = PAGE.read_text(encoding="utf-8")
    [shown] = [block for block in re.findall(r"```bash\n(.*?)```", text, re.DOTALL) if block.startswith(MODULE)]
    assert run(tmp_path, page["fetch.yaml"], monkeypatch) == 0
    capsys.readouterr()

    monkeypatch.chdir(tmp_path)
    assert command.main(shlex.split(shown.replace("\\\n", " ").removeprefix(MODULE))) == 0

    assert printed(capsys.readouterr().out) == page["output"].splitlines()


def test_the_dataset_entry_of_the_page_is_accepted_by_the_registry(tmp_path: Path):
    page = PAGE.with_name("extending.md").read_text(encoding="utf-8")
    section = page.split("## Add a dataset", 1)[1]
    shown = yaml.safe_load(section.split("```yaml\n", 1)[1].split("```", 1)[0])
    raw = yaml.safe_load(REGISTRY_PATH.read_text(encoding="utf-8"))
    raw["datasets"] = shown["datasets"]
    registry_file = tmp_path / "options.yaml"
    registry_file.write_text(yaml.safe_dump(raw), encoding="utf-8")

    assert set(load_registry(registry_file).datasets) == set(shown["datasets"])
