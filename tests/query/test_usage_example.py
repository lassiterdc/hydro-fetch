"""What the run of the page on the project folder does not show: its lines for wanted results.

The run of the pages runs the command of the page with the files of `docs/examples/`. The page also
shows how to write `wanted_results` with an option that the package does not have, so no step of the
page can state it.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest
import yaml

from hydro_fetch.product.options import REGISTRY_PATH, load_registry
from hydro_fetch.query import command, request

pytestmark = pytest.mark.filterwarnings("ignore::hydro_fetch.product.options.KnownIssueWarning")

DOCS = Path(__file__).resolve().parents[2] / "docs"
PAGE = DOCS / "projects.md"
_WANTED = re.compile(r"<!-- example: wanted_results -->\n```yaml\n(.*?)\n```", re.DOTALL)
# An option as the page describes it: one role, `of`, and one setting, `threshold`.
_WET_DAYS = {
    "text": "How a product is described.",
    "owner": "product",
    "policy": "selection_required",
    "options": {
        "wet_days": {
            "text": "Count the wet days of a product.",
            "state": "supported",
            "gives": "result",
            "value_version": "1",
            "implementation": "my_package.results:wet_days",
            "roles": {"of": "one"},
            "kinds": [{"accepts": {"of": "any"}}],
            "settings": {
                "threshold": {
                    "text": "Depth that makes a day wet.",
                    "type": "float",
                    "default": 1.0,
                    "ground": "one millimetre is a wet day",
                }
            },
        }
    },
}


def test_the_wanted_results_of_the_page_are_accepted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    raw = yaml.safe_load(REGISTRY_PATH.read_text(encoding="utf-8"))
    raw["decisions"]["description"] = _WET_DAYS
    registry_file = tmp_path / "options.yaml"
    registry_file.write_text(yaml.safe_dump(raw), encoding="utf-8")
    registry = load_registry(registry_file)
    monkeypatch.setattr(command, "load_registry", lambda: registry)
    monkeypatch.setattr(request, "load_registry", lambda: registry)

    estate = tmp_path / "estate"
    shutil.copytree(DOCS / "examples" / "estate", estate)
    project = estate / "norfolk" / "storms" / "fetch.yaml"
    [wanted] = _WANTED.findall(PAGE.read_text(encoding="utf-8"))
    project.write_text(f"{project.read_text(encoding='utf-8')}\n{wanted}\n", encoding="utf-8")
    (estate / "machines").mkdir()
    stores = {name: str(tmp_path / name) for name in ("mrms_raw", "mrms_products")}
    machine = {"description": "made up", "outputs_root": str(tmp_path), "stores": stores}
    (estate / "machines" / "desk.yaml").write_text(yaml.safe_dump(machine), encoding="utf-8")
    where = ["--estate", str(estate), "--machine", "desk", "--coverage", str(DOCS / "examples" / "listing.json")]

    assert command.main(["norfolk", "storms", *where, "--output", str(tmp_path / "request.json")]) == 0

    lines = capsys.readouterr().out.splitlines()
    described = lines[lines.index("wanted results:") + 1]
    assert '"option": "wet_days"' in described
    assert '"settings": {"threshold": 2.5}' in described
    assert '"limits": {"lower": null, "upper": 2.0}' in described
