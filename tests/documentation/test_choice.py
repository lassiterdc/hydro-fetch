"""The choice of a version and the facts on its pages, on the built site of a small project."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "docs"))

import build  # noqa: E402
import reference  # noqa: E402
import tools  # noqa: E402

SYSTEMS = {
    "query": True,
    "estate": True,
    "product": True,
    "resampling": True,
    "reduction": True,
    "delivery": False,
    "acquisition": False,
    "normalization": False,
}
PAGES = (
    "- {page: index.md, title: Home}\n- {page: limits.md, title: Limits}\n- {page: guide.md, title: Guide}\n"
    "- {page: deliver.md, title: Delivering}\n- {page: reference/index.md, title: Reference, made: true}\n"
)


def mark(name: str, system: str, needs: str = "") -> str:
    return f"<!-- passage: {name}\nsystem: {system}\nneeds: [{needs}]\nrelies: nothing\nbecause: a test\n-->\n"


INDEX = f"# Start\n{mark('start', 'acquisition')}\nWordOfTheTitle.\n\n## Read\n{mark('read', 'query')}\nText.\n"
LIMITS = f"# Limits\n{mark('limits', 'query')}\nSome.\n"
GUIDE = (
    f"# Guide\n{mark('guide', 'product')}\nText.\n\n"
    f"## Runs\n{mark('runs', 'resampling')}\n```python\nrun_the_runs()\n```\n\n"
    f"## Send\n{mark('send', 'resampling', 'delivery')}\n```python\nsend_the_delivery()\n```\n"
)
DELIVER = f"# Delivering\n{mark('deliver', 'delivery')}\nHandingOver.\n"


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
    register = tmp_path / "tests" / "equivalence" / "register"
    register.mkdir(parents=True)
    (register / "systems.toml").write_text(
        "".join(
            f'[[system]]\nname = "{name}"\nsentence = "Sentence of {name}."\ncomplete = {str(done).lower()}\n'
            for name, done in SYSTEMS.items()
        ),
        encoding="utf-8",
    )
    (tmp_path / "uv.lock").write_text("locked\n", encoding="utf-8")
    for name, text in {
        "pages.yaml": PAGES,
        "moved.yaml": '"": ""\nsend/: deliver/\nold/: guide/\n',
        "index.md": INDEX,
        "limits.md": LIMITS,
        "guide.md": GUIDE,
        "deliver.md": DELIVER,
    }.items():
        (docs / name).write_text(text, encoding="utf-8")
    git = ["git", "-C", str(tmp_path), "-c", "user.name=a", "-c", "user.email=a@b", "-c", "commit.gpgsign=false"]
    for command in (["init", "-q"], ["commit", "-q", "--allow-empty", "--no-verify", "-m", "one"]):
        subprocess.run([*git, *command], check=True)
    return tmp_path


def whole(site: Path) -> str:
    """Every page and the index of the search."""
    files = [*site.rglob("*.html"), site / "searchindex.js"]
    return "\n".join(file.read_text(encoding="utf-8") for file in files)


def head(project: Path) -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=project, capture_output=True, text=True, check=True
    ).stdout.strip()


def test_a_version_holds_nothing_of_an_unfinished_system_but_its_name_on_one_page(project):
    site = build.build(project, version="0.2.0", steps=False)
    text = whole(site)
    for absent in ("send_the_delivery", "HandingOver", "Delivering", "WordOfTheTitle", "deliver/", "dataset:mrms"):
        assert absent not in text, absent
    assert not (site / "deliver").exists()
    assert not (site / "reference" / "datasets").exists()
    assert not (site / "reference" / "functions" / "hydro_fetch.delivery.deliver.deliver").exists()
    assert (site / "reference" / "functions" / "hydro_fetch.resampling.align.align").is_dir()
    assert "run_the_runs" in (site / "guide" / "index.html").read_text(encoding="utf-8")
    assert ">Start<" in (site / "index.html").read_text(encoding="utf-8").replace("Start<a", "Start<")
    naming = [page for page in site.rglob("*.html") if "Sentence of delivery." in page.read_text(encoding="utf-8")]
    assert naming == [site / "limits" / "index.html"]
    assert "Not in this version" in naming[0].read_text(encoding="utf-8")
    contents = json.loads((site.parent / "contents.json").read_text(encoding="utf-8"))
    assert contents["moved"] == {"": "", "send/": "", "old/": "guide/"}


def test_the_development_copy_holds_everything_and_says_what_it_is(project):
    site = build.build(project, steps=False)
    text = whole(site)
    for present in ("send_the_delivery", "HandingOver", "WordOfTheTitle"):
        assert present in text
    assert "Not in this version" not in text
    for page in site.rglob("*.html"):
        written = page.read_text(encoding="utf-8")
        assert '<meta name="robots" content="noindex">' in written, page
        assert "This is the development copy" in written, page
        assert f"Version dev, commit {head(project)[:12]}." in written, page


def test_every_page_of_a_version_names_it_and_the_evidence_is_of_the_site(project):
    site = build.build(project, version="0.2.0", steps=False)
    for page in site.rglob("*.html"):
        written = page.read_text(encoding="utf-8")
        assert f"Version 0.2.0, commit {head(project)[:12]}." in written, page
        assert "noindex" not in written and "development copy" not in written, page
    files = json.loads((site.parent / "files.json").read_text(encoding="utf-8"))
    assert set(files) == {path.relative_to(site).as_posix() for path in site.rglob("*") if path.is_file()}
    start = (site / "index.html").read_bytes()
    assert files["index.html"] == {"sha256": hashlib.sha256(start).hexdigest(), "size": len(start)}
    record = json.loads((site.parent / "record.json").read_text(encoding="utf-8"))
    assert (record["version"], record["commit"]) == ("0.2.0", head(project))
    assert record["lock_digest"] == hashlib.sha256(b"locked\n").hexdigest()
    assert record["left_out"] == ["delivery", "acquisition", "normalization"]
    assert "deliver.md" not in record["pages"] and record["pages"]["guide.md"] == "none"
    assert record["steps"] == [] and record["mode"] == "without-steps"


def test_a_link_from_a_kept_passage_to_a_left_out_one_fails(project):
    (project / "docs" / "limits.md").write_text(LIMITS + "[x](guide.md#send)\n", encoding="utf-8")
    build.build(project, steps=False)
    with pytest.raises(build.BuildError, match="send"):
        build.build(project, version="0.2.0", steps=False)
    assert not (project / "build" / "docs" / "site").exists()


def test_a_version_without_a_start_page_is_refused_and_reported(project, capsys):
    (project / "docs" / "index.md").write_text(f"# Start\n{mark('start', 'delivery')}\nText.\n", encoding="utf-8")
    with pytest.raises(build.BuildError, match="would have no start page"):
        build.build(project, version="0.2.0", steps=False)
    built = build.build(project, steps=False)
    build.report_release(project)
    assert "a release would be refused" in capsys.readouterr().out
    assert (built / "index.html").is_file()  # the report leaves the site alone


def test_a_kind_of_entry_without_a_system_fails(monkeypatch):
    monkeypatch.delitem(reference.ENTRY_SYSTEMS, "dataset")
    with pytest.raises(reference.RefusedError, match="no system for this kind"):
        reference.entries(reference.Sources())
