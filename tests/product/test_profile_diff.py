"""Tests of the profile change gate: its four refusals, its clean path and its read errors."""

from __future__ import annotations

import copy
import importlib.util
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("check_profile_diff", ROOT / "scripts" / "check_profile_diff.py")
assert _spec is not None and _spec.loader is not None
check_profile_diff = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_profile_diff)

PROFILE_PATH = ROOT / "src" / "hydro_fetch" / "product" / "profile.yaml"
RESULT_PATH = ROOT / "src" / "hydro_fetch" / "product" / "result.yaml"


def _document() -> dict:
    document = yaml.safe_load(PROFILE_PATH.read_text(encoding="utf-8"))
    # The cases below state their new versions, so the old one is fixed here and not the profile's.
    document["version"] = "3.1"
    return document


def _result_document() -> dict:
    return yaml.safe_load(RESULT_PATH.read_text(encoding="utf-8"))


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)
    return completed.stdout.strip()


def _repo_with_profile(tmp_path: Path, document: dict) -> tuple[Path, Path, str]:
    repo = tmp_path / "repo"
    profile = repo / "src" / "hydro_fetch" / "product" / "profile.yaml"
    profile.parent.mkdir(parents=True)
    profile.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "holiday@example.com")
    _git(repo, "config", "user.name", "Holiday")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    head = _git(repo, "rev-parse", "HEAD")
    return repo, profile, head


def _write(profile: Path, document: dict) -> None:
    profile.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")


def _run(profile: Path, base: str | None) -> tuple[int, str]:
    argv = ["--profile", str(profile)]
    if base is not None:
        argv += ["--base", base]
    with pytest.MonkeyPatch.context() as patch:
        from io import StringIO

        stream = StringIO()
        patch.setattr("sys.stderr", stream)
        code = check_profile_diff.main(argv)
    return code, stream.getvalue()


def test_correct_minor_addition_passes(tmp_path):
    old = _document()
    _, profile, base = _repo_with_profile(tmp_path, old)
    new = copy.deepcopy(old)
    new["version"] = "3.2"
    new["fields"]["wind_speed"] = {
        "group": "core",
        "determinism": "deterministic",
        "subsumption": "exact",
    }
    _write(profile, new)
    code, message = _run(profile, base)
    assert code == 0, message


@pytest.mark.parametrize("missing", ["determinism", "subsumption"])
def test_added_field_without_classification_is_refused(tmp_path, missing):
    old = _document()
    _, profile, base = _repo_with_profile(tmp_path, old)
    new = copy.deepcopy(old)
    new["version"] = "3.2"
    new["fields"]["wind_speed"] = {"group": "core", "determinism": "deterministic", "subsumption": "exact"}
    del new["fields"]["wind_speed"][missing]
    _write(profile, new)
    code, message = _run(profile, base)
    assert code == 1
    assert "wind_speed" in message


def test_changed_entry_without_major_increase_is_refused(tmp_path):
    old = _document()
    _, profile, base = _repo_with_profile(tmp_path, old)
    new = copy.deepcopy(old)
    new["version"] = "3.2"
    new["classes"]["grid"]["physical"]["datum"] = "optional"
    _write(profile, new)
    code, message = _run(profile, base)
    assert code == 1
    assert "classes.grid" in message


def test_removed_entry_without_major_increase_is_refused(tmp_path):
    old = _document()
    _, profile, base = _repo_with_profile(tmp_path, old)
    new = copy.deepcopy(old)
    new["version"] = "3.2"
    del new["fields"]["config_identity"]
    _write(profile, new)
    code, message = _run(profile, base)
    assert code == 1
    assert "fields.config_identity" in message


def test_addition_without_minor_increase_is_refused(tmp_path):
    old = _document()
    _, profile, base = _repo_with_profile(tmp_path, old)
    new = copy.deepcopy(old)
    new["fields"]["wind_speed"] = {
        "group": "core",
        "determinism": "deterministic",
        "subsumption": "exact",
    }
    _write(profile, new)
    code, message = _run(profile, base)
    assert code == 1
    assert "wind_speed" in message


