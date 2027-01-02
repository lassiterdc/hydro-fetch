"""The made pages: what they show of the code, when they are refused, and their links."""

from __future__ import annotations

import argparse
import dataclasses
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from pydantic import BaseModel, BeforeValidator, Field, field_validator

from hydro_fetch.product.options import REGISTRY_PATH, load_registry
from hydro_fetch.query import config, rules

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "docs"))

import build  # noqa: E402
import reference  # noqa: E402

DELIVER = "hydro_fetch.delivery.deliver.deliver"
DATUM = "project-file:products.*.datum"


def made(tmp_path: Path, sources: reference.Sources | None = None, **written: str) -> dict[str, str]:
    """Write the made pages beside the written ones and return every page by name."""
    copy = tmp_path / "copy"
    shutil.rmtree(copy, ignore_errors=True)
    copy.mkdir(parents=True)
    for name, text in written.items():
        (copy / f"{name}.md").write_text(text, encoding="utf-8")
    reference.write(copy, [f"{name}.md" for name in written], True, sources)
    return {path.relative_to(copy).as_posix(): path.read_text(encoding="utf-8") for path in copy.rglob("*.md")}


def registry(tmp_path: Path, default: float, values: list[float]):
    """The registry of the package with a dataset and an option that it does not have."""
    body = yaml.safe_load(REGISTRY_PATH.read_text(encoding="utf-8"))
    body["datasets"]["gauge_made_up"] = {
        "text": "A made-up gage dataset.",
        "state": "enabled_future",
        "quantities": {"rainfall": {}},
        "classes": ["time_series"],
        "axes": ["valid_time"],
        "arose": "observation",
    }
    body["decisions"]["made_up"] = {
        "text": "A made-up decision.",
        "owner": "product",
        "policy": "selection_required",
        "options": {
            "one": {
                "text": "A made-up option.",
                "state": "supported",
                "gives": "result",
                "value_version": "1",
                "implementation": "hydro_fetch.delivery.form:registered",
                "roles": {"of": "one"},
                "kinds": [{"accepts": {"of": "any"}}],
                "settings": {
                    "settled": {"text": "A settled one.", "type": "float", "default": default, "ground": "made up"},
                    "contested": {"text": "A contested one.", "type": "float", "contested": {"values": values}},
                },
            }
        },
    }
    path = tmp_path / f"options-{default}.yaml"
    path.write_text(yaml.safe_dump(body), encoding="utf-8")
    return load_registry(path)


def command_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run a made-up thing.")
    parser.add_argument("--times", help="How often.", default=2, choices=[1, 2])
    return parser


def command_main() -> None:
    """Do nothing."""


def test_an_added_dataset_option_and_command_and_changed_values_reach_the_pages(tmp_path):
    command = reference.Command(command_parser, {3: "The data does not allow it."}, command_main)
    before = made(tmp_path, reference.Sources(registry=registry(tmp_path, 1.5, [1.0]), commands={"madeup": command}))
    assert "A made-up gage dataset." in before["reference/datasets.md"]
    assert "A made-up option." in before["reference/method-choices.md"]
    assert "`1.5`: made up" in before["reference/method-choices.md"]
    commands = before["reference/commands.md"]
    for text in ("Run a made-up thing.", "How often.", "one of `1`, `2`", "madeup status 3"):
        assert text in commands
    after = made(tmp_path, reference.Sources(registry=registry(tmp_path, 2.5, [1.0, 4.0])))
    assert "`2.5`: made up" in after["reference/method-choices.md"]
    assert "one of `1.0`, `4.0`" in after["reference/method-choices.md"]
    assert "The package has no command yet." in after["reference/commands.md"]


def test_a_missing_text_of_each_source_and_an_entry_on_no_page_are_refused_together(tmp_path):
    package = tmp_path / "madepkg"
    package.mkdir()
    (package / "__init__.py").write_text("def silent():\n    pass\n", encoding="utf-8")
    base = load_registry()
    name, decision = next(iter(base.decisions.items()))
    nameless = dataclasses.replace(base, decisions={name: dataclasses.replace(decision, text=" ")})
    sources = reference.Sources()
    profile = dataclasses.replace(
        sources.profile,
        fields={"units": dataclasses.replace(sources.profile.fields["units"], text="")},
    )
    mode = dataclasses.make_dataclass("Rule", ["name", "file", "fields", "text", "check"])
    nowhere = mode("nowhere", "other.yaml", (), "", command_main)

    def parser() -> argparse.ArgumentParser:
        found = argparse.ArgumentParser(description="Text.")
        found.add_argument("--quiet")
        return found

    class Bare(BaseModel):
        stores: str = Field()

    sources = reference.Sources(
        registry=nameless,
        profile=profile,
        rules={"nowhere": nowhere},
        models={"store-list": (Bare,)},
        functions=[{"name": "madepkg.silent"}],
        commands={"madeup": reference.Command(parser, {}, command_main)},
        package="madepkg",
        search_path=tmp_path,
    )
    with pytest.raises(reference.RefusedError) as refused:
        made(tmp_path, sources)
    message = str(refused.value)
    for entry in (
        f"decision:{name}",
        "record:units",
        "rule:nowhere",
        "store-list:stores",
        "function:madepkg.silent",
        "command:madeup --quiet",
    ):
        assert f"{entry}: the entry has no text" in message
    assert "rule:nowhere: the entry is on no page" in message


