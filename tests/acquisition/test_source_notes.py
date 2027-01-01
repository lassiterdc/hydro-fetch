"""Each supported dataset has exactly one of a description and a note, and no other dataset has a note."""

from __future__ import annotations

from pathlib import Path

import yaml

from hydro_fetch.product.options import load_registry

FOLDER = Path(__file__).parents[2] / "src" / "hydro_fetch" / "normalization" / "sources"


def test_each_supported_dataset_has_one_description_or_one_note():
    supported = {name for name, item in load_registry().datasets.items() if item.state == "supported"}
    notes = {path.name.removesuffix(".note.yaml"): path for path in FOLDER.glob("*.note.yaml")}
    descriptions = {path.stem for path in FOLDER.glob("*.yaml") if not path.name.endswith(".note.yaml")}

    assert set(notes) <= supported
    assert {name for name in supported if (name in notes) != (name in descriptions)} == supported
    for name, path in notes.items():
        note = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert set(note) == {"dataset", "description_from"}
        assert note["dataset"] == name
        assert note["description_from"]
