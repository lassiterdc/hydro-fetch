"""Review checks of the texts: entries and values the builder's tests do not reach."""

from __future__ import annotations

import pytest

from hydro_fetch.product.options import RegistryError, load_registry
from hydro_fetch.product.profile import ProfileError, load_profile

from .test_texts import (
    OPTIONS,
    PROFILE,
    ROOT,
    _form_check,
    _read,
    _repository,
    _retext,
    _write,
    values,
)


def _gauges() -> dict:
    return {
        "text": "Gauges.",
        "state": "supported",
        "quantities": {"rain": {"kind": "amount", "time": "period", "closing_file": "same_day"}},
        "classes": ["grid"],
        "axes": ["valid_time"],
        "arose": "observed",
        "version": "1",
        "first_day": "2024-01-01",
        "grid": {"crs": "EPSG:4326", "x": [0, 1], "y": [0, 1], "nx": 1, "ny": 1},
    }


@pytest.mark.parametrize("text", ["", None, 3, ["a"]], ids=["empty", "null", "number", "list"])
def test_a_text_that_is_no_text_is_refused(tmp_path, text):
    registry = _read(ROOT / OPTIONS)
    registry["decisions"]["delivery_units"]["text"] = text
    with pytest.raises(RegistryError, match="delivery_units"):
        load_registry(_write(tmp_path / "options.yaml", registry))
    profile = _read(ROOT / PROFILE)
    profile["classes"]["grid"]["text"] = text
    with pytest.raises(ProfileError, match=r"classes\.grid"):
        load_profile(_write(tmp_path / "profile.yaml", profile))


def test_a_supported_dataset_without_a_text_is_refused(tmp_path):
    registry = _read(ROOT / OPTIONS)
    registry["datasets"]["gauges"] = _gauges()
    load_registry(_write(tmp_path / "whole.yaml", registry))
    del registry["datasets"]["gauges"]["text"]
    with pytest.raises(RegistryError, match="gauges: missing text"):
        load_registry(_write(tmp_path / "options.yaml", registry))


def test_the_text_of_a_dataset_is_no_value_and_its_facts_still_are(tmp_path, capsys):
    repo, _ = _repository(tmp_path)
    registry = _read(repo / OPTIONS)
    registry["datasets"]["gauges"] = _gauges()
    _write(repo / OPTIONS, registry)
    restate = ["--root", str(repo), "--restate", "shared", "--change", "same", "--reason", "a dataset"]
    assert values.main(restate) == 0, capsys.readouterr().err

    registry["datasets"]["gauges"]["text"] = "Changed."
    _write(repo / OPTIONS, registry)
    assert values.main(["--root", str(repo)]) == 0, capsys.readouterr().err

    registry["datasets"]["gauges"]["version"] = "2"
    _write(repo / OPTIONS, registry)
    assert values.main(["--root", str(repo)]) == 1
    assert "shared: the digest of the owner is not that of its last entry" in capsys.readouterr().err


def test_a_changed_class_beside_changed_texts_needs_a_version(tmp_path, capsys):
    repo, base = _repository(tmp_path)
    _retext(repo)
    profile = _read(repo / PROFILE)
    profile["classes"]["grid"]["physical"]["datum"] = "required"
    _write(repo / PROFILE, profile)
    assert _form_check(repo, base) == 1
    assert "classes.grid: changed" in capsys.readouterr().err
