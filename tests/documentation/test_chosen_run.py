"""A version whose page needs an unfinished system, built by the real choice and the real runner."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

import nbclient
import nbformat
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "docs"))

import build  # noqa: E402
import ready  # noqa: E402
import run_pages  # noqa: E402
from jupyter_client.kernelspec import KernelSpecManager  # noqa: E402
from jupyter_client.manager import AsyncKernelManager  # noqa: E402

SYSTEMS = {"product": True, "delivery": False, "normalization": False}
MARK = "<!-- passage: {0}\nsystem: product\nneeds: [{1}]\nrelies: nothing\nbecause: a test\n-->\n"
GUIDE = (
    f"# Guide\n{MARK.format('open', '')}\n```python\nfrom hydro_fetch.product.projection import open_file\n\n"
    'with open_file("sewells_point.nc") as opened:\n    levels = opened.values["water"].values.ravel().tolist()\n'
    "print(levels)\n```\n\n"
    f"## Send\n{MARK.format('send', 'delivery')}\n```python\n"
    "from hydro_fetch.delivery.deliver import deliver\n\n"
    'deliver("sewells_point.nc", "csv", "out/sent", {"units": "m", "clock": "UTC"})\n```\n'
)
PAGES = "- {page: index.md, title: Home}\n- {page: guide.md, title: Guide, start: [sewells_point.nc]}\n"


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture(scope="module")
def wheel(tmp_path_factory) -> Path:
    folder = tmp_path_factory.mktemp("wheel")
    subprocess.run(["uv", "build", "--quiet", "--wheel", "--out-dir", str(folder), str(ROOT)], check=True)
    (found,) = folder.glob("*.whl")
    return found


def test_the_page_and_its_notebook_run_from_start_to_end_without_the_delivery(wheel, tmp_path, monkeypatch):
    environment = run_pages.make_environment(ROOT, wheel, tmp_path)
    monkeypatch.setattr(run_pages, "make_environment", lambda *_: environment)
    root = tmp_path / "project"
    docs = root / "docs"
    docs.mkdir(parents=True)
    shutil.copyfile(ROOT / "docs" / "conf.py", docs / "conf.py")
    shutil.copytree(ROOT / "docs" / "_templates", docs / "_templates")
    for name in ("pyproject.toml", "uv.lock"):
        shutil.copyfile(ROOT / name, root / name)
    register = root / "tests" / "equivalence" / "register"
    register.mkdir(parents=True)
    (register / "systems.toml").write_text(
        "".join(
            f'[[system]]\nname = "{name}"\nsentence = "Of {name}."\ncomplete = {str(done).lower()}\n'
            for name, done in SYSTEMS.items()
        ),
        encoding="utf-8",
    )
    (docs / "index.md").write_text(f"# Start\n{MARK.format('start', '')}\nText.\n", encoding="utf-8")
    (docs / "guide.md").write_text(GUIDE, encoding="utf-8")
    (docs / "pages.yaml").write_text(PAGES, encoding="utf-8")
    (docs / "moved.yaml").write_text("{}\n", encoding="utf-8")
    git = ["git", "-C", str(root), "-c", "user.name=a", "-c", "user.email=a@b", "-c", "commit.gpgsign=false"]
    for command in (["init", "-q"], ["commit", "-q", "--allow-empty", "--no-verify", "-m", "one"]):
        subprocess.run([*git, *command], check=True)

    site = build.build(root, version="0.2.0", wheel=wheel)
    for file in [*site.rglob("*.html"), site / "searchindex.js", *site.rglob("*.ipynb")]:
        assert "deliver(" not in file.read_text(encoding="utf-8"), file
    assert "[1.0, 2.0, 3.0]" in (site / "guide" / "index.html").read_text(encoding="utf-8")

    (notebook_file,) = site.rglob("guide.ipynb")
    (start_file,) = site.rglob("sewells_point.nc")
    reader = tmp_path / "reader"
    reader.mkdir()
    shutil.copyfile(start_file, reader / start_file.name)
    notebook = nbformat.reads(notebook_file.read_text(encoding="utf-8"), as_version=4)
    specs = KernelSpecManager(kernel_dirs=[str(environment.parent / "kernels")])
    manager = AsyncKernelManager(kernel_name="steps", kernel_spec_manager=specs)
    client = nbclient.NotebookClient(notebook, km=manager, kernel_name="steps")
    client.execute(env=run_pages._variables(environment, None), cwd=str(reader), cleanup_kc=True)
    printed = [output.get("text", "") for cell in notebook.cells for output in cell.get("outputs", [])]
    assert printed == ["[1.0, 2.0, 3.0]\n"]

    # The record of this real run answers for its commit: the steps read again are those it ran.
    files = tmp_path / "dist"
    files.mkdir()
    shutil.copyfile(wheel, files / wheel.name)
    (files / "x.tar.gz").write_bytes(b"source")
    sums = "".join(f"{sha(files / name)}  {name}\n" for name in (wheel.name, "x.tar.gz"))
    (files / "SHA256SUMS").write_text(sums, encoding="utf-8")
    commit = build._commit(root)
    assert ready.problems(root, site.parent, commit, "0.2.0", files) == []
