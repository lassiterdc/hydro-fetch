"""Tests of the versioned product profile loader and its validation."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from hydro_fetch.product.profile import (
    EXTENT_KINDS,
    ProfileError,
    extent_contains,
    load_profile,
)

PROFILE_PATH = Path(__file__).resolve().parents[2] / "src" / "hydro_fetch" / "product" / "profile.yaml"


def _raw_profile() -> dict:
    return yaml.safe_load(PROFILE_PATH.read_text(encoding="utf-8"))


def _write(tmp_path: Path, name: str, document: dict) -> Path:
    path = tmp_path / name
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return path


def _raised_text(tmp_path: Path, name: str, mutate) -> str:
    document = copy.deepcopy(_raw_profile())
    mutate(document)
    path = _write(tmp_path, name, document)
    with pytest.raises(ProfileError) as caught:
        load_profile(path)
    return str(caught.value)


def test_shipped_profile_loads_and_is_cached():
    profile = load_profile()
    assert profile.version == "3.2"
    assert set(profile.classes) == {"grid", "time_series", "area_series"}
    assert profile.formats["swmm_time_series"].channel_class == "comment"
    assert profile.formats["swmm_time_series"].writer == "hydro_fetch.delivery.swmm_series:write"
    assert profile.formats["swmm_time_series"].reader == "hydro_fetch.delivery.swmm_series:read"
    assert set(profile.classes["time_series"].extension_fields) == {"feature_id", "feature_authority"}
    areas, points = profile.classes["area_series"], profile.classes["time_series"]
    assert (areas.geometry, areas.axes) == ("areas", points.axes)
    assert (areas.extension_fields, areas.physical) == (points.extension_fields, points.physical)
    assert profile.fields["units"].group == "physical"
    assert set(profile.fields_in("volatile")) == {
        "run_id",
        "run_start",
        "run_end",
        "run_duration",
        "host",
        "scheduler_job_id",
        "published",
        "modified",
        "acting_agent",
    }
    assert {role.extent_kind for role in profile.axis_roles.values()} == set(EXTENT_KINDS)
    assert load_profile() is profile


def test_unclassified_field_names_the_entry(tmp_path):
    def drop_determinism(document):
        del document["fields"]["units"]["determinism"]

    message = _raised_text(tmp_path, "no-determinism.yaml", drop_determinism)
    assert "fields.units" in message

    def drop_subsumption(document):
        del document["fields"]["conforms_to"]["subsumption"]

    message = _raised_text(tmp_path, "no-subsumption.yaml", drop_subsumption)
    assert "fields.conforms_to" in message

    def bad_determinism(document):
        document["fields"]["host"]["determinism"] = "maybe"

    message = _raised_text(tmp_path, "bad-determinism.yaml", bad_determinism)
    assert "fields.host" in message


def test_unknown_extent_kind_names_the_entry(tmp_path):
    def mutate(document):
        document["axis_roles"]["horizontal"]["extent_kind"] = "circle"

    message = _raised_text(tmp_path, "bad-extent.yaml", mutate)
    assert "axis_roles.horizontal" in message
    assert "circle" in message


def test_class_naming_an_undeclared_axis_names_the_entry(tmp_path):
    def mutate(document):
        document["classes"]["grid"]["axes"].append("depth")

    message = _raised_text(tmp_path, "bad-axis.yaml", mutate)
    assert "classes.grid" in message
    assert "depth" in message


def test_class_missing_a_physical_status_names_the_entry(tmp_path):
    def mutate(document):
        del document["classes"]["grid"]["physical"]["datum"]

    message = _raised_text(tmp_path, "missing-status.yaml", mutate)
    assert "classes.grid.physical" in message
    assert "datum" in message


def test_extent_contains_interval_labels_and_area():
    assert extent_contains("interval", (0, 10), (2, 8))
    assert not extent_contains("interval", (0, 10), (-1, 8))
    assert extent_contains("labels", ["a", "b", "c"], ["b"])
    assert not extent_contains("labels", ["a"], ["b"])
    square = {"type": "Polygon", "coordinates": [[[0, 0], [4, 0], [4, 4], [0, 4], [0, 0]]]}
    inner = {"type": "Polygon", "coordinates": [[[1, 1], [2, 1], [2, 2], [1, 2], [1, 1]]]}
    assert extent_contains(
        "area",
        {"crs": "EPSG:4326", "geometry": square},
        {"crs": "EPSG:4326", "geometry": inner},
    )
    assert not extent_contains(
        "area",
        {"crs": "EPSG:4326", "geometry": square},
        {"crs": "EPSG:3857", "geometry": inner},
    )
    assert not extent_contains(
        "area",
        {"crs": "EPSG:4326", "geometry": inner},
        {"crs": "EPSG:4326", "geometry": square},
    )
    with pytest.raises(ProfileError):
        extent_contains("circle", (0, 1), (0, 1))
