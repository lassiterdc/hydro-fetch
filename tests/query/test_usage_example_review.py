"""The dataset entry of the page on extending, which no step runs, is accepted as written."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from hydro_fetch.product.options import REGISTRY_PATH, load_registry

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")

PAGE = Path(__file__).resolve().parents[2] / "docs" / "extending.md"


def test_the_dataset_entry_of_the_page_is_accepted_by_the_registry(tmp_path: Path):
    section = PAGE.read_text(encoding="utf-8").split("## Add a dataset", 1)[1]
    shown = yaml.safe_load(section.split("```yaml\n", 1)[1].split("```", 1)[0])
    raw = yaml.safe_load(REGISTRY_PATH.read_text(encoding="utf-8"))
    raw["datasets"] = shown["datasets"]
    registry_file = tmp_path / "options.yaml"
    registry_file.write_text(yaml.safe_dump(raw), encoding="utf-8")

    assert set(load_registry(registry_file).datasets) == set(shown["datasets"])
