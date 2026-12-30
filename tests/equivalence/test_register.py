from __future__ import annotations

from pathlib import Path

import pytest

from hydro_fetch.equivalence import register
from hydro_fetch.equivalence.range_cutter import CorpusError

ROOT = Path(__file__).resolve().parents[2]


def test_refuses_bad_files(tmp_path):
    for content in ("[", 'legacy_file = "a"\nextra = 1\n', 'legacy_file = "other"\n'):
        path = tmp_path / "a.toml"
        path.write_text(content)
        with pytest.raises(CorpusError):
            register.read_file(path, "a")


def test_committed_lists_load():
    assert len(register.systems(ROOT)) == 16
    assert register.absorbed(ROOT)


def _write(tmp_path, row):
    path = tmp_path / "a.toml"
    path.write_text('legacy_file = "a"\n[[item]]\n' + row, encoding="utf-8")
    return register.read_file(path, "a")[0]


def test_a_row_reads_parts(tmp_path):
    row = _write(
        tmp_path,
        'lines = [207, 273]\nverdict = "scope-in"\nreason = "keeps"\n'
        'system = "normalization"\nobvious = "it is water level"\n'
        'parts = [{lines = [220, 223], system = "correction", holds = "surge from level and tide"}]\n',
    )
    assert row.values["parts"] == [{"lines": [220, 223], "system": "correction", "holds": "surge from level and tide"}]


def test_a_part_needs_lines_system_and_holds(tmp_path):
    for part in (
        '{system = "correction", holds = "why"}',
        '{lines = [2, 3], holds = "why"}',
        '{lines = [2, 3], system = "correction"}',
        '{lines = [2, 3], system = "correction", holds = "why", extra = 1}',
    ):
        with pytest.raises(CorpusError):
            _write(
                tmp_path,
                'lines = [1, 4]\nverdict = "scope-in"\nreason = "keeps"\n'
                f'system = "normalization"\nobvious = "it is a value"\nparts = [{part}]\n',
            )


def test_owners_names_each_part_and_the_lines_left_to_the_row(tmp_path):
    row = _write(
        tmp_path,
        'lines = [207, 273]\nverdict = "scope-in"\nreason = "keeps"\n'
        'system = "normalization"\nobvious = "it is water level"\n'
        "parts = [\n"
        '  {lines = [220, 223], system = "correction", holds = "surge"},\n'
        '  {lines = [231, 234], system = "correction", holds = "hourly surge"},\n'
        '  {lines = [246, 272], system = "delivery", holds = "export"},\n'
        "]\n",
    )
    assert register.owners(row) == [
        (((207, 219), (224, 230), (235, 245), (273, 273)), "normalization"),
        (((220, 223),), "correction"),
        (((231, 234),), "correction"),
        (((246, 272),), "delivery"),
    ]
    assert register.owner_of(row) == register.Owner(((207, 219), (224, 230), (235, 245), (273, 273)), "normalization")
    assert register.owner_of(row, ((220, 223),)) == register.Owner(((220, 223),), "correction")
    assert register.owner_of(row, ((210, 225),)) is None


def test_a_row_without_parts_has_one_owner(tmp_path):
    row = _write(
        tmp_path,
        'lines = [10, 20]\nverdict = "scope-in"\nreason = "keeps"\n'
        'system = "normalization"\nobvious = "it is a value"\n',
    )
    assert register.owners(row) == [(((10, 20),), "normalization")]
    assert register.owner_of(row) == register.Owner(((10, 20),), "normalization")
