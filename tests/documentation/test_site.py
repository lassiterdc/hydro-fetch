"""The build of the site and the checks of the finished folder, on small sites of their own.

Every case runs with the network cut off: the proxies point at a closed port.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "docs"))

import build  # noqa: E402
import site_check  # noqa: E402
import tools  # noqa: E402

PAGES = "- {page: index.md, title: Home}\n- {page: guide.md, title: Guide}\n"
INDEX = """# Start

<!-- passage: start
relies: nothing
-->

The [guide](guide.md#the-second-part) says more.

```markdown
<!-- passage: example -->
```
"""
GUIDE = "# Guide\n\n## The second part\n\n| a | b |\n| - | - |\n| 1 | 2 |\n\nWrite `{version}` and `!!!` in code.\n"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    tools.program("lychee")  # the one thing that is fetched, once
    for name in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")


@pytest.fixture
def project(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    shutil.copyfile(ROOT / "docs" / "conf.py", docs / "conf.py")
    shutil.copytree(ROOT / "docs" / "_templates", docs / "_templates")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "x"\ndescription = "What it is."\nauthors = [{name = "A"}]\n', encoding="utf-8"
    )
    (docs / "pages.yaml").write_text(PAGES, encoding="utf-8")
    (docs / "moved.yaml").write_text('"": ""\nold/: guide/\n', encoding="utf-8")
    (docs / "index.md").write_text(INDEX, encoding="utf-8")
    (docs / "guide.md").write_text(GUIDE, encoding="utf-8")
    return tmp_path


def add(project: Path, name: str, text: str) -> None:
    with (project / "docs" / name).open("a", encoding="utf-8") as file:
        file.write(text)


def test_a_sound_site_is_handed_on(project):
    site = build.build(project)
    contents = json.loads((site.parent / "contents.json").read_text(encoding="utf-8"))
    assert [page["page"] for page in contents["pages"]] == ["", "guide/"]
    assert contents["pages"][1]["headings"] == ["Guide", "The second part"]
    start = (site / "index.html").read_text(encoding="utf-8")
    assert "passage: start" not in start and "passage: example" in start  # the mark goes, code stays
    assert not (site / "_static" / "webpack-macros.html").exists()


@pytest.mark.parametrize(
    ("page", "text", "named"),
    [
        ("guide.md", "\n[x](gone.md)\n", "gone.md"),
        ("guide.md", "\n![x](gone.png)\n", "gone.png"),
        ("guide.md", "\n[x](#gone)\n", "gone"),
        ("index.md", "\n[x](guide.md#gone)\n", "gone"),
        ("guide.md", "\n[x](https://github.com/lassiterdc/hydro-fetch/blob/develop/README.md)\n", "develop"),
        ("guide.md", "\n!!! note\n    Text.\n", "guide.md: line"),
        ("guide.md", "\n::: hydro_fetch\n", "guide.md: line"),
        ("guide.md", "\n```{note}\nText.\n```\n", "guide.md: line"),
        ("guide.md", "\nSee {doc}`index`.\n", "a role in braces"),
        ("guide.md", "\nThe {{ name }}.\n", "template brackets"),
    ],
)
def test_a_page_with_a_fault_is_refused_and_named(project, page, text, named):
    add(project, page, text)
    with pytest.raises(build.BuildError, match=named):
        build.build(project)
    assert not (project / "build" / "docs" / "site").exists()


def test_a_link_to_our_code_at_a_version_tag_passes(project):
    add(project, "guide.md", "\n[x](https://github.com/lassiterdc/hydro-fetch/blob/v0.2.0/README.md)\n")
    build.build(project)


@pytest.mark.parametrize(
    ("name", "text", "named"),
    [
        ("pages.yaml", "- {page: index.md, title: Home}\n", "guide.md: the page is in no menu"),
        ("pages.yaml", PAGES + "- {page: gone.md, title: Gone}\n", "gone.md: pages.yaml lists the page"),
        ("pages.yaml", "[]\n", "no pages"),
        ("moved.yaml", "usage/: gone/\n", "`usage/`: its new place `gone/` is absent"),
        ("conf.py", "extensions = ['myst_parser', 'no_such_extension']\n", "no_such_extension"),
    ],
)
def test_a_fault_of_the_lists_or_the_settings_is_refused(project, name, text, named):
    (project / "docs" / name).write_text(text, encoding="utf-8")
    with pytest.raises(build.BuildError, match=named):
        build.build(project)


def test_the_finished_folder_is_checked_against_its_contents(project):
    site = build.build(project)
    contents = json.loads((site.parent / "contents.json").read_text(encoding="utf-8"))
    assert site_check.check(site, contents, {}) == []
    contents["pages"].append({"page": "made/", "headings": [], "entries": []})
    contents["pages"][1]["entries"] = ["project-file:gone"]
    contents["pages"][1]["headings"].append("Gone")
    page = site / "guide" / "index.html"
    page.write_text(
        page.read_text(encoding="utf-8").replace("</body>", '<div class="system-message">broke</div></body>'),
        encoding="utf-8",
    )
    found = "\n".join(site_check.check(site, contents, {}))
    for part in ("made/: the page is absent", "`project-file:gone` is absent", "`Gone` is absent", "error: broke"):
        assert part in found
    assert site_check.check(site, {"pages": []}, {}) == ["the build has no pages"]
