"""A small package, registry and ledger for the divergence-ledger tests.

The tree is a git repository: it holds a copy of ``ledger_check.py`` beside the generated list of
pairs and the ledger, a small package with two pairs that have a preserved method and one pair
whose legacy side is a stored extraction, a complete activation of the resting job and hook, and
the extraction and legacy snapshot that the check reads.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from hydro_fetch.equivalence import divergence_ledger, ledger_check, method_pairs
from hydro_fetch.product.options import Registry, load_registry

SOURCE = Path(__file__).resolve().parents[2] / "src" / "hydro_fetch" / "equivalence"
LEDGER_RELATIVE = Path("src/hydro_fetch/equivalence/divergence_ledger.toml")
PAIRS_RELATIVE = Path("src/hydro_fetch/equivalence/method_pairs.json")
CHECK_RELATIVE = Path("src/hydro_fetch/equivalence/ledger_check.py")
LEGACY_FILE = "_old_code_to_refactor/small.py"
EXTRACTION_KEY = f"{LEGACY_FILE}:1-3"
EXTRACTION_TEXT = "def legacy_c(text):\n    return text.strip()\n"

METHODS = """from hydro_fetch.markers import replaces


@replaces("smallpkg.methods:legacy_a", pair_id="pair-a")
def current_a(value):
    return value * 2


def legacy_a(value):
    return value + 1


@replaces("smallpkg.methods:legacy_b", pair_id="pair-b")
def current_b(items):
    return sorted(items)


def legacy_b(items):
    return list(items)


@replaces("_old_code_to_refactor/small.py:1-3", pair_id="pair-c")
def current_c(text):
    return text.strip()


def plain_step(value):
    return value
"""

REGISTRY = """decisions:
  choose_a:
    text: an entry of a test
    owner: small
    policy: selection_required
    options:
      current:
        text: an entry of a test
        state: supported
        gives: product
        value_version: "1"
        implementation: smallpkg.methods:current_a
        window_dependence: {{temporal: independent, spatial: independent}}
        margins:
          input: {{cells: 0, days_before: 0, days_after: 0}}
        result_grid: {{input: input}}
        kinds:
          - accepts: {{input: {{kind: amount, time: period}}}}
            gives: {{kind: amount, time: period}}
        settings:
          scale:
            text: an entry of a test
            type: float
            default: 1.0
            ground: the default scale
          flavour:
            text: an entry of a test
            type: str
            default: plain
            ground: the current side only
      legacy_a:
        text: an entry of a test
        state: supported
        gives: product
        value_version: "1"
        implementation: smallpkg.methods:legacy_a
        window_dependence: {{temporal: independent, spatial: independent}}
        margins:
          input: {{cells: 0, days_before: 0, days_after: 0}}
        result_grid: {{input: input}}
        kinds:
          - accepts: {{input: {{kind: amount, time: period}}}}
            gives: {{kind: amount, time: period}}
        known_issues: [differs from the old code]
        settings:
          scale:
            text: an entry of a test
            type: float
            default: 1.0
            ground: the default scale
          extra:
            text: an entry of a test
            type: str
            contested: {{values: [one, two]}}
          pair_id:
            text: an entry of a test
            type: str
            default: pair-a
            ground: names the pair
            relation: not_compared
          ledger_version:
            text: an entry of a test
            type: str
            default: "{version}"
            ground: the version of the ledger
            relation: not_compared
  choose_b:
    text: an entry of a test
    owner: small
    policy: selection_required
    options:
      current:
        text: an entry of a test
        state: supported
        gives: product
        value_version: "1"
        implementation: smallpkg.methods:current_b
        window_dependence: {{temporal: independent, spatial: independent}}
        margins:
          input: {{cells: 0, days_before: 0, days_after: 0}}
        result_grid: {{input: input}}
        kinds:
          - accepts: {{input: {{kind: amount, time: period}}}}
            gives: {{kind: amount, time: period}}
        settings:
          span:
            text: an entry of a test
            type: int
            default: 1
            ground: one step
      legacy_b:
        text: an entry of a test
        state: supported
        gives: product
        value_version: "1"
        implementation: smallpkg.methods:legacy_b
        window_dependence: {{temporal: independent, spatial: independent}}
        margins:
          input: {{cells: 0, days_before: 0, days_after: 0}}
        result_grid: {{input: input}}
        kinds:
          - accepts: {{input: {{kind: amount, time: period}}}}
            gives: {{kind: amount, time: period}}
        known_issues: [sorts differently with a tie]
        settings:
          span:
            text: an entry of a test
            type: int
            default: 1
            ground: one step
          pair_id:
            text: an entry of a test
            type: str
            default: pair-b
            ground: names the pair
            relation: not_compared
          ledger_version:
            text: an entry of a test
            type: str
            default: "{version}"
            ground: the version of the ledger
            relation: not_compared
  choose_c:
    text: an entry of a test
    owner: small
    policy: selection_required
    options:
      current:
        text: an entry of a test
        state: supported
        gives: product
        value_version: "1"
        implementation: smallpkg.methods:current_c
        window_dependence: {{temporal: independent, spatial: independent}}
        margins:
          input: {{cells: 0, days_before: 0, days_after: 0}}
        result_grid: {{input: input}}
        kinds:
          - accepts: {{input: {{kind: amount, time: period}}}}
            gives: {{kind: amount, time: period}}
  choose_plain:
    text: an entry of a test
    owner: small
    policy: selection_required
    options:
      fixed:
        text: an entry of a test
        state: supported
        gives: product
        value_version: "1"
        implementation: smallpkg.methods:plain_step
        window_dependence: {{temporal: independent, spatial: independent}}
        margins:
          input: {{cells: 0, days_before: 0, days_after: 0}}
        result_grid: {{input: input}}
        kinds:
          - accepts: {{input: {{kind: amount, time: period}}}}
            gives: {{kind: amount, time: period}}
