"""Reading a project's files: dates as text, repeated keys, joined problems, stores and look-ups."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from hydro_fetch.failures import ConfigurationError
from hydro_fetch.product.options import load_registry
from hydro_fetch.query.project import Lookup, Store, load_project, lookups

HERE = Path(__file__).parent
REGISTRY = load_registry(HERE / "registry.yaml")

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")

_DEFAULT_FETCH = """\
location:
  points: gages.geojson
  buffer: {distance: 5, unit: km}
time: {first: 2024-06-01, last: 2024-06-30}
products:
  rain:
    quantity: rain
    datasets: [radar]
    class: rainfall
    timestep: PT2M
    steps: []
raw_store: mrms_raw
retain_raw: false
stores_file: stores.yaml
"""

_DEFAULT_STORES = """\
stores:
  mrms_raw: raw-retrieval
  mrms_daily: derived
"""

_DEFAULT_MACHINE = """\
description: test machine
outputs_root: /tmp/out
stores:
  mrms_raw: /data/mrms_raw
  mrms_daily: /data/mrms_daily
"""


def _write_estate(
    tmp_path: Path,
    *,
    fetch: str = _DEFAULT_FETCH,
    stores: str | None = _DEFAULT_STORES,
    machine: str = _DEFAULT_MACHINE,
    machine_name: str = "desktop",
    make_files: tuple[str, ...] = ("gages.geojson",),
) -> Path:
    estate = tmp_path / "estate"
    folder = estate / "norfolk" / "norfolk"
    folder.mkdir(parents=True)
    (folder / "fetch.yaml").write_text(fetch, encoding="utf-8")
    if stores is not None:
        (folder / "stores.yaml").write_text(stores, encoding="utf-8")
    for name in make_files:
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("{}\n", encoding="utf-8")
    machines = estate / "machines"
    machines.mkdir(parents=True, exist_ok=True)
    (machines / f"{machine_name}.yaml").write_text(machine, encoding="utf-8")
    return estate


def _refused(call) -> ConfigurationError:
    with pytest.raises(ConfigurationError) as caught:
        call()
    return caught.value


def _text(error: ConfigurationError) -> str:
    return str(error)


# ---------------------------------------------------------------- loading and stores


def test_a_project_loads_with_the_root_of_each_store_and_its_paths(tmp_path: Path):
    estate = _write_estate(tmp_path)
    folder = estate / "norfolk" / "norfolk"

    project = load_project("norfolk", "norfolk", estate=estate, machine="desktop", registry=REGISTRY)

    assert project.config.raw_store == "mrms_raw"
    assert project.config.retain_raw is False
    assert project.config.time is not None
    assert project.config.time.first == date(2024, 6, 1)
    assert project.stores == (
        Store("mrms_raw", "raw-retrieval", Path("/data/mrms_raw")),
        Store("mrms_daily", "derived", Path("/data/mrms_daily")),
    )
    assert project.paths.folder == folder
    assert project.paths.location == folder / "gages.geojson"
    assert project.paths.stores_file == folder / "stores.yaml"
    assert project.location == folder / "gages.geojson"
    assert project.features == {}


def test_a_root_that_does_not_exist_is_accepted(tmp_path: Path):
    estate = _write_estate(tmp_path)
    project = load_project("norfolk", "norfolk", estate=estate, machine="desktop", registry=REGISTRY)
    assert all(not store.root.exists() for store in project.stores)


def test_the_env_variables_choose_the_estate_and_the_machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    estate = _write_estate(tmp_path)
    monkeypatch.setenv("HYDRO_FETCH_PROJECTS", str(estate))
    monkeypatch.setenv("HYDRO_FETCH_MACHINE", "desktop")

    project = load_project("norfolk", "norfolk", registry=REGISTRY)

    assert project.paths.folder == estate / "norfolk" / "norfolk"
    assert [store.name for store in project.stores] == ["mrms_raw", "mrms_daily"]


def test_a_machine_file_without_description_or_outputs_root_is_refused(tmp_path: Path):
    estate = _write_estate(tmp_path, machine="stores:\n  mrms_raw: /data/mrms_raw\n  mrms_daily: /data/mrms_daily\n")

    error = _refused(lambda: load_project("norfolk", "norfolk", estate=estate, machine="desktop", registry=REGISTRY))

    assert {problem.where for problem in error.problems} == {"description", "outputs_root"}


def test_a_project_without_a_store_list_loads_with_no_stores(tmp_path: Path):
    fetch = _DEFAULT_FETCH.replace("raw_store: mrms_raw", "raw_store: null").replace("stores_file: stores.yaml", "")
    estate = _write_estate(tmp_path, fetch=fetch, stores=None)

    project = load_project("norfolk", "norfolk", estate=estate, machine="desktop", registry=REGISTRY)

    assert project.config.raw_store is None
    assert project.stores == ()
    assert project.paths.stores_file is None


def test_a_full_domain_project_needs_no_location_file(tmp_path: Path):
    fetch = """\
