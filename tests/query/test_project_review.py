"""Review checks of loading a project: the default registry, file faults and station look-ups."""

from __future__ import annotations

from pathlib import Path

import pytest

from hydro_fetch.failures import ConfigurationError
from hydro_fetch.query.project import Lookup, load_project, lookups
from tests.query.test_project import _DEFAULT_FETCH, _DEFAULT_MACHINE, _DEFAULT_STORES, REGISTRY, _write_estate

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")


def _refusal(estate: Path) -> ConfigurationError:
    with pytest.raises(ConfigurationError) as caught:
        load_project("norfolk", "norfolk", estate=estate, machine="desktop", registry=REGISTRY)
    return caught.value


def test_without_a_registry_argument_the_choices_are_still_checked(tmp_path: Path):
    estate = _write_estate(tmp_path, fetch=_DEFAULT_FETCH.replace("[radar]", "[no_such_dataset]"))

    with pytest.raises(ConfigurationError) as caught:
        load_project("norfolk", "norfolk", estate=estate, machine="desktop")

    assert "no_such_dataset" in str(caught.value)


@pytest.mark.parametrize(
    ("changed", "needles"),
    [
        ({"machine": _DEFAULT_MACHINE + "  mrms_raw: /other\n"}, ("machine", "desktop")),
        ({"stores": _DEFAULT_STORES + "  mrms_daily: derived\n"}, ("stores_file", "stores.yaml")),
    ],
    ids=["machine-file", "store-list"],
)
def test_a_repeated_key_outside_fetch_yaml_names_its_file(tmp_path: Path, changed: dict, needles: tuple):
    error = _refusal(_write_estate(tmp_path, **changed))

    [duplicate] = [problem for problem in error.problems if "stands twice" in problem.message]
    assert any(needle in f"{duplicate.where} {duplicate.message}" for needle in needles)


@pytest.mark.parametrize(
    "stores",
    [
        "stores:\n  mrms_raw: raw-retrieval\n  mrms_daily:\n",
        _DEFAULT_STORES + "  7: derived\n",
    ],
    ids=["no-class", "name-not-a-word"],
)
def test_a_faulty_store_list_entry_is_refused_rather_than_loaded_or_dropped(tmp_path: Path, stores: str):
    _refusal(_write_estate(tmp_path, stores=stores))


@pytest.mark.parametrize("root", ["''", "relative/place"], ids=["blank", "relative"])
def test_a_store_root_that_is_not_an_absolute_path_is_refused(tmp_path: Path, root: str):
    machine = _DEFAULT_MACHINE.replace("/data/mrms_daily", root)

    error = _refusal(_write_estate(tmp_path, machine=machine))

    assert any(problem.where == "stores.mrms_daily" for problem in error.problems)


def test_a_directory_is_not_a_location_file(tmp_path: Path):
    estate = _write_estate(tmp_path, fetch=_DEFAULT_FETCH.replace("gages.geojson", "."))

    error = _refusal(estate)

    assert any(problem.where == "location.points" for problem in error.problems)


def test_a_station_dataset_reached_as_an_input_gets_no_row_without_a_station(tmp_path: Path):
    fetch = """\
extent: full_domain
products:
  gauge_rain:
    quantity: rain
    datasets: [gauges]
    class: rainfall
    timestep: PT1H
    steps: []
    stations:
      - {agency: noaa_coops, id: "1"}
  from_gauges:
    input: gauge_rain
    quantity: rain
    class: rainfall
    timestep: PT1H
    steps: []
raw_store: null
retain_raw: false
"""
    estate = _write_estate(tmp_path, fetch=fetch, stores=None, make_files=())
    project = load_project("norfolk", "norfolk", estate=estate, machine="desktop", registry=REGISTRY)

    assert lookups(project) == (Lookup("gauges", "1", None, None),)


def test_a_listed_store_with_a_wrong_class_is_not_reported_as_unlisted(tmp_path: Path):
    stores = _DEFAULT_STORES.replace("raw-retrieval", "raw_retrieval")

    error = _refusal(_write_estate(tmp_path, stores=stores))

    assert any(problem.where == "stores_file.stores.mrms_raw" for problem in error.problems)
    assert not [problem for problem in error.problems if "not in the store list" in problem.message]
