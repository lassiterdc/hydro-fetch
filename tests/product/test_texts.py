"""Every entry of the registry and of both record forms states a text, and a text is no value.

Loading refuses an entry without one. The two form checks leave texts out of what they compare,
and still find a real change beside a changed text.
"""

from __future__ import annotations

import copy
import importlib.util
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from hydro_fetch.product.options import RegistryError, load_registry
from hydro_fetch.product.profile import ProfileError, load_profile
from hydro_fetch.product.result import ResultError, load_result_form

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = Path("src/hydro_fetch/product")
OPTIONS = PACKAGE / "options.yaml"
PROFILE = PACKAGE / "profile.yaml"
RESULT = PACKAGE / "result.yaml"
STATEMENTS = Path("value_statements.yaml")


def _script(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(f"texts_{name}", ROOT / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


values = _script("check_value_versions")
forms = _script("check_profile_diff")


def _read(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _write(path: Path, document: Any) -> Path:
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return path


def _registry() -> dict[str, Any]:
    """The shipped registry with one dataset and one option of each state that is not supported."""
    document = _read(ROOT / OPTIONS)
    document["datasets"]["later"] = {
        "text": "A dataset for later.",
        "state": "enabled_future",
        "quantities": ["rain"],
        "classes": ["grid"],
        "axes": ["valid_time"],
        "arose": "observed",
    }
    listed = document["decisions"]["delivery_units"]["options"]
    listed["later"] = {"text": "Later.", "state": "enabled_future"}
    listed["no"] = {"text": "Never.", "state": "ruled_out", "reason": "wrong"}
    listed["held"] = {"text": "Held.", "state": "blocked", "interface_change": "a new input"}
    return document


@pytest.mark.parametrize(
    "entry",
    [
        ("decisions", "delivery_units"),
        ("decisions", "delivery_units", "options", "linear"),
        ("decisions", "delivery_units", "options", "later"),
        ("decisions", "delivery_units", "options", "no"),
        ("decisions", "delivery_units", "options", "held"),
        ("decisions", "delivery_units", "options", "linear", "settings", "target"),
        ("decisions", "delivery_names", "options", "shorten", "settings", "length"),
        ("datasets", "later"),
    ],
    ids=".".join,
)
def test_a_registry_entry_without_a_text_is_refused(tmp_path, entry):
    document = _registry()
    load_registry(_write(tmp_path / "whole.yaml", document))
    body = document
    for key in entry:
        body = body[key]
    del body["text"]
    with pytest.raises(RegistryError, match=rf"{entry[-1]}: missing text"):
        load_registry(_write(tmp_path / "options.yaml", document))


@pytest.mark.parametrize(
    ("relative", "part", "load", "error"),
    [
        (PROFILE, "fields", load_profile, ProfileError),
        (PROFILE, "classes", load_profile, ProfileError),
        (PROFILE, "formats", load_profile, ProfileError),
        (RESULT, "fields", load_result_form, ResultError),
    ],
)
def test_an_entry_of_a_record_form_without_a_text_is_refused(
    tmp_path: Path, relative: Path, part: str, load: Callable[..., Any], error: type[Exception]
):
    document = _read(ROOT / relative)
    name = next(iter(document[part]))
    del document[part][name]["text"]
    with pytest.raises(error, match=rf"{part}\.{name}: missing text"):
        load(_write(tmp_path / relative.name, document))


def _repository(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    shutil.copytree(ROOT / "src" / "hydro_fetch", repo / "src" / "hydro_fetch")
    shutil.copy2(ROOT / "pyproject.toml", repo / "pyproject.toml")
    shutil.copy2(ROOT / STATEMENTS, repo / STATEMENTS)

    def git(*args: str) -> str:
        command = ["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args]
        return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    git("add", "-A")
    git("-c", "user.name=Tests", "-c", "user.email=tests@example.invalid", "commit", "-q", "-m", "accepted")
    return repo, git("rev-parse", "HEAD")


def _retext(repo: Path) -> None:
    """Change the text of an entry of every sort in the three files."""
    registry = _read(repo / OPTIONS)
    decision = registry["decisions"]["delivery_units"]
    for entry in (decision, decision["options"]["linear"], decision["options"]["linear"]["settings"]["target"]):
        entry["text"] = "Changed."
    _write(repo / OPTIONS, registry)
    for relative in (PROFILE, RESULT):
        document = _read(repo / relative)
        for part in ("fields", "classes", "formats"):
            for entry in document.get(part, {}).values():
                entry["text"] = "Changed."
        _write(repo / relative, document)


def _form_check(repo: Path, base: str) -> int:
    return forms.main(["--base", base, "--profile", str(repo / PROFILE), "--result", str(repo / RESULT)])


def test_a_changed_text_needs_no_version_and_no_statement(tmp_path, capsys):
    repo, base = _repository(tmp_path)
    _retext(repo)
    assert values.main(["--root", str(repo), "--base", base]) == 0, capsys.readouterr().err
    assert _form_check(repo, base) == 0, capsys.readouterr().err


def _change_setting(document: dict[str, Any]) -> None:
    document["decisions"]["delivery_names"]["options"]["shorten"]["settings"]["length"]["default"] = 8


def _change_field(document: dict[str, Any]) -> None:
    document["fields"]["units"]["subsumption"] = "not_compared"


@pytest.mark.parametrize(
    ("relative", "change", "owner", "form_refusal"),
    [
        (OPTIONS, _change_setting, "delivery_names.shorten", None),
        (PROFILE, _change_field, "shared", "fields.units: changed"),
        (RESULT, _change_field, "shared", "fields.units: changed"),
    ],
    ids=["setting", "profile", "result"],
)
def test_a_real_change_beside_a_changed_text_is_still_found(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    relative: Path,
    change: Callable[[dict[str, Any]], None],
    owner: str,
    form_refusal: str | None,
):
    repo, base = _repository(tmp_path)
    _retext(repo)
    document = copy.deepcopy(_read(repo / relative))
    change(document)
    _write(repo / relative, document)
    assert values.main(["--root", str(repo), "--base", base]) == 1
    assert f"{owner}: the digest of the owner is not that of its last entry" in capsys.readouterr().err
    assert _form_check(repo, base) == (0 if form_refusal is None else 1)
    assert (form_refusal or "") in capsys.readouterr().err