extent: full_domain
products:
  rain:
    quantity: rain
    datasets: [radar]
    class: rainfall
    timestep: PT2M
    steps: []
raw_store: null
retain_raw: false
"""
    estate = _write_estate(tmp_path, fetch=fetch, stores=None, make_files=())

    project = load_project("norfolk", "norfolk", estate=estate, machine="desktop", registry=REGISTRY)

    assert project.paths.location is None
    assert lookups(project) == (Lookup("radar", None, None, None),)


# ---------------------------------------------------------------- Dates and repeated keys


def test_quoted_and_unquoted_dates_give_the_same_day(tmp_path: Path):
    unquoted = _write_estate(
        tmp_path / "unquoted",
        fetch=_DEFAULT_FETCH.replace(
            "raw_store: mrms_raw",
            "lost_days:\n  - {dataset: radar, day: 2024-06-02}\nraw_store: mrms_raw",
        ),
    )
    quoted = _write_estate(
        tmp_path / "quoted",
        fetch=_DEFAULT_FETCH.replace(
            "raw_store: mrms_raw",
            'lost_days:\n  - {dataset: radar, day: "2024-06-02"}\nraw_store: mrms_raw',
        ),
    )

    one = load_project("norfolk", "norfolk", estate=unquoted, machine="desktop", registry=REGISTRY)
    two = load_project("norfolk", "norfolk", estate=quoted, machine="desktop", registry=REGISTRY)

    assert one.config.time == two.config.time
    assert one.config.lost_days == two.config.lost_days
    assert one.config.lost_days[0].day == date(2024, 6, 2)
    assert one.config.time is not None and one.config.time.first == date(2024, 6, 1)


def test_an_impossible_date_is_named_rather_than_stopping_the_file(tmp_path: Path):
    fetch = _DEFAULT_FETCH.replace(
        "raw_store: mrms_raw",
        "lost_days:\n  - {dataset: radar, day: 2024-13-40}\nraw_store: mrms_raw",
    )
    estate = _write_estate(tmp_path, fetch=fetch)

    error = _refused(lambda: load_project("norfolk", "norfolk", estate=estate, machine="desktop", registry=REGISTRY))

    places = {problem.where for problem in error.problems}
    assert "lost_days.0.day" in places
    assert "2024-13-40" in _text(error)


def test_a_repeated_key_in_one_mapping_is_refused(tmp_path: Path):
    fetch = _DEFAULT_FETCH.replace("retain_raw: false", "retain_raw: false\nretain_raw: true")
    estate = _write_estate(tmp_path, fetch=fetch)

    error = _refused(lambda: load_project("norfolk", "norfolk", estate=estate, machine="desktop", registry=REGISTRY))

    duplicates = [problem for problem in error.problems if "stands twice" in problem.message]
    assert len(duplicates) == 1
    assert duplicates[0].where == "retain_raw"
    assert duplicates[0].value == "retain_raw"


def test_a_repeated_product_label_is_refused_with_the_other_faults(tmp_path: Path):
    fetch = """\
location:
  points: missing.geojson
  buffer: {distance: 5, unit: km}
time: {first: 2024-06-01, last: 2024-06-30}
products:
  rain:
    quantity: rain
    datasets: [radar]
    class: rainfall
    timestep: PT2M
    steps: []
  rain:
    quantity: rain
    datasets: [radar]
    class: rainfall
    timestep: PT2M
    steps: []
lost_days:
  - {dataset: radar, day: 2024-13-40}