def test_version_going_down_is_refused(tmp_path):
    old = _document()
    old["version"] = "3.2"
    _, profile, base = _repo_with_profile(tmp_path, old)
    new = copy.deepcopy(old)
    new["version"] = "3.1"
    _write(profile, new)
    code, message = _run(profile, base)
    assert code == 1
    assert "goes down" in message


def test_major_increase_allows_changing_and_removing_entries(tmp_path):
    old = _document()
    _, profile, base = _repo_with_profile(tmp_path, old)
    new = copy.deepcopy(old)
    new["version"] = "4.0"
    new["classes"]["grid"]["physical"]["datum"] = "optional"
    del new["fields"]["config_identity"]
    _write(profile, new)
    code, message = _run(profile, base)
    assert code == 0, message


def test_unreadable_file_exits_two(tmp_path):
    old = _document()
    repo, _profile, base = _repo_with_profile(tmp_path, old)
    missing = repo / "src" / "hydro_fetch" / "product" / "absent.yaml"
    code, message = _run(missing, base)
    assert code == 2
    assert "cannot read" in message
    malformed = repo / "src" / "hydro_fetch" / "product" / "profile.yaml"
    malformed.write_text("version: [unclosed\n", encoding="utf-8")
    code, message = _run(malformed, base)
    assert code == 2
    assert "invalid YAML" in message


def test_invalid_base_revision_exits_two(tmp_path):
    old = _document()
    _, profile, _ = _repo_with_profile(tmp_path, old)
    code, message = _run(profile, "0123456789abcdef0123456789abcdef01234567")
    assert code == 2
    assert "cannot be read" in message


def test_no_earlier_file_checks_classification_only(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "holiday@example.com")
    _git(repo, "config", "user.name", "Holiday")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD")
    profile = repo / "src" / "hydro_fetch" / "product" / "profile.yaml"
    profile.parent.mkdir(parents=True)
    new = _document()
    _write(profile, new)
    code, message = _run(profile, base)
    assert code == 0, message
    del new["fields"]["units"]["subsumption"]
    _write(profile, new)
    code, message = _run(profile, base)
    assert code == 1
    assert "units" in message


def _profile_2_0() -> dict:
    """Return the shipped profile as the 2.0 profile before the fields of 3.0."""
    old = copy.deepcopy(_document())
    old["version"] = "2.0"
    for name in ("value_versions", "source_files", "lost_days", "product_class", "run_id"):
        del old["fields"][name]
    for name in ("code_identity", "config_identity"):
        old["fields"][name]["subsumption"] = "exact"
    return old


def test_profile_3_0_is_accepted_against_2_0_and_refused_as_2_1(tmp_path):
    new = _document()
    old = _profile_2_0()
    _, profile, base = _repo_with_profile(tmp_path, old)
    _write(profile, new)
    code, message = _run(profile, base)
    assert code == 0, message
    new["version"] = "2.1"
    _write(profile, new)
    code, message = _run(profile, base)
    assert code == 1
    assert "fields" in message


