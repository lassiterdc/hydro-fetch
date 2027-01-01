"""Review of the made pages: the roots behind an entry, the one refusal and the signatures."""

from __future__ import annotations

import argparse
import dataclasses
import sys
from pathlib import Path
from typing import Annotated

import pytest
from pydantic import BaseModel, BeforeValidator, Field

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "docs"))

import reference  # noqa: E402


def item_reader(value: object) -> object:
    return value


class Holder(BaseModel):
    names: list[Annotated[str, BeforeValidator(item_reader)]] = Field(description="Names.")
    labels: dict[str, Annotated[str, BeforeValidator(item_reader)]] = Field(description="Labels.")


def test_a_validator_of_an_item_is_behind_its_field():
    entries, _ = reference.collect(reference.Sources(models={"store-list": (Holder,)}, rules={}))
    for name in ("store-list:names", "store-list:labels"):
        assert [root.name.rpartition(".")[2] for root in entries[name].roots] == ["item_reader"]


def test_every_entry_of_the_package_has_an_answer():
    sources = reference.Sources()
    entries, problems = reference.collect(sources)
    assert problems == []
    for name, entry in entries.items():
        assert len(reference._answer(entry)["roots"]) == len(entry.roots), name


def test_a_name_that_is_no_function_does_not_hide_an_entry_on_no_page(tmp_path):
    rule_type = dataclasses.make_dataclass("Rule", ["name", "file", "fields", "text", "check"])
    nowhere = rule_type("nowhere", "other.yaml", (), "A rule.", item_reader)
    sources = reference.Sources(rules={"nowhere": nowhere}, functions=[{"name": "hydro_fetch.gone"}])
    copy = tmp_path / "copy"
    copy.mkdir()
    with pytest.raises(reference.RefusedError) as refused:
        reference.write(copy, [], True, sources)
    assert "`hydro_fetch.gone` is no function or class of the package" in str(refused.value)
    assert "rule:nowhere: the entry is on no page" in str(refused.value)


MADE_PACKAGE = '''from typing import NamedTuple


class Pair(NamedTuple):
    """A pair."""

    first: int
    second: int = 2


def only(first, /, second=1):
    """Only."""
'''


@pytest.mark.parametrize(
    ("name", "signature"),
    [("only", "only(first, /, second=1)"), ("Pair", "Pair(first: int, second: int = 2)")],
)
def test_a_signature_says_how_to_call(tmp_path, name, signature):
    package = tmp_path / "madepkg"
    package.mkdir()
    (package / "__init__.py").write_text(MADE_PACKAGE, encoding="utf-8")
    sources = reference.Sources(functions=[{"name": f"madepkg.{name}"}], package="madepkg", search_path=tmp_path)
    entries, _ = reference.collect(sources)
    assert entries[f"function:madepkg.{name}"].allowed == signature


NOT_FIELDS = '''from typing import ClassVar, NamedTuple

from pydantic import BaseModel


class Pair(NamedTuple):
    """A pair."""

    first: int

    @property
    def double(self) -> int:
        """Twice."""
        return 2 * self.first


class Model(BaseModel):
    """A model."""

    limit: ClassVar[int] = 1
    first: int

    @property
    def double(self) -> int:
        """Twice."""
        return 2 * self.first
'''


@pytest.mark.parametrize(("name", "signature"), [("Pair", "Pair(first: int)"), ("Model", "Model(*, first: int)")])
def test_a_property_and_a_class_variable_are_no_arguments(tmp_path, name, signature):
    package = tmp_path / "madepkg"
    package.mkdir()
    (package / "__init__.py").write_text(NOT_FIELDS, encoding="utf-8")
    sources = reference.Sources(functions=[{"name": f"madepkg.{name}"}], package="madepkg", search_path=tmp_path)
    entries, _ = reference.collect(sources)
    assert entries[f"function:madepkg.{name}"].allowed == signature


class Reader:
    @classmethod
    def read(cls, value: str) -> str:
        return value


def run_command() -> None:
    """Do nothing."""


def test_a_class_method_that_reads_an_argument_is_behind_it():
    def parser() -> argparse.ArgumentParser:
        found = argparse.ArgumentParser(description="Text.")
        found.add_argument("--name", type=Reader.read, help="A name.")
        return found

    command = reference.Command(parser, {}, run_command)
    entries, _ = reference.collect(reference.Sources(commands={"madeup": command}))
    assert any(root.name.endswith("Reader.read") for root in entries["command:madeup --name"].roots)