raw_store: mrms_raw
retain_raw: false
stores_file: stores.yaml
"""
    stores = "stores:\n  mrms_raw: raw-retrieval\n  missing_store: derived\n"
    machine = "description: m\noutputs_root: /out\nstores:\n  mrms_raw: /data/mrms_raw\n"
    estate = _write_estate(tmp_path, fetch=fetch, stores=stores, machine=machine, make_files=())

    error = _refused(lambda: load_project("norfolk", "norfolk", estate=estate, machine="desktop", registry=REGISTRY))
    text = _text(error)
    places = {problem.where for problem in error.problems}

    duplicates = [problem for problem in error.problems if "stands twice" in problem.message]
    assert len(duplicates) == 1
    assert duplicates[0].where == "products.rain"
    assert duplicates[0].value == "rain"
    assert "lost_days.0.day" in places
    assert "location.points" in places
    assert "stores.missing_store" in places
    assert "2024-13-40" in text
    assert "missing.geojson" in text
    assert "missing_store" in text and "desktop" in text


# ---------------------------------------------------------------- Names, machine, stores


def test_an_unset_estate_or_machine_is_refused(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("HYDRO_FETCH_PROJECTS", raising=False)
    monkeypatch.delenv("HYDRO_FETCH_MACHINE", raising=False)

    error = _refused(lambda: load_project("norfolk", "norfolk"))

    places = {problem.where for problem in error.problems}
    assert {"estate", "machine"} <= places


def test_an_unknown_estate_or_machine_is_refused(tmp_path: Path):
    estate = _write_estate(tmp_path)

    bad_machine = _refused(
        lambda: load_project("norfolk", "norfolk", estate=estate, machine="ghost", registry=REGISTRY)
    )
    assert "ghost" in _text(bad_machine)
    assert any(problem.where == "machine" for problem in bad_machine.problems)

    bad_estate = _refused(
        lambda: load_project("norfolk", "norfolk", estate=tmp_path / "nowhere", machine="desktop", registry=REGISTRY)
    )
    assert any(problem.where == "estate" for problem in bad_estate.problems)


def test_names_that_are_not_plain_lower_case_words_are_refused(tmp_path: Path):
    estate = _write_estate(tmp_path)

    error = _refused(
        lambda: load_project("../escape", "Not_A_WORD", estate=estate, machine="BadMachine", registry=REGISTRY)
    )

    places = {problem.where for problem in error.problems}
    assert {"domain", "project", "machine"} <= places


def test_a_store_the_machine_file_does_not_name_names_both_store_and_machine(tmp_path: Path):
    machine = "description: m\noutputs_root: /out\nstores:\n  mrms_raw: /data/mrms_raw\n"
    estate = _write_estate(tmp_path, machine=machine)

    error = _refused(lambda: load_project("norfolk", "norfolk", estate=estate, machine="desktop", registry=REGISTRY))
    text = _text(error)

    assert any(problem.where == "stores.mrms_daily" for problem in error.problems)
    assert "mrms_daily" in text and "desktop" in text


@pytest.mark.parametrize(
    ("raw_store", "needle"),
    [
        ("ghost", "not in the store list"),
        ("mrms_daily", "raw-retrieval"),
    ],
    ids=["not-in-list", "another-class"],
)
def test_a_raw_store_is_in_the_list_and_of_class_raw_retrieval(tmp_path: Path, raw_store: str, needle: str):
    fetch = _DEFAULT_FETCH.replace("raw_store: mrms_raw", f"raw_store: {raw_store}")
    estate = _write_estate(tmp_path, fetch=fetch)

    error = _refused(lambda: load_project("norfolk", "norfolk", estate=estate, machine="desktop", registry=REGISTRY))

    assert any(problem.where == "raw_store" and needle in problem.message for problem in error.problems)


def test_a_store_named_by_a_comparison_set_is_in_the_store_list(tmp_path: Path):
    comparison = """\
comparisons:
  - name: study
    baseline: {store: ghost, product: radar_rain}
    variants: ["rain"]
    periods: [{first: "2024-06-01", last: "2024-06-30"}]
    measures: [{measure: bias, settings: {}}]
    matching: {method: nearest, reducer: mean, smallest_share: 0.5}
"""
    fetch = _DEFAULT_FETCH.replace("raw_store: mrms_raw", comparison + "raw_store: mrms_raw")
    estate = _write_estate(tmp_path, fetch=fetch)

    error = _refused(lambda: load_project("norfolk", "norfolk", estate=estate, machine="desktop", registry=REGISTRY))

    assert any(problem.where == "comparisons.0.baseline" and "ghost" in problem.message for problem in error.problems)


def test_a_missing_location_or_feature_file_is_named(tmp_path: Path):
    fetch = """\
location:
  points: missing.geojson
  buffer: {distance: 5, unit: km}
products:
  rain:
    quantity: rain
    datasets: [radar]
    class: rainfall
    timestep: PT2M
    steps: []
    features: {file: missing_features.geojson, name_column: name, named_by: USGS}
  rain2:
    quantity: rain
    datasets: [radar]
    class: rainfall
    timestep: PT2M
    steps: []
    features: {file: features.geojson, name_column: name, named_by: USGS}
