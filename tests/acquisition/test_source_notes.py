"""Each supported dataset has exactly one of a description and a note, and no other dataset has a note."""

from __future__ import annotations

from pathlib import Path

import yaml

from hydro_fetch.normalization.sources import check_folder
from hydro_fetch.product.options import load_registry

FOLDER = Path(__file__).parents[2] / "src" / "hydro_fetch" / "normalization" / "sources"


def test_each_supported_dataset_has_one_description_or_one_note():
    registry = load_registry()
    assert check_folder(registry, FOLDER) == []
    for path in FOLDER.glob("*.note.yaml"):
        note = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert set(note) == {"dataset", "description_from"}
        assert note["dataset"] == path.name.removesuffix(".note.yaml")
        assert note["description_from"]
