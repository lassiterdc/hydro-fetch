"""The folder of all versions, put together from made-up folders of one version each."""

from __future__ import annotations

import json
import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "docs"))

import compare_served  # noqa: E402
import versions  # noqa: E402

PAGES = {
    "index.html": "<h1>Start</h1><a href='guide/'>Guide</a>",
    "guide/index.html": "<h1>Guide</h1><img src='../_images/map.png'>",
    "_images/map.png": "a picture",
    "data/values.csv": "a,b\n1,2\n",
    "searchindex.js": "Search.setIndex({})",
}
MOVED = {"": "", "usage/": "guide/"}


def make_result(folder: Path, name: str, pages: dict[str, str] | None = None, moved: dict | None = None) -> Path:
    """A folder as `build.py` leaves it for the version `name`."""
    for page, text in (pages or PAGES).items():
        target = folder / "site" / page
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"{text}\n<!-- {name} -->\n", encoding="utf-8")
    record = {"version": name, "commit": f"commit-of-{name}", "python": "3.13.1", "lock_digest": "abc"}
    record["site_program"] = "sphinx 9"
    contents = {"pages": [], "moved": MOVED if moved is None else moved}
    for file, content in (
        ("files.json", compare_served.listing(folder / "site")),
        ("record.json", record),
        ("contents.json", contents),
    ):
        (folder / file).write_text(json.dumps(content), encoding="utf-8")
    return folder


def attach(folder: Path, result: Path, name: str) -> None:
    """Pack the folder of a release as it is attached on GitHub."""
    folder.mkdir(exist_ok=True)
    with tarfile.open(folder / f"documentation-{name}.tar.gz", "w:gz") as packed:
        for member in sorted(result.iterdir()):
            packed.add(member, member.name)


def publish(tmp_path: Path, releases: tuple[str, ...], output: str = "out") -> int:
    attached = tmp_path / f"attached-{output}"
    attached.mkdir()
    for name in releases:
        attach(attached, make_result(tmp_path / f"{output}-{name}", name), name)
    dev = make_result(tmp_path / f"{output}-dev", "dev")
    return versions.main(["--dev", str(dev), "--releases", str(attached), "--output", str(tmp_path / output)])


def menu(site: Path) -> list[dict]:
    return json.loads((site / "versions.json").read_text(encoding="utf-8"))


def test_a_further_release_joins_the_list_and_leaves_the_older_folder_as_it_was(tmp_path):
    assert publish(tmp_path, ("0.1.0",), "first") == 0
    first = tmp_path / "first" / "site"
    assert publish(tmp_path, ("0.1.0", "0.2.0"), "second") == 0
    second = tmp_path / "second" / "site"
    assert [entry["version"] for entry in menu(second)] == ["dev", "0.2.0", "0.1.0"]
    assert {entry["url"] for entry in menu(second)} == {"/dev/", "/0.2.0/", "/0.1.0/"}
    older = compare_served.listing(second / "0.1.0")
    assert older.keys() == compare_served.listing(first / "0.1.0").keys()
    for name in older:
        assert (second / "0.1.0" / name).read_bytes() == (tmp_path / "second-0.1.0" / "site" / name).read_bytes()
    assert "url=0.2.0/" in (second / "index.html").read_text(encoding="utf-8")
    assert "url=../../../0.2.0/guide/" in (second / "en/latest/usage/index.html").read_text(encoding="utf-8")
    table = (second / "versions" / "index.html").read_text(encoding="utf-8")
    assert "commit-of-0.1.0" in table and "sphinx 9" in table


@pytest.mark.parametrize(("releases", "lead"), [(("0.1.0", "0.2.0rc2"), "0.1.0/"), (("0.2.0rc2",), "dev/")])
def test_a_trial_is_listed_and_never_the_newest(tmp_path, releases, lead):
    assert publish(tmp_path, releases) == 0
    site = tmp_path / "out" / "site"
    assert "0.2.0rc2" in [entry["version"] for entry in menu(site)]
    assert [entry["version"] for entry in menu(site) if entry["preferred"]] == ([] if lead == "dev/" else ["0.1.0"])
    assert f"url={lead}" in (site / "index.html").read_text(encoding="utf-8")


def test_versions_are_ordered_by_number_and_a_trial_comes_before_its_release():
    found = ["0.10.0", "0.2.0", "0.2.0rc10", "0.2.0rc2"]
    assert sorted(found, key=versions.order) == ["0.2.0rc2", "0.2.0rc10", "0.2.0", "0.10.0"]
    assert versions.newest(["0.2.0", "0.10.0", "0.11.0rc1"]) == "0.10.0"


@pytest.mark.parametrize("damage", ["altered", "missing", "additional"])
def test_an_attached_folder_that_differs_from_its_list_is_refused(tmp_path, capsys, damage):
    release = make_result(tmp_path / "release", "0.1.0")
    if damage == "altered":
        (release / "site" / "guide/index.html").write_text("other", encoding="utf-8")
    elif damage == "missing":
        (release / "site" / "searchindex.js").unlink()
    else:
        (release / "site" / "extra.html").write_text("more", encoding="utf-8")
    attach(tmp_path / "attached", release, "0.1.0")
    dev = make_result(tmp_path / "dev", "dev")
    arguments = ["--dev", str(dev), "--releases", str(tmp_path / "attached"), "--output", str(tmp_path / "out")]
    assert versions.main(arguments) == 1
    assert "differs from its files.json" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    ("files", "file_bytes", "status", "said"),
    [
        (1000, 100_000, 0, "files, "),
        (36, 100_000, 0, "half or more of the limit of 36"),
        (20, 100_000, 1, "nine tenths or more of the limit of 20"),
        (1000, 300, 1, "size of the largest file"),
    ],
)
def test_the_number_of_files_is_reported_and_held_to_the_limits(tmp_path, capsys, files, file_bytes, status, said):
    host = tmp_path / "host.yaml"
    host.write_text(f"limits: {{files: {files}, file_bytes: {file_bytes}}}\n", encoding="utf-8")
    checked = make_result(tmp_path / "checked", "dev")
    output = tmp_path / "out"
    assert versions.main(["--trial", str(checked), "--output", str(output), "--host-file", str(host)]) == status
    printed = capsys.readouterr()
    assert said in printed.out + printed.err
    assert output.exists() == (status == 0)


def test_the_limits_are_met_at_exactly_half_and_nine_tenths():
    listed = {str(number): {"size": 1} for number in range(9)}
    assert versions.size_report(listed, {"files": 10, "file_bytes": 100})[1]
    notes, refused = versions.size_report(dict(list(listed.items())[:5]), {"files": 10, "file_bytes": 100})
    assert not refused and any("half or more" in note for note in notes)


def test_a_trial_has_two_releases_of_one_folder_and_a_picture(tmp_path):
    checked = make_result(tmp_path / "checked", "dev")
    assert versions.main(["--trial", str(checked), "--output", str(tmp_path / "out")]) == 0
    site = tmp_path / "out" / "site"
    assert [entry["version"] for entry in menu(site)] == ["dev", "0.0.2", "0.0.1"]
    assert (site / versions.TRIAL_PICTURE).read_bytes().startswith(b"\x89PNG")