def positive(value: object) -> object:
    return value


def positive_changed(value: object) -> object:
    return value or None


def datum_sources(validator) -> reference.Sources:
    """The package's project file with `validator` on the datum of an entry."""
    from typing import Annotated

    class Entry(config.ProductEntry):
        datum: Annotated[str | None, BeforeValidator(validator)] = Field(default=None, description="Datum.")

    class Project(config.FetchConfig):
        products: dict[str, Entry] = Field(description="Product entries by label.")

    wanted = {name: rule for name, rule in rules.RULES.items() if rule.file == "fetch.yaml"}
    return reference.Sources(models={"project-file": (Project, config.NamedPeriodTable)}, rules=wanted)


def test_the_answer_for_the_datum_changes_with_its_validator_and_its_rule():
    first = reference.now(DATUM, datum_sources(positive))
    second = reference.now(DATUM, datum_sources(positive_changed))
    assert first["roots"] != second["roots"]
    real = reference.now(DATUM)["roots"]
    assert "hydro_fetch.query.entries.datum_text" in real
    assert "hydro_fetch.query.rules.datum_only_for_a_level" in real


def test_a_validator_of_no_field_and_no_rule_stops_the_build(tmp_path):
    class Stray(BaseModel):
        stores: str = Field(description="Stores.")

        @field_validator("gone", check_fields=False)
        @classmethod
        def checks_nothing(cls, value):
            return value

    with pytest.raises(reference.RefusedError, match="checks_nothing: a validator of no field and no rule"):
        made(tmp_path, reference.Sources(models={"store-list": (Stray,)}, rules={}))


@pytest.fixture
def project(tmp_path):
    docs = tmp_path / "project" / "docs"
    docs.mkdir(parents=True)
    shutil.copyfile(ROOT / "docs" / "conf.py", docs / "conf.py")
    shutil.copytree(ROOT / "docs" / "_templates", docs / "_templates")
    (docs.parent / "pyproject.toml").write_text(
        '[project]\nname = "x"\ndescription = "What it is."\nauthors = [{name = "A"}]\n', encoding="utf-8"
    )
    (docs / "pages.yaml").write_text(
        "- {page: index.md, title: Home}\n- {page: reference/index.md, title: Reference, made: true}\n",
        encoding="utf-8",
    )
    (docs / "moved.yaml").write_text("api/: reference/functions/\n", encoding="utf-8")
    (docs / "index.md").write_text(f"# Start\n\nCall `{DELIVER}` with an `xarray.Dataset`.\n", encoding="utf-8")
    return docs.parent


def test_a_listed_name_is_a_link_on_the_sphinx_site_and_an_unlisted_one_is_not(project):
    index = project / "docs" / "index.md"
    index.write_text(index.read_text(encoding="utf-8") + "\nSee `hydro_fetch.delivery.deliver.load`.\n", "utf-8")
    site = build.build(project)
    start = (site / "index.html").read_text(encoding="utf-8")
    assert f'href="reference/functions/{DELIVER}/"' in start
    assert "generated/xarray.Dataset.html" in start
    assert "load/" not in start
    assert not (site / "reference" / "functions" / "hydro_fetch.delivery.deliver.load").exists()


def test_the_links_hold_on_the_zensical_site(tmp_path):
    pages = made(tmp_path, index=f"# Start\n\nCall `{DELIVER}`.\n")
    assert f"(reference/functions/{DELIVER}.md)" in pages["index.md"]
    (tmp_path / "zensical.toml").write_text('[project]\nsite_name = "x"\ndocs_dir = "copy"\n', encoding="utf-8")
    done = subprocess.run(
        [sys.executable, "-m", "zensical", "build"], cwd=tmp_path, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stdout + done.stderr
    start = (tmp_path / "site" / "index.html").read_text(encoding="utf-8")
    assert f"reference/functions/{DELIVER}/" in start


def test_a_name_the_package_does_not_have_stops_before_sphinx(project, monkeypatch):
    index = project / "docs" / "index.md"
    index.write_text("# Start\n\nCall `hydro_fetch.delivery.deliver.gone`.\n", encoding="utf-8")
    monkeypatch.setattr(build, "sphinx", lambda *_: pytest.fail("Sphinx was started"))
    with pytest.raises(build.BuildError, match="deliver.gone`: the package does not have this name"):
        build.build(project)


def test_a_word_that_is_never_shown_fails_the_build(project, tmp_path):
    package = tmp_path / "madepkg"
    package.mkdir()
    (package / "__init__.py").write_text(
        'def run(pre_refactor_method: bool = False):\n    """Run."""\n', encoding="utf-8"
    )
    sources = reference.Sources(functions=[{"name": "madepkg.run"}], package="madepkg", search_path=tmp_path)
    (project / "docs" / "index.md").write_text("# Start\n\nText.\n", encoding="utf-8")
    with pytest.raises(build.BuildError, match="`pre_refactor_method` is never shown"):
        build.build(project, sources)