datasets:
  gauges:
    text: an entry of a test
    state: supported
    quantities:
      rain: {{kind: amount, time: period, closing_file: next_day}}
    classes: [grid]
    axes: [valid_time]
    arose: observed
    version: "1"
    first_day: 2020-01-01
    grid: {{crs: "EPSG:4326", x: [0, 1], y: [0, 1], nx: 1, ny: 1}}
shared: {shared}
units: {{rate: mm/h, amount: mm, level: m}}
"""

WORKFLOW = """name: checks

on:
  pull_request:
  push:
    branches: [develop, main]
    tags-ignore: ["v*"]
  workflow_call:

jobs:
  divergence-ledger:
    name: divergence-ledger
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
      - uses: actions/setup-python@v5
        with:
          python-version: "3.13"
      - name: Check the divergence ledger
        run: python3 src/hydro_fetch/equivalence/ledger_check.py

  checks-passed:
    name: checks-passed
    needs: [divergence-ledger]
    if: always()
    runs-on: ubuntu-latest
    steps:
      - run: test "${{ contains(needs.*.result, 'failure') }}" = false
"""


def _branch_rule(branch: str) -> dict[str, object]:
    return {
        "target": "branch",
        "enforcement": "active",
        "conditions": {"ref_name": {"include": [f"refs/heads/{branch}"], "exclude": []}},
        "rules": [
            {
                "type": "required_status_checks",
                "parameters": {
                    "strict_required_status_checks_policy": True,
                    "required_status_checks": [{"context": "checks-passed"}],
                },
            }
        ],
    }


SETTINGS = {"public_repository": {"rules": {name: _branch_rule(name) for name in ("main", "develop")}}}

PRE_COMMIT = """repos:
  - repo: local
    hooks:
      - id: divergence-ledger
        name: divergence ledger
        entry: python3 src/hydro_fetch/equivalence/ledger_check.py
        language: system
        pass_filenames: false
        always_run: true
