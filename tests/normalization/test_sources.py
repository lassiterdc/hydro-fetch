"""What `describe` and `check_folder` accept and refuse."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from hydro_fetch.failures import ConfigurationError
from hydro_fetch.normalization.sources import check_folder, describe
from hydro_fetch.product.options import load_registry
from tests.normalization import made_up


@pytest.mark.parametrize("dataset", ["mrms_v12", "mrms_pass2_1hr", "aorc"])
def test_each_shipped_description_of_rainfall_agrees_with_the_registry(dataset):
    description = describe(dataset)
    assert description.dataset == dataset
    assert [description.quantity] == list(load_registry().datasets[dataset].quantities)


@pytest.mark.parametrize(
    ("dataset", "change", "entry"),
    [
        ("mrms_v12", {"codes": None}, "codes"),
        ("mrms_v12", {"unit": ...}, "unit"),
        ("mrms_v12", {"colour": "red"}, "colour"),
        ("mrms_v12", {"format": "netcdf9"}, "format"),
        ("mrms_v12", {"field": {"discipline": 209, "category": 6}}, "field"),
        ("mrms_v12", {"name_time": None}, "name_time"),
        ("mrms_v12", {"quantity": "rainfall"}, "quantity"),
        ("mrms_v12", {"time_stamp_position": "interval_end"}, "time_stamp_position"),
        ("mrms_v12", {"time_stamp_position": "interval_middle"}, "time_stamp_position"),
        ("aorc", {"time_stamp_position": "instantaneous"}, "time_stamp_position"),
        ("aorc", {"time_stamp_position": "interval_start"}, "time_stamp_position"),
        ("aorc", {"grid": None}, "grid"),
        # Half a cell of the registered grid from its place.
        ("mrms_v12", {"grid": {"x": {"first": 230.011, "step": 0.01}, "y": {"first": 54.995, "step": -0.01},
                               "difference": "d"}}, "grid"),
        ("aorc", {"grid": {"x": {"first": -130, "step": 0.008333}, "y": {"first": 20, "step": 0.0084},
                           "difference": "d"}}, "grid"),
    ],
)  # fmt: skip
def test_a_description_that_lacks_an_entry_or_contradicts_the_registry_is_refused(tmp_path, dataset, change, entry):
    entries = yaml.safe_load((Path(made_up.sources.__file__).parent / f"{dataset}.yaml").read_text(encoding="utf-8"))
    entries.update(change)
    entries = {key: value for key, value in entries.items() if value is not ...}
    (tmp_path / f"{dataset}.yaml").write_text(yaml.safe_dump(entries), encoding="utf-8")
    with pytest.raises(ConfigurationError) as refused:
        describe(dataset, folder=tmp_path)
    assert [problem.where for problem in refused.value.problems] == [f"{dataset}: {entry}"]


def test_a_dataset_without_a_description_is_refused_with_the_plan_of_its_note():
    with pytest.raises(ConfigurationError, match="normalization:normalization-older-mrms"):
        describe("mrms_reanalysis")


@pytest.mark.parametrize("dataset", ["mrms_v11", "no_such_dataset"])
def test_a_dataset_that_is_not_supported_is_refused(dataset):
    with pytest.raises(ConfigurationError, match=f"{dataset}: dataset: is not a supported dataset"):
        describe(dataset)


def test_a_made_up_source_in_a_known_format_needs_one_description_and_one_registry_entry(tmp_path):
    entry = {
        "text": "A made-up radar.",
        "state": "supported",
        "quantities": {"rainfall_rate": {"kind": "rate", "time": "instant"}},
        "classes": ["grid"],
        "axes": ["valid_time", "horizontal"],
        "arose": "observed",
        "version": "1",
        "first_day": "2024-01-01",
        "grid": made_up.small_grid("mrms_v12"),
    }
    setup = made_up.small(tmp_path, made_up_radar=entry)
    (setup.folder / "made_up_radar.yaml").write_bytes((setup.folder / "mrms_v12.yaml").read_bytes())
    assert setup.description("made_up_radar").format == "grib2"


def test_the_folder_check_names_each_dataset_that_is_not_as_it_has_to_be(tmp_path):
    registry = load_registry()
    supported = sorted(name for name, item in registry.datasets.items() if item.state == "supported")
    described, noted, both, neither = supported[:4]
    for name in supported[4:] + [noted, both, "mrms_v11"]:
        (tmp_path / f"{name}.note.yaml").touch()
    for name in (described, both):
        (tmp_path / f"{name}.yaml").touch()
    found = check_folder(registry, tmp_path)
    assert sorted(line.partition(":")[0] for line in found) == sorted([both, neither, "mrms_v11"])
