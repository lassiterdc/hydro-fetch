"""Review checks of the second form in ``option_paths.py``, for a decision whose options give a result."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
DECISION = "made_up_compare"

# Appended to the copied ``option_paths.py``: register the public path of the made-up result decision.
PATH_ENTRY = f'''

def _run_made_up_compare(selection: str) -> tuple[bool, MethodStep]:
    from hydro_fetch.product.options import check_products, implementation, resolve

    step = resolve("{DECISION}", selection)
    assert callable(implementation(step))
    fact = {{"kind": "amount", "time": "period"}}
    return check_products("{DECISION}", selection, {{"left": [fact]}}), step


PATHS = MappingProxyType(
    {{**PATHS, "{DECISION}": ResultPath("def option(products):\\n    return True\\n", _run_made_up_compare)}}
)
'''


def test_a_registered_result_decision_with_a_result_path_takes_a_new_option(tmp_path):
    """The first owner of a result option adds its decision and its ``ResultPath``, and no test driver changes."""
    root = tmp_path / "repo"
    ignore = shutil.ignore_patterns("__pycache__")
    for part in ("src", "tests"):
        shutil.copytree(REPO / part, root / part, ignore=ignore)
    shutil.copy(REPO / "pyproject.toml", root / "pyproject.toml")

    registry = root / "src" / "hydro_fetch" / "product" / "options.yaml"
    document = yaml.safe_load(registry.read_text(encoding="utf-8"))
    document["decisions"][DECISION] = {
        "text": "an entry of a test",
        "owner": "test",
        "policy": "selection_required",
        "options": {
            "first": {
                "text": "an entry of a test",
                "state": "supported",
                "gives": "result",
                "value_version": "1",
                "implementation": "json:dumps",
                "roles": {"left": "one"},
                "kinds": [{"accepts": {"left": {"kind": "amount", "time": "period"}}}],
                "vertical_datum": "accepted",
            }
        },
    }
    registry.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    with (root / "tests" / "product" / "option_paths.py").open("a", encoding="utf-8") as stream:
        stream.write(PATH_ENTRY)

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "tests/product/test_add_without_edit.py::test_every_registered_decision_takes_a_new_option",
        ],
        cwd=root,
        env={**os.environ, "PYTHONPATH": str(root / "src"), "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    assert result.returncode == 0, result.stdout[-4000:]