"""


@dataclass(frozen=True)
class Package:
    """A built small package with its registry, pairs and ledger."""

    root: Path
    registry: Registry
    pairs: tuple[method_pairs.Pair, ...]
    ledger: divergence_ledger.Ledger

    @property
    def registry_path(self) -> Path:
        return self.root / "options.yaml"

    @property
    def ledger_path(self) -> Path:
        return self.root / LEDGER_RELATIVE

    @property
    def pairs_path(self) -> Path:
        return self.root / PAIRS_RELATIVE

    @property
    def script(self) -> Path:
        return self.root / CHECK_RELATIVE

    def copy(self, target: Path) -> Package:
        shutil.copytree(self.root, target)
        return load(target)


def load(root: Path) -> Package:
    """Load the registry, pairs and ledger of an existing small package."""
    root = Path(root)
    return Package(
        root=root,
        registry=load_registry(root / "options.yaml"),
        pairs=method_pairs.load_pairs(root / PAIRS_RELATIVE),
        ledger=divergence_ledger.load(root / LEDGER_RELATIVE, root=root),
    )


def git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.com",
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
    )


def _toml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _shared_block() -> str:
    """Return the shared value version of the real registry, so the running libraries are held."""
    shared = load_registry().shared
    libraries = {name: list(versions) for name, versions in shared.libraries.items()}
    return json.dumps({"value_version": shared.value_version, "libraries": libraries})


def _ledger_text(root: Path) -> str:
    digests = {}
    for location in (
        "smallpkg.methods:current_a",
        "smallpkg.methods:legacy_a",
        "smallpkg.methods:current_b",
        "smallpkg.methods:legacy_b",
        "smallpkg.methods:current_c",
        EXTRACTION_KEY,
    ):
        digests[location] = ledger_check.location_digest(root, location)[0]
    lines = ["# Divergence ledger for the small package.", ""]
    rows = [
        {
            "pair_id": "pair-a",
            "pre_refactor_location": "smallpkg.methods:legacy_a",
            "current_side_location": "smallpkg.methods:current_a",
            "current_side_ast_digest": digests["smallpkg.methods:current_a"],
            "pre_refactor_ast_digest": digests["smallpkg.methods:legacy_a"],
            "departure": "the current method multiplies by two where the legacy added one",
            "reason": "the product wanted a scale, not an offset",
            "assumption_set": "values are finite floats",
            "measured_consequence": "unmeasured",
            "date": "2026-12-29",
        },
        {
            "pair_id": "pair-b",
            "pre_refactor_location": "smallpkg.methods:legacy_b",
            "current_side_location": "smallpkg.methods:current_b",
            "current_side_ast_digest": digests["smallpkg.methods:current_b"],
            "pre_refactor_ast_digest": digests["smallpkg.methods:legacy_b"],
            "departure": "the current method sorts the items",
            "reason": "the output order is part of the product",
            "assumption_set": "items compare among themselves",
            "measured_consequence": "the outputs agree on every stored case",
            "date": "2026-12-29",
            "licence": "Tolerance",
        },
        {
            "pair_id": "pair-c",
            "pre_refactor_location": EXTRACTION_KEY,
            "current_side_location": "smallpkg.methods:current_c",
            "current_side_ast_digest": digests["smallpkg.methods:current_c"],
            "pre_refactor_ast_digest": digests[EXTRACTION_KEY],
            "departure": "the current method keeps its own copy of the old range",
            "reason": "the old range is kept only as a stored extraction",
            "assumption_set": "the text has no trailing whitespace",
            "measured_consequence": "unmeasured",
            "date": "2026-12-29",
            "snapshot_path": LEGACY_FILE,
        },
    ]
    for row in rows:
        lines.append("[[row]]")
        for name, value in row.items():
            lines.append(f"{name} = {_toml_string(value)}")
        lines.append("")
    return "\n".join(lines)


def build(root: Path, *, pairs: bool = True, rows: bool = True) -> Package:
    """Build the small package under `root`, commit it, and return it."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    (root / CHECK_RELATIVE).parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(SOURCE / "ledger_check.py", root / CHECK_RELATIVE)
    (root / "src/smallpkg").mkdir(parents=True, exist_ok=True)
    (root / "src/smallpkg/__init__.py").write_text("", encoding="utf-8")
    (root / "src/smallpkg/methods.py").write_text(METHODS, encoding="utf-8")
    legacy_source = root / LEGACY_FILE
    legacy_source.parent.mkdir(parents=True, exist_ok=True)
    legacy_source.write_text(EXTRACTION_TEXT, encoding="utf-8")
    extraction = root / "tests/equivalence/extractions" / LEGACY_FILE / f"{EXTRACTION_KEY.rsplit(':', 1)[1]}.txt"
    extraction.parent.mkdir(parents=True, exist_ok=True)
    extraction.write_text(EXTRACTION_TEXT, encoding="utf-8")
    ledger_text = _ledger_text(root)
    if not rows:
        ledger_text = "# Divergence ledger for the small package.\n"
    ledger_path = root / LEDGER_RELATIVE
    ledger_path.write_text(ledger_text, encoding="utf-8")
    version = divergence_ledger.version_of(ledger_text.encode("utf-8"))
    (root / "options.yaml").write_text(REGISTRY.format(version=version, shared=_shared_block()), encoding="utf-8")
    generated = method_pairs.pairs_text(method_pairs.scan_pairs(root)) if pairs else "[]\n"
    (root / PAIRS_RELATIVE).write_text(generated, encoding="utf-8")
    (root / ".github/workflows").mkdir(parents=True, exist_ok=True)
    (root / ".github/workflows/checks.yml").write_text(WORKFLOW, encoding="utf-8")
    (root / ".github/settings.yaml").write_text(json.dumps(SETTINGS, indent=2) + "\n", encoding="utf-8")
    (root / ".pre-commit-config.yaml").write_text(PRE_COMMIT, encoding="utf-8")
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")
    return load(root)


def append_restamp(text: str, pair_id: str, digest: str, reason: str) -> str:
    """Append a restamp entry to the row of `pair_id` in the ledger text."""
    lines = text.splitlines()
    blocks = []
    index = 0
    while index < len(lines):
        if lines[index].strip() == "[[row]]":
            end_index = next(
                (later for later in range(index + 1, len(lines)) if lines[later].strip() == "[[row]]"),
                len(lines),
            )
            blocks.append((index, end_index))
            index = end_index
        else:
            index += 1
    for first, last in blocks:
        block = lines[first:last]
        if f'pair_id = "{pair_id}"' in block:
            trailing = 0
            while trailing < len(block) and not block[len(block) - 1 - trailing].strip():
                trailing += 1
            insert_at = last - trailing
            added = [
                "",
                "[[row.restamps]]",
                f"digest = {_toml_string(digest)}",
                f"reason = {_toml_string(reason)}",
            ]
            lines[insert_at:insert_at] = added
            break
    return "\n".join(lines) + "\n"