raw_store: null
retain_raw: false
"""
    estate = _write_estate(tmp_path, fetch=fetch, stores=None, make_files=("features.geojson",))

    error = _refused(lambda: load_project("norfolk", "norfolk", estate=estate, machine="desktop", registry=REGISTRY))
    places = {problem.where for problem in error.problems}
    text = _text(error)

    assert "location.points" in places
    assert "products.rain.features.file" in places
    assert "products.rain2.features.file" not in places
    assert "missing.geojson" in text and "missing_features.geojson" in text


def test_a_feature_file_is_resolved_against_the_project_folder(tmp_path: Path):
    fetch = """\
extent: full_domain
products:
  rain:
    quantity: rain
    datasets: [radar]
    class: rainfall
    timestep: PT2M
    steps: [{decision: feature_value, option: point}]
    features: {file: features.geojson, name_column: name, named_by: USGS}
raw_store: null
retain_raw: false
"""
    estate = _write_estate(tmp_path, fetch=fetch, stores=None, make_files=("features.geojson",))
    folder = estate / "norfolk" / "norfolk"

    project = load_project("norfolk", "norfolk", estate=estate, machine="desktop", registry=REGISTRY)

    assert project.features == {"rain": folder / "features.geojson"}


# ---------------------------------------------------------------- look-ups


_LOOKUP_FETCH = """\
extent: full_domain
time: {first: 2024-06-01, last: 2024-06-30}
products:
  radar_rain:
    quantity: rain
    datasets: [radar]
    class: rainfall
    timestep: PT2M
    steps: []
  gauge_rain:
    quantity: rain
    datasets: [gauges]
    class: rainfall
    timestep: PT1H
    steps: []
    stations:
      - {agency: noaa_coops, id: "1"}
      - {agency: noaa_coops, id: "2"}
  corrected:
    quantity: rain
    input: radar_rain
    class: rainfall
    timestep: PT2M
    steps: []
    stations:
      - {agency: noaa_coops, id: "3"}
raw_store: null
retain_raw: false
"""


def test_lookups_give_a_row_for_each_dataset_and_station_with_the_days(tmp_path: Path):
    estate = _write_estate(tmp_path, fetch=_LOOKUP_FETCH, stores=None, make_files=())
    project = load_project("norfolk", "norfolk", estate=estate, machine="desktop", registry=REGISTRY)

    assert lookups(project) == (
        Lookup("radar", None, date(2024, 6, 1), date(2024, 6, 30)),
        Lookup("gauges", "1", date(2024, 6, 1), date(2024, 6, 30)),
        Lookup("gauges", "2", date(2024, 6, 1), date(2024, 6, 30)),
        Lookup("radar", "3", date(2024, 6, 1), date(2024, 6, 30)),
    )


def test_lookups_leave_an_absent_day_open(tmp_path: Path):
    fetch = _LOOKUP_FETCH.replace("time: {first: 2024-06-01, last: 2024-06-30}", "time: {first: 2024-06-01}")
    estate = _write_estate(tmp_path, fetch=fetch, stores=None, make_files=())
    project = load_project("norfolk", "norfolk", estate=estate, machine="desktop", registry=REGISTRY)

    rows = lookups(project)

    assert rows[0] == Lookup("radar", None, date(2024, 6, 1), None)


def test_lookups_without_a_time_range_are_open_on_both_days(tmp_path: Path):
    fetch = _LOOKUP_FETCH.replace("time: {first: 2024-06-01, last: 2024-06-30}\n", "")
    estate = _write_estate(tmp_path, fetch=fetch, stores=None, make_files=())
    project = load_project("norfolk", "norfolk", estate=estate, machine="desktop", registry=REGISTRY)

    rows = lookups(project)

    assert rows == tuple(Lookup(row.dataset, row.station, None, None) for row in rows)


_WANTED = (
    _DEFAULT_FETCH
    + """\
wanted_results:
  - products: {of: rain}
    periods: [each_year, {table: storms.yaml}]
    smallest_share: 0.9
    options:
      - option: sum
"""
)


def test_a_table_of_named_periods_is_read_and_its_faults_join_the_message(tmp_path: Path):
    estate = _write_estate(tmp_path, fetch=_WANTED)
    table = estate / "norfolk" / "norfolk" / "storms.yaml"
    table.write_text("periods:\n  - {name: a, start: 2024-06-01, end: 2024-06-02}\n", encoding="utf-8")

    project = load_project("norfolk", "norfolk", estate=estate, machine="desktop", registry=REGISTRY)

    assert [item.name for item in project.period_tables["storms.yaml"].periods] == ["a"]

    table.write_text("periods:\n  - {name: a, start: 2024-06-02, end: 2024-06-01}\n", encoding="utf-8")
    error = _refused(lambda: load_project("norfolk", "norfolk", estate=estate, machine="nowhere", registry=REGISTRY))

    assert "ends before it starts" in _text(error) and "nowhere" in _text(error)
