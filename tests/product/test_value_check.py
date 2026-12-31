"""Tests of the check of undeclared value changes, its statement file and the release wiring."""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
OPTIONS = Path("src/hydro_fetch/product/options.yaml")
STATEMENTS = Path("value_statements.yaml")
OWNERS = (
    "delivery_clock.zone",
    "delivery_form.registered",
    "delivery_missing_ends.dry",
    "delivery_missing_ends.hold",
    "delivery_missing_inside.dry",
    "delivery_missing_inside.interpolate",
    "delivery_names.shorten",
    "delivery_stamps.interval_start",
    "delivery_units.linear",
)

_spec = importlib.util.spec_from_file_location("check_value_versions", ROOT / "scripts" / "check_value_versions.py")
assert _spec is not None and _spec.loader is not None
check = importlib.util.module_from_spec(_spec)
sys.modules["check_value_versions"] = check
_spec.loader.exec_module(check)


def _load_yaml(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _write_yaml(path: Path, document: Any) -> None:
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")


def _copy_tree(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    shutil.copytree(ROOT / "src" / "hydro_fetch", repo / "src" / "hydro_fetch")
    shutil.copy2(ROOT / "pyproject.toml", repo / "pyproject.toml")
    shutil.copy2(ROOT / STATEMENTS, repo / STATEMENTS)
    return repo


def _run(capsys: pytest.CaptureFixture[str], root: Path, *args: str) -> tuple[int, str]:
    code = check.main(["--root", str(root), *args])
    captured = capsys.readouterr()
    return code, captured.out + captured.err


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)
    return completed.stdout.strip()


def _init_git(repo: Path) -> None:
    hooks = repo.parent / "empty-hooks"
    hooks.mkdir(exist_ok=True)
    _git(repo, "init", "-b", "develop")
    _git(repo, "config", "user.email", "tests@example.invalid")
    _git(repo, "config", "user.name", "Tests")
    _git(repo, "config", "commit.gpgsign", "false")
    _git(repo, "config", "core.hooksPath", str(hooks))


def _commit(repo: Path, message: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _accepted_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = _copy_tree(tmp_path)
    _init_git(repo)
    base = _commit(repo, "accepted state")
    return repo, base


def _change_one_option(repo: Path, cells: int = 1) -> None:
    options = _load_yaml(repo / OPTIONS)
    options["decisions"]["delivery_units"]["options"]["linear"]["margins"]["input"]["cells"] = cells
    _write_yaml(repo / OPTIONS, options)


def test_real_tree_is_clean(capsys):
    code, output = _run(capsys, ROOT)
    assert code == 0, output
    assert "clean" in output


def test_changing_an_option_module_without_a_statement_names_the_option(tmp_path, capsys):
    repo = _copy_tree(tmp_path)
    module = repo / "src/hydro_fetch/delivery/changes.py"
    module.write_text(module.read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
    code, output = _run(capsys, repo)
    assert code == 1
    assert "delivery_missing_inside.interpolate" in output
    assert "digest" in output


def test_changing_a_module_an_option_imports_names_the_option(tmp_path, capsys):
    repo = _copy_tree(tmp_path)
    module = repo / "src/hydro_fetch/delivery/__init__.py"
    module.write_text(module.read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
    code, output = _run(capsys, repo)
    assert code == 1
    assert "delivery_names.shorten" in output


def test_changing_only_the_registered_function_names_the_option(tmp_path, capsys):
    repo = _copy_tree(tmp_path)
    options = _load_yaml(repo / OPTIONS)
    options["decisions"]["delivery_names"]["options"]["shorten"]["implementation"] = "hydro_fetch.delivery.changes:hold"
    _write_yaml(repo / OPTIONS, options)
    code, output = _run(capsys, repo)
    assert code == 1
    assert "delivery_names.shorten" in output
    assert "delivery_units.linear" not in output


@pytest.mark.parametrize("part", ["margins", "result_grid"])
def test_changing_an_option_margin_or_result_grid_names_the_option(tmp_path, capsys, part):
    repo = _copy_tree(tmp_path)
    options = _load_yaml(repo / OPTIONS)
    entry = options["decisions"]["delivery_missing_inside"]["options"]["interpolate"]
    if part == "margins":
        entry["margins"]["input"]["cells"] = 1
    else:
        entry["result_grid"] = "unknown"
    _write_yaml(repo / OPTIONS, options)
    code, output = _run(capsys, repo)
    assert code == 1
    assert "delivery_missing_inside.interpolate" in output
    assert "delivery_missing_inside.dry" not in output


def test_a_module_two_options_import_names_both(tmp_path, capsys):
    repo = _copy_tree(tmp_path)
    module = repo / "src/hydro_fetch/delivery/changes.py"
    module.write_text(module.read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
    code, output = _run(capsys, repo)
    assert code == 1
    assert "delivery_missing_inside.interpolate" in output
    assert "delivery_missing_inside.dry" in output
    assert "delivery_missing_ends.dry" in output


def test_a_module_emit_also_imports_names_only_the_shared_code(tmp_path, capsys):
    repo = _copy_tree(tmp_path)
    module = repo / "src/hydro_fetch/product/identity.py"
    module.write_text(module.read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
    code, output = _run(capsys, repo)
    assert code == 1
    assert "shared: the digest" in output
    assert "delivery_missing_inside.interpolate" not in output


def test_a_new_file_nothing_imports_counts_as_shared_code(tmp_path, capsys):
    repo = _copy_tree(tmp_path)
    (repo / "src/hydro_fetch/product/brand_new.py").write_text("VALUE = 1\n", encoding="utf-8")
    code, output = _run(capsys, repo)
    assert code == 1
    assert "shared: the digest" in output


def test_a_data_file_in_the_package_is_owned_by_the_shared_code(tmp_path, capsys):
    repo = _copy_tree(tmp_path)
    (repo / "src/hydro_fetch/product/lookup.yaml").write_text("key: value\n", encoding="utf-8")
    code, output = _run(capsys, repo)
    assert code == 1
    assert "shared: the digest" in output
    code, output = _run(
        capsys, repo, "--restate", "shared", "--change", "same", "--reason", "adds a data file of values"
    )
    assert code == 0, output
    code, output = _run(capsys, repo)
    assert code == 0, output


def test_a_function_reached_only_through_the_registry_is_owned_by_the_option(tmp_path, capsys):
    repo = _copy_tree(tmp_path)
    helper = repo / "src/hydro_fetch/delivery/extra.py"
    helper.write_text("def extra():\n    return 1\n", encoding="utf-8")
    options = _load_yaml(repo / OPTIONS)
    entry = options["decisions"]["delivery_units"]["options"]["linear"]
    entry["implementation"] = "hydro_fetch.delivery.extra:extra"
    entry["value_version"] = "2"
    _write_yaml(repo / OPTIONS, options)
    code, output = _run(
        capsys, repo, "--restate", "delivery_units.linear", "--change", "new", "--reason", "moves its code"
    )
    assert code == 0, output
    code, output = _run(capsys, repo)
    assert code == 0, output
    helper.write_text(helper.read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
    code, output = _run(capsys, repo)
    assert code == 1
    assert "delivery_units.linear" in output
    assert "shared:" not in output


def test_a_result_option_is_checked_like_a_product_option(tmp_path, capsys):
    repo = _copy_tree(tmp_path)
    options = _load_yaml(repo / OPTIONS)
    options["decisions"]["scoring"] = {
        "owner": "fitness",
        "policy": "selection_required",
        "options": {
            "share": {
                "state": "supported",
                "gives": "result",
                "implementation": "hydro_fetch.delivery.changes:hold",
                "value_version": "1",
                "roles": {"input": "one"},
                "kinds": [{"accepts": {"input": {"kind": "level", "time": "instant"}}}],
            }
        },
    }
    _write_yaml(repo / OPTIONS, options)
    code, output = _run(capsys, repo)
    assert code == 1
    assert "scoring.share" in output
    code, output = _run(
        capsys, repo, "--restate", "scoring.share", "--change", "new", "--reason", "registers a result option"
    )
    assert code == 0, output
    code, output = _run(capsys, repo)
    assert code == 0, output
    options = _load_yaml(repo / OPTIONS)
    options["decisions"]["scoring"]["options"]["share"]["vertical_datum"] = "refused"
    _write_yaml(repo / OPTIONS, options)
    code, output = _run(capsys, repo)
    assert code == 1
    assert "scoring.share" in output


def test_changing_the_units_is_a_change_of_the_shared_code(tmp_path, capsys):
    repo = _copy_tree(tmp_path)
    options = _load_yaml(repo / OPTIONS)
    options["units"]["rate"] = "in/h"
    _write_yaml(repo / OPTIONS, options)
    code, output = _run(capsys, repo)
    assert code == 1
    assert "shared: the digest" in output
    code, output = _run(capsys, repo, "--restate", "shared", "--change", "same", "--reason", "states inches")
    assert code == 0, output
    code, output = _run(capsys, repo)
    assert code == 0, output


def test_listing_another_numerical_library_version_needs_a_statement(tmp_path, capsys):
    repo = _copy_tree(tmp_path)
    options = _load_yaml(repo / OPTIONS)
    options["shared"]["libraries"]["numpy"].append("9.9.9")
    _write_yaml(repo / OPTIONS, options)
    code, output = _run(capsys, repo)
    assert code == 1
    assert "shared: the digest" in output
    code, output = _run(capsys, repo, "--restate", "shared", "--change", "same", "--reason", "lists a numpy version")
    assert code == 0, output
    code, output = _run(capsys, repo)
    assert code == 0, output


def test_a_not_numerical_dependency_change_needs_no_label(tmp_path, capsys):
    repo = _copy_tree(tmp_path)
    pyproject = repo / "pyproject.toml"
    text = pyproject.read_text(encoding="utf-8")
    assert '"tenacity",' in text
    pyproject.write_text(text.replace('"tenacity",', '"tenacity>=8.2",'), encoding="utf-8")
    code, output = _run(capsys, repo)
    assert code == 0, output


def test_a_runtime_dependency_in_neither_list_is_refused(tmp_path, capsys):
    repo = _copy_tree(tmp_path)
    pyproject = repo / "pyproject.toml"
    text = pyproject.read_text(encoding="utf-8")
    pyproject.write_text(text.replace('"tenacity",', '"tenacity",\n    "some-new-lib",'), encoding="utf-8")
    code, output = _run(capsys, repo)
    assert code == 1
    assert "some-new-lib" in output


def test_a_computed_import_in_option_code_is_refused_unless_named(tmp_path, capsys):
    repo = _copy_tree(tmp_path)
    module = repo / "src/hydro_fetch/delivery/changes.py"
    module.write_text(
        module.read_text(encoding="utf-8")
        + "\n\ndef _dynamic(name: str):\n    from importlib import import_module\n    return import_module(name)\n",
        encoding="utf-8",
    )
    code, output = _run(capsys, repo)
    assert code == 1
    assert "computed at run time" in output
    assert "delivery_units.linear" in output
    statements = _load_yaml(repo / STATEMENTS)
    named = statements["computed_imports"]
    statements["computed_imports"] = {
        owner: [*named.get(owner, ()), "hydro_fetch.product.identity"] for owner in OWNERS
    }
    _write_yaml(repo / STATEMENTS, statements)
    for owner in OWNERS:
        code, output = _run(capsys, repo, "--restate", owner, "--change", "same", "--reason", "import helper")
        assert code == 0, output
    code, output = _run(capsys, repo)
    assert code == 0, output


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("src/hydro_fetch/product/identity.py", "emit.py imports"),
        ("src/hydro_fetch/delivery/changes.py", "option delivery_units.linear imports"),
    ],
)
def test_naming_an_imported_module_as_computing_no_value_is_refused(tmp_path, capsys, target, expected):
    repo = _copy_tree(tmp_path)
    statements = _load_yaml(repo / STATEMENTS)
    statements["computes_no_value"].append({"path": target, "reason": "claims it computes nothing"})
    _write_yaml(repo / STATEMENTS, statements)
    code, output = _run(capsys, repo)
    assert code == 1
    assert target in output
    assert expected in output


def test_a_new_form_needs_its_profile_entry_and_module_and_no_name_elsewhere(tmp_path, capsys):
    repo = _copy_tree(tmp_path)
    named = _load_yaml(repo / STATEMENTS)["computed_imports"]
    module = repo / "src/hydro_fetch/delivery/plain.py"
    module.write_text("def write(): ...\n\n\ndef read(): ...\n", encoding="utf-8")
    profile_path = repo / "src/hydro_fetch/product/profile.yaml"
    profile = _load_yaml(profile_path)
    profile["formats"]["plain"] = {
        "channel_class": "sidecar_only",
        "writer": "hydro_fetch.delivery.plain:write",
        "reader": "hydro_fetch.delivery.plain:read",
    }
    _write_yaml(profile_path, profile)
    for owner in ("shared", "delivery_form.registered"):
        code, output = _run(capsys, repo, "--restate", owner, "--change", "same", "--reason", "adds a form")
        assert code == 0, output
    code, output = _run(capsys, repo)
    assert code == 0, output
    assert _load_yaml(repo / STATEMENTS)["computed_imports"] == named
    module.write_text("def write(): return 1\n\n\ndef read(): ...\n", encoding="utf-8")
    code, output = _run(capsys, repo)
    assert code == 1
    assert "delivery_form.registered: the digest" in output
    assert "shared: the digest" not in output


def test_a_module_named_as_computing_no_value_needs_a_reason(tmp_path, capsys):
    repo = _copy_tree(tmp_path)
    statements = _load_yaml(repo / STATEMENTS)
    statements["computes_no_value"][0]["reason"] = ""
    _write_yaml(repo / STATEMENTS, statements)
    code, output = _run(capsys, repo)
    assert code == 1
    assert "has no reason" in output


def test_removing_an_option_needs_a_removed_entry(tmp_path, capsys):
    repo = _copy_tree(tmp_path)
    options = _load_yaml(repo / OPTIONS)
    options["decisions"]["delivery_units"]["options"].pop("linear")
    _write_yaml(repo / OPTIONS, options)
    code, output = _run(capsys, repo)
    assert code == 1
    assert "delivery_units.linear" in output
    assert "removed" in output


def test_new_values_without_a_new_label_fail_and_the_right_label_passes(tmp_path, capsys):
    repo, base = _accepted_repo(tmp_path)
    _change_one_option(repo)
    code, output = _run(capsys, repo, "--base", base)
    assert code == 1
    assert "delivery_units.linear" in output
    code, output = _run(capsys, repo, "--restate", "delivery_units.linear", "--change", "new", "--reason", "new values")
    assert code == 1
    assert "used earlier" in output
    options = _load_yaml(repo / OPTIONS)
    options["decisions"]["delivery_units"]["options"]["linear"]["value_version"] = "2"
    _write_yaml(repo / OPTIONS, options)
    code, output = _run(capsys, repo, "--restate", "delivery_units.linear", "--change", "new", "--reason", "new values")
    assert code == 0, output
    code, output = _run(capsys, repo, "--base", base)
    assert code == 0, output


def test_same_values_with_a_changed_label_is_refused_even_when_the_file_agrees(tmp_path, capsys):
    repo, base = _accepted_repo(tmp_path)
    _change_one_option(repo)
    options = _load_yaml(repo / OPTIONS)
    options["decisions"]["delivery_units"]["options"]["linear"]["value_version"] = "2"
    _write_yaml(repo / OPTIONS, options)
    code, output = _run(
        capsys, repo, "--restate", "delivery_units.linear", "--change", "same", "--reason", "same values"
    )
    assert code == 1
    assert "says same with label '2'" in output
    code, output = _run(capsys, repo, "--restate", "delivery_units.linear", "--change", "new", "--reason", "new values")
    assert code == 0, output
    statements = _load_yaml(repo / STATEMENTS)
    statements["options"]["delivery_units.linear"][-1]["change"] = "same"
    _write_yaml(repo / STATEMENTS, statements)
    code, output = _run(capsys, repo, "--base", base)
    assert code == 1
    assert "says same with label" in output


def test_a_label_is_never_used_again_for_an_option_and_the_unused_one_passes(tmp_path, capsys):
    repo, base = _accepted_repo(tmp_path)
    _change_one_option(repo)
    options = _load_yaml(repo / OPTIONS)
    options["decisions"]["delivery_units"]["options"]["linear"]["value_version"] = "2"
    _write_yaml(repo / OPTIONS, options)
    code, output = _run(capsys, repo, "--restate", "delivery_units.linear", "--change", "new", "--reason", "values B")
    assert code == 0, output
    second = _commit(repo, "values B")
    _change_one_option(repo, cells=2)
    options = _load_yaml(repo / OPTIONS)
    options["decisions"]["delivery_units"]["options"]["linear"]["value_version"] = "1"
    _write_yaml(repo / OPTIONS, options)
    code, output = _run(
        capsys, repo, "--restate", "delivery_units.linear", "--change", "new", "--reason", "reuses label A"
    )
    assert code == 1
    assert "used earlier" in output
    options["decisions"]["delivery_units"]["options"]["linear"]["value_version"] = "3"
    _write_yaml(repo / OPTIONS, options)
    code, output = _run(capsys, repo, "--restate", "delivery_units.linear", "--change", "new", "--reason", "values C")
    assert code == 0, output
    code, output = _run(capsys, repo, "--base", second)
    assert code == 0, output
    statements = _load_yaml(repo / STATEMENTS)
    del statements["options"]["delivery_units.linear"][0]
    _write_yaml(repo / STATEMENTS, statements)
    code, output = _run(capsys, repo, "--base", base)
    assert code == 1
    assert "beginning" in output


def test_a_label_is_not_reused_after_the_option_was_removed_and_registered_again(tmp_path, capsys):
    repo, _ = _accepted_repo(tmp_path)
    options = _load_yaml(repo / OPTIONS)
    entry = options["decisions"]["delivery_units"]["options"].pop("linear")
    _write_yaml(repo / OPTIONS, options)
    code, output = _run(
        capsys, repo, "--restate", "delivery_units.linear", "--change", "removed", "--reason", "option removed"
    )
    assert code == 0, output
    removal = _commit(repo, "option removed")
    options = _load_yaml(repo / OPTIONS)
    options["decisions"]["delivery_units"]["options"]["linear"] = entry
    _write_yaml(repo / OPTIONS, options)
    code, output = _run(
        capsys,
        repo,
        "--restate",
        "delivery_units.linear",
        "--change",
        "new",
        "--reason",
        "registered again",
    )
    assert code == 1
    assert "used earlier" in output
    options = _load_yaml(repo / OPTIONS)
    options["decisions"]["delivery_units"]["options"]["linear"]["value_version"] = "3"
    _write_yaml(repo / OPTIONS, options)
    code, output = _run(
        capsys,
        repo,
        "--restate",
        "delivery_units.linear",
        "--change",
        "new",
        "--reason",
        "registered again with a new label",
    )
    assert code == 0, output
    code, output = _run(capsys, repo, "--base", removal)
    assert code == 0, output


def test_a_label_is_never_used_again_for_the_shared_code(tmp_path, capsys):
    repo, _ = _accepted_repo(tmp_path)
    module = repo / "src/hydro_fetch/product/identity.py"
    module.write_text(module.read_text(encoding="utf-8") + "\n# values B\n", encoding="utf-8")
    options = _load_yaml(repo / OPTIONS)
    options["shared"]["value_version"] = "2"
    _write_yaml(repo / OPTIONS, options)
    code, output = _run(capsys, repo, "--restate", "shared", "--change", "new", "--reason", "values B")
    assert code == 0, output
    second = _commit(repo, "shared values B")
    module.write_text(module.read_text(encoding="utf-8") + "\n# reuse\n", encoding="utf-8")
    options = _load_yaml(repo / OPTIONS)
    options["shared"]["value_version"] = "1"
    _write_yaml(repo / OPTIONS, options)
    code, output = _run(capsys, repo, "--restate", "shared", "--change", "new", "--reason", "reuses label A")
    assert code == 1
    assert "used earlier" in output
    options["shared"]["value_version"] = "3"
    _write_yaml(repo / OPTIONS, options)
    code, output = _run(capsys, repo, "--restate", "shared", "--change", "new", "--reason", "values C")
    assert code == 0, output
    code, output = _run(capsys, repo, "--base", second)
    assert code == 0, output


def test_a_release_candidate_needs_its_statement_against_the_last_tag(tmp_path, capsys):
    repo, base = _accepted_repo(tmp_path)
    _git(repo, "tag", "v1.0.0", base)
    module = repo / "src/hydro_fetch/product/emit.py"
    module.write_text(module.read_text(encoding="utf-8") + "\n# release change\n", encoding="utf-8")
    code, output = _run(capsys, repo, "--base", "v1.0.0")
    assert code == 1
    assert "shared" in output
    code, output = _run(capsys, repo, "--restate", "shared", "--change", "same", "--reason", "comment only")
    assert code == 0, output
    code, output = _run(capsys, repo, "--base", "v1.0.0")
    assert code == 0, output


def _history_repo(tmp_path: Path) -> tuple[Path, str, str, str]:
    repo = tmp_path / "history"
    (repo / "src/hydro_fetch/product").mkdir(parents=True)
    (repo / "src/hydro_fetch/__init__.py").write_text("", encoding="utf-8")
    (repo / "src/hydro_fetch/product/__init__.py").write_text("", encoding="utf-8")
    (repo / "src/hydro_fetch/product/emit.py").write_text('"""The one write path."""\n', encoding="utf-8")
    (repo / "src/hydro_fetch/product/profile.yaml").write_text('version: "3.0"\n', encoding="utf-8")
    registry = {
        "decisions": {},
        "units": {"rate": "mm/h", "amount": "mm", "level": "m"},
        "datasets": {},
    }
    _write_yaml(repo / "src/hydro_fetch/product/options.yaml", registry)
    (repo / "pyproject.toml").write_text('[project]\nname = "hydro-fetch"\ndependencies = []\n', encoding="utf-8")
    _init_git(repo)
    c1 = _commit(repo, "first commit")
    registry["shared"] = {"value_version": "1", "libraries": {"numpy": ["1.0"]}}
    _write_yaml(repo / "src/hydro_fetch/product/options.yaml", registry)
    _write_yaml(
        repo / "value_statements.yaml",
        {"not_numerical": [], "computes_no_value": [], "computed_imports": {}, "shared": [], "options": {}},
    )
    assert check.main(["--root", str(repo), "--restate", "shared", "--change", "new", "--reason", "first run"]) == 0
    c2 = _commit(repo, "first run with shared and the file")
    emit = repo / "src/hydro_fetch/product/emit.py"
    emit.write_text(emit.read_text(encoding="utf-8") + "\n# a comment\n", encoding="utf-8")
    assert check.main(["--root", str(repo), "--restate", "shared", "--change", "same", "--reason", "comment only"]) == 0
    c3 = _commit(repo, "shared code comment with a same entry")
    return repo, c1, c2, c3


def test_first_run_and_a_branch_compare_with_the_right_commit(tmp_path, capsys):
    repo, c1, c2, c3 = _history_repo(tmp_path)
    _git(repo, "checkout", "-q", c2)
    code, output = _run(capsys, repo, "--base", c1)
    assert code == 0, output
    _git(repo, "checkout", "-q", "develop")
    code, output = _run(capsys, repo, "--base", c2)
    assert code == 0, output
    _git(repo, "checkout", "-b", "work", c2)
    emit = repo / "src/hydro_fetch/product/emit.py"
    emit.write_text(emit.read_text(encoding="utf-8") + "\n# branch work\n", encoding="utf-8")
    assert check.main(["--root", str(repo), "--restate", "shared", "--change", "same", "--reason", "branch work"]) == 0
    _commit(repo, "branch work")
    common = _git(repo, "merge-base", "develop", "work")
    assert common == c2
    code, output = _run(capsys, repo, "--base", common)
    assert code == 0, output
    code, output = _run(capsys, repo, "--base", c3)
    assert code == 1
    assert "shared" in output
    assert "beginning" in output


def test_first_run_with_shared_alone_in_the_second_commit_is_unreadable_at_the_third(tmp_path, capsys):
    repo, c1, _, _ = _history_repo(tmp_path)
    _git(repo, "checkout", "-b", "shared-alone", c1)
    registry = _load_yaml(repo / "src/hydro_fetch/product/options.yaml")
    registry["shared"] = {"value_version": "1", "libraries": {"numpy": ["1.0"]}}
    _write_yaml(repo / "src/hydro_fetch/product/options.yaml", registry)
    (repo / "value_statements.yaml").unlink(missing_ok=True)
    c2_alone = _commit(repo, "shared without the statement file")
    assert (
        check.main(["--root", str(repo), "--restate", "shared", "--change", "new", "--reason", "first statement"]) == 0
    )
    _commit(repo, "adds the statement file")
    code, output = _run(capsys, repo, "--base", c2_alone)
    assert code == 2
    assert "shared" in output
    assert "value_statements.yaml" in output


def test_missing_or_unreadable_accepted_state_exits_two(tmp_path, capsys):
    repo, _, c2, c3 = _history_repo(tmp_path)
    code, output = _run(capsys, repo, "--base", "deadbeefdeadbeef")
    assert code == 2
    assert "cannot be read" in output
    _git(repo, "checkout", "-b", "broken", c2)
    (repo / "value_statements.yaml").write_text("shared: [\n", encoding="utf-8")
    c_bad = _commit(repo, "broken statement")
    _git(repo, "checkout", c3, "--", "value_statements.yaml")
    code, output = _run(capsys, repo, "--base", c_bad)
    assert code == 2
    assert "invalid YAML" in output
    (repo / "value_statements.yaml").unlink()
    code, output = _run(capsys, repo)
    assert code == 2
    assert "value_statements.yaml" in output


def test_publish_needs_the_value_version_job_and_the_workflow_runs_on_pushes_and_pull_requests():
    publish = _load_yaml(ROOT / ".github/workflows/publish.yml")
    jobs = publish["jobs"]
    assert "value-versions" in jobs
    assert "value-versions" in jobs["publish-to-testpypi"]["needs"]
    assert "value-versions" in jobs["publish-to-pypi"]["needs"]
    runs = [str(step.get("run", "")) for step in jobs["value-versions"]["steps"]]
    assert any("scripts/check_value_versions.py" in run for run in runs)
    workflow = _load_yaml(ROOT / ".github/workflows/value-versions.yml")
    triggers = workflow.get("on", workflow.get(True))
    assert "push" in triggers
    assert "pull_request" in triggers
    runs = [str(step.get("run", "")) for step in workflow["jobs"]["value-versions"]["steps"]]
    assert any("scripts/check_value_versions.py" in run for run in runs)
