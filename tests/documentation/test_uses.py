"""What the roots of an entry use, the calls that cannot be followed and the calls that happen."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from hydro_fetch.delivery.deliver import deliver
from hydro_fetch.product import options
from tests.delivery import products
from tests.delivery.test_deliver import settings

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "docs"))

import passages  # noqa: E402
import reference  # noqa: E402
import run_pages  # noqa: E402
import uses  # noqa: E402

from tests.documentation.test_run_pages import environment, project, wheel  # noqa: E402, F401

CORE = '''
from small import helpers
from small.helpers import Held, shared as renamed

TABLE = {"one": helpers.one}


def root(value, chosen):
    """A root."""
    chosen(value)
    TABLE["one"](value)
    Held().method()
    return renamed(value)


class Owner:
    def mine(self):
        return helpers.one(1)

    def other(self):
        return helpers.two(1)
'''
HELPERS = """
def one(value):
    return value


def two(value):
    return value


def shared(value):
    return deeper(value)


def deeper(value):
    return value


class Held:
    def method(self):
        return 1
"""
FROM_CALLER = {"in": "small.core.root", "call": "chosen(value)", "from_caller": "handed in"}
HELD = {"in": "small.core.root", "call": "TABLE['one'](value)", "functions": ["small.helpers.one"]}


def small(tmp_path: Path, core: str = CORE, helpers: str = HELPERS) -> reference.Sources:
    """A package of its own, with nothing but its two modules."""
    package = tmp_path / "src" / "small"
    package.mkdir(parents=True, exist_ok=True)
    for name, text in (("__init__", ""), ("core", core), ("helpers", helpers)):
        (package / f"{name}.py").write_text(text, encoding="utf-8")
    nothing = SimpleNamespace(decisions={}, datasets={}, classes={}, formats={}, fields={})
    return reference.Sources(
        registry=nothing,
        profile=nothing,
        result_form=nothing,
        rules={},
        models={},
        functions=[],
        commands={},
        package="small",
        search_path=tmp_path / "src",
        root=tmp_path,
    )


def root_of(read: uses.Uses, name: str) -> reference.Root:
    unit = read.units[name]
    lines = unit.module.path.read_text(encoding="utf-8").splitlines(keepends=True)
    return reference.Root(name, "".join(lines[unit.nodes[0].lineno - 1 : unit.nodes[0].end_lineno]))


def followed(read: uses.Uses, name: str) -> uses.Followed:
    return read.follow([root_of(read, name)])


def test_direct_and_below_are_followed_through_imports_constants_and_method_names(tmp_path):
    read = uses.Uses(small(tmp_path), [FROM_CALLER, HELD])
    found = followed(read, "small.core.root")
    assert set(found.uses) == {"small.core.TABLE", "small.helpers.Held", "small.helpers.shared", "small.helpers.one"}
    assert set(found.below) == {"small.helpers.deeper"}
    assert found.unlisted == []
    # A root that is a method is that method, and not its class.
    assert set(followed(read, "small.core.Owner.mine").uses) == {"small.helpers.one"}


def test_comments_layout_and_docstrings_change_no_digest(tmp_path):
    before = followed(uses.Uses(small(tmp_path), [FROM_CALLER, HELD]), "small.core.root")
    changed = HELPERS.replace("    return deeper(value)", '    """Now told."""\n    # why\n    return deeper( value )')
    after = followed(uses.Uses(small(tmp_path, helpers=changed), [FROM_CALLER, HELD]), "small.core.root")
    assert after == before
    changed = HELPERS.replace("def deeper(value):\n    return value", "def deeper(value):\n    return -value")
    after = followed(uses.Uses(small(tmp_path, helpers=changed), [FROM_CALLER, HELD]), "small.core.root")
    assert after.below != before.below and after.uses == before.uses


@pytest.mark.parametrize(
    ("rows", "told"),
    [
        ([HELD], "small.core.root: chosen(value): the call has no row"),
        ([FROM_CALLER, {**HELD, "functions": ["small.helpers.gone"]}], "has no function `small.helpers.gone`"),
        ([FROM_CALLER, HELD, {**HELD, "call": "gone()"}], "gone(): there is no such call"),
        ([{**FROM_CALLER, "from_caller": ""}, HELD], "needs its reason"),
    ],
)
def test_a_missing_stale_or_wrong_row_fails(tmp_path, rows, told):
    sources = small(tmp_path)
    read = uses.Uses(sources, rows)
    problems = [*read.row_problems, *read.stale_rows()]
    problems += [f"{call}: the call has no row" for call in followed(read, "small.core.root").unlisted]
    assert any(told in problem for problem in problems), problems


def test_every_call_that_an_entry_reaches_has_its_row():
    entries, _ = reference.collect(reference.Sources())
    relies = tuple(entries)
    every = passages.Passage("docs/all.md", 1, "all", "query", (), relies, None, "")
    assert uses.check([every]) == []


def test_a_delivery_makes_no_call_that_the_code_and_the_rows_do_not_hold(tmp_path, monkeypatch):
    read = uses.Uses()
    monkeypatch.setattr(options, "REGISTRY_PATH", products.write_registry(tmp_path))
    source = products.source(tmp_path / "source.nc")
    with uses.observed_calls(read) as observed:
        deliver(source, "swmm_time_series", tmp_path / "out", settings(), run_context=products.RUN)
    assert len(observed.calls) > 50
    assert observed.unlisted() == []
    # The same calls without the rows are refused.
    observed.uses = uses.Uses(calls=[])
    assert any("changes.apply calls" in line for line in observed.unlisted())


# The step of a second process: `python`, started by `bash`.
ASKING = """# Rain

```bash
python -c "from hydro_fetch.acquisition import source; source.adapter_for('mrms_v12').source()"
```
"""


def run_asking(folder: Path) -> tuple[str, dict[str, str]]:
    page = folder / "copy" / "rain.md"
    page.write_text(ASKING, encoding="utf-8")
    stored = ROOT / "scripts" / "docs" / "stored"
    _, origins = run_pages.run(folder, folder / "copy", [{"page": "rain.md"}], Path("a.whl"), stored)
    return page.read_text(encoding="utf-8"), origins


def test_a_page_that_asked_a_source_says_that_its_results_are_a_trial(project):  # noqa: F811
    shown, origins = run_asking(project)
    assert run_pages.TRIAL in shown and origins == {"rain.md": "stored"}


def test_a_call_of_a_second_process_that_the_list_lacks_is_reported_with_its_page(project, monkeypatch):  # noqa: F811
    text = """# Rain

```bash
python -c "from hydro_fetch.product.projection import open_file; open_file('sewells_point.nc').close()"
```
"""
    rows = [{"page": "rain.md", "start": ["sewells_point.nc"]}]

    def run_page() -> None:
        (project / "copy" / "rain.md").write_text(text, encoding="utf-8")
        run_pages.run(project, project / "copy", rows, Path("a.whl"), None)

    run_page()  # with its rows, the calls of this page are all listed
    listed = uses.Uses
    monkeypatch.setattr(run_pages.uses, "Uses", lambda: listed(calls=[]))
    told = r"rain\.md: .*container\.open_artifact calls .*: the call has no row in calls\.yaml"
    with pytest.raises(run_pages.RunError, match=told):
        run_page()
