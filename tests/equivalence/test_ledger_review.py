"""Cases the divergence-ledger tests must also hold: the real tree with any pairs, and fail-closed edges."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hydro_fetch.equivalence import divergence_ledger, ledger_check, method_pairs
from hydro_fetch.product.options import load_registry

from . import ledger_package
from .ledger_package import git

ROOT = Path(__file__).resolve().parents[2]
METHODS = Path("src/smallpkg/methods.py")
RULESET = Path(".github/rulesets/divergence-ledger.json")


@pytest.fixture
def package(tmp_path):
    return ledger_package.build(tmp_path / "base")


def test_the_real_tree_is_consistent_whatever_it_holds():
    """Holds at rest and after pairs are added: no assertion here says that the tree is empty."""
    registry = load_registry()
    pairs = method_pairs.load_pairs()
    ledger = divergence_ledger.load()
    assert method_pairs.PAIRS_PATH.read_text(encoding="utf-8") == method_pairs.pairs_text(method_pairs.scan_pairs(ROOT))
    assert method_pairs.unpaired_methods(registry, pairs) == ()
    assert method_pairs.pairs_without_rows(pairs, ledger) == ()
    assert method_pairs.rows_without_pair(pairs, ledger) == ()
    assert divergence_ledger.lagging_options(registry, ledger) == ()
    assert method_pairs.activation_gaps(ROOT) == []


def test_a_ruleset_that_only_mentions_the_job_does_not_require_it(package):
    ruleset = json.loads((package.root / RULESET).read_text(encoding="utf-8"))
    ruleset["name"] = "divergence-ledger"
    ruleset["rules"][0]["parameters"]["required_status_checks"][0]["context"] = "other"
    (package.root / RULESET).write_text(json.dumps(ruleset), encoding="utf-8")
    assert any("ruleset" in gap for gap in method_pairs.activation_gaps(package.root))


def test_a_preserved_method_defined_again_stops(package):
    source = package.root / METHODS
    source.write_text(
        source.read_text(encoding="utf-8") + "\n\ndef legacy_a(value):\n    return value - 1\n",
        encoding="utf-8",
    )
    assert isinstance(ledger_check.check(package.root), ledger_check.Findings)


def test_a_misspelled_row_table_is_refused():
    with pytest.raises(divergence_ledger.LedgerError, match="rows"):
        divergence_ledger.parse('[[rows]]\npair_id = "pair-a"\n')


def test_a_stop_is_reported_when_the_history_holds_unparsable_source(package):
    source = package.root / METHODS
    good = source.read_text(encoding="utf-8")
    source.write_text("def broken(:\n", encoding="utf-8")
    git(package.root, "commit", "-q", "-am", "broken")
    source.write_text(good.replace("return value * 2", "return value * 3"), encoding="utf-8")
    git(package.root, "commit", "-q", "-am", "changed")
    text = package.ledger_path.read_text(encoding="utf-8")
    recorded = package.ledger.rows_for("pair-a")[0].current_side_ast_digest
    package.ledger_path.write_text(text.replace(recorded, "sha256:" + "0" * 64), encoding="utf-8")
    result = ledger_check.check(package.root)
    assert isinstance(result, ledger_check.Findings)
    assert "return value * 3" in "\n".join(result.findings)


@pytest.mark.parametrize(
    "change",
    [
        lambda ruleset: ruleset.update(enforcement="disabled"),
        lambda ruleset: ruleset.update(enforcement="evaluate"),
        lambda ruleset: ruleset.update(target="tag"),
        lambda ruleset: ruleset["conditions"]["ref_name"].update(exclude=["refs/heads/main"]),
    ],
    ids=["disabled", "evaluate-only", "tag-ruleset", "main-excluded"],
)
def test_a_ruleset_that_does_not_block_a_merge_does_not_require_the_job(package, change):
    ruleset = json.loads((package.root / RULESET).read_text(encoding="utf-8"))
    change(ruleset)
    (package.root / RULESET).write_text(json.dumps(ruleset), encoding="utf-8")
    assert any("ruleset" in gap for gap in method_pairs.activation_gaps(package.root))


def test_an_ignored_branch_is_not_a_push_trigger(package):
    workflow = package.root / method_pairs.WORKFLOW
    text = workflow.read_text(encoding="utf-8")
    workflow.write_text(text.replace("branches: [develop, main]", "branches-ignore: [main]"), encoding="utf-8")
    assert any("push to main" in gap for gap in method_pairs.activation_gaps(package.root))