def test_cli_entry_point_returns_the_gate_code(tmp_path):
    old = _document()
    _, profile, base = _repo_with_profile(tmp_path, old)
    new = copy.deepcopy(old)
    new["version"] = "3.2"
    new["fields"]["wind_speed"] = {"group": "core", "determinism": "deterministic", "subsumption": "exact"}
    _write(profile, new)
    completed = subprocess.run(
        [
            check_profile_diff.sys.executable,
            str(ROOT / "scripts" / "check_profile_diff.py"),
            "--base",
            base,
            "--profile",
            str(profile),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr


def _repo_with_forms(tmp_path: Path, files: dict[str, dict]) -> tuple[Path, dict[str, Path], str]:
    repo = tmp_path / "repo"
    paths = {}
    for relative, document in files.items():
        path = repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
        paths[relative] = path
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "holiday@example.com")
    _git(repo, "config", "user.name", "Holiday")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    return repo, paths, _git(repo, "rev-parse", "HEAD")


def _run_gate(argv: list[str]) -> tuple[int, str]:
    from io import StringIO

    with pytest.MonkeyPatch.context() as patch:
        stream = StringIO()
        patch.setattr("sys.stderr", stream)
        code = check_profile_diff.main(argv)
    return code, stream.getvalue()


def test_a_changed_result_form_with_an_unchanged_version_fails_the_gate(tmp_path):
    relative = "src/hydro_fetch/product/result.yaml"
    old = _result_document()
    _, paths, base = _repo_with_forms(tmp_path, {relative: old})
    path = paths[relative]
    new = copy.deepcopy(old)
    new["fields"]["methods"]["subsumption"] = "contains"
    _write(path, new)
    code, message = _run_gate(["--result", str(path), "--base", base])
    assert code == 1
    assert "fields.methods" in message


def test_a_result_form_field_needs_its_classifications_and_a_minor_increase(tmp_path):
    relative = "src/hydro_fetch/product/result.yaml"
    old = _result_document()
    _, paths, base = _repo_with_forms(tmp_path, {relative: old})
    path = paths[relative]
    new = copy.deepcopy(old)
    new["version"] = "1.2"
    new["fields"]["extra"] = {"group": "core", "subsumption": "exact"}
    _write(path, new)
    code, message = _run_gate(["--result", str(path), "--base", base])
    assert code == 1
    assert "extra" in message

    new["fields"]["extra"]["determinism"] = "deterministic"
    _write(path, new)
    code, message = _run_gate(["--result", str(path), "--base", base])
    assert code == 0, message

    new["version"] = "1.1"
    _write(path, new)
    code, message = _run_gate(["--result", str(path), "--base", base])
    assert code == 1
    assert "extra" in message


def test_a_major_result_form_increase_allows_changing_and_removing_entries(tmp_path):
    relative = "src/hydro_fetch/product/result.yaml"
    old = _result_document()
    _, paths, base = _repo_with_forms(tmp_path, {relative: old})
    path = paths[relative]
    new = copy.deepcopy(old)
    new["version"] = "2.0"
    new["fields"]["methods"]["subsumption"] = "contains"
    del new["fields"]["limits"]
    _write(path, new)
    code, message = _run_gate(["--result", str(path), "--base", base])
    assert code == 0, message


def test_the_default_gate_checks_the_profile_and_the_result_form(tmp_path):
    code, message = _run_gate([])
    assert code == 0, message
    files = {
        "src/hydro_fetch/product/profile.yaml": _document(),
        "src/hydro_fetch/product/result.yaml": _result_document(),
    }
    _, paths, base = _repo_with_forms(tmp_path, files)
    profile = paths["src/hydro_fetch/product/profile.yaml"]
    result_form = paths["src/hydro_fetch/product/result.yaml"]
    argv = ["--profile", str(profile), "--result", str(result_form), "--base", base]
    code, message = _run_gate(argv)
    assert code == 0, message
    changed = copy.deepcopy(_result_document())
    changed["fields"]["products"]["determinism"] = "volatile"
    _write(result_form, changed)
    code, message = _run_gate(argv)
    assert code == 1
    assert "fields.products" in message


def test_the_result_form_is_a_file_of_its_own_and_leaves_the_profile_alone():
    assert RESULT_PATH != PROFILE_PATH
    result_form = _result_document()
    profile = _document()
    assert result_form["version"] == "1.1"
    assert check_profile_diff.classification_errors(result_form) == []
    assert check_profile_diff.classification_errors(profile) == []
    for name in ("products", "methods", "periods", "left_out_periods", "limits"):
        assert name not in profile["fields"]
