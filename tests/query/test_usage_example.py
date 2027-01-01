"""The worked example of the page on the project folder resolves and prints what the page says."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from hydro_fetch.product.options import REGISTRY_PATH, load_registry
from hydro_fetch.query import command, request

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")

PAGE = Path(__file__).resolve().parents[2] / "docs" / "projects.md"
_BLOCK = re.compile(r"<!-- example: (.+?) -->\n```\w+\n(.*?)\n```", re.DOTALL)
_DIGEST = re.compile(r"[0-9a-f]{64}")


def blocks() -> dict[str, str]:
    return dict(_BLOCK.findall(PAGE.read_text(encoding="utf-8")))


def printed(text: str) -> list[str]:
    """The lines of a printed request, with each digest as the page writes it."""
    return _DIGEST.sub("<sha256>", text).strip().splitlines()


def run(folder: Path, fetch: str, monkeypatch: pytest.MonkeyPatch, *extra: str) -> int:
    """Write the files of the page below `folder` and run the command of the page."""
    page = blocks()
    added = yaml.safe_load(page["registry"])
    raw = yaml.safe_load(REGISTRY_PATH.read_text(encoding="utf-8"))
    raw["decisions"].update(added["decisions"])
    raw["datasets"] = added["datasets"]
    registry_file = folder / "options.yaml"
    registry_file.write_text(yaml.safe_dump(raw), encoding="utf-8")
    registry = load_registry(registry_file)
    monkeypatch.setattr(command, "load_registry", lambda: registry)
    monkeypatch.setattr(request, "load_registry", lambda: registry)

    project = folder / "estate" / "norfolk" / "storms"
    project.mkdir(parents=True)
    (project / "fetch.yaml").write_text(fetch, encoding="utf-8")
    for name in ("gages.geojson", "stores.yaml"):
        (project / name).write_text(page[name], encoding="utf-8")
    machines = folder / "estate" / "machines"
    machines.mkdir()
    # The stores of the page are folders of a machine; here they are empty folders below `folder`.
    (machines / "desk.yaml").write_text(page["desk.yaml"].replace("/data/", f"{folder}/data/"), encoding="utf-8")
    for name in yaml.safe_load(page["desk.yaml"])["stores"]:
        (folder / "data" / name).mkdir(parents=True)
    listing = folder / "listing.json"
    listing.write_text(page["listing.json"], encoding="utf-8")
    where = ["--estate", str(folder / "estate"), "--machine", "desk"]
    saved = folder / "request.json"
    return command.main(["norfolk", "storms", "--coverage", str(listing), "--output", str(saved), *where, *extra])


def test_the_example_resolves_as_the_page_says(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    page = blocks()

    assert run(tmp_path, page["fetch.yaml"], monkeypatch, "--check-stores") == 0

    assert printed(capsys.readouterr().out) == page["output"].splitlines()


def test_the_wanted_results_of_the_page_are_accepted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    page = blocks()

    assert run(tmp_path, f"{page['fetch.yaml']}\n{page['wanted_results']}\n", monkeypatch) == 0

    lines = printed(capsys.readouterr().out)
    start = lines.index("wanted results:")
    assert lines[start : lines.index("sets: none")] == page["wanted output"].splitlines()
