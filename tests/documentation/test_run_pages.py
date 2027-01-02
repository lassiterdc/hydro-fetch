"""The steps of made-up pages, run in a real environment with the wheel of this checkout."""

from __future__ import annotations

import base64
import json
import shutil
import subprocess
import sys
import zlib
from pathlib import Path

import nbclient
import nbformat
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "docs"))

import run_pages  # noqa: E402
from jupyter_client.kernelspec import KernelSpecManager  # noqa: E402
from jupyter_client.manager import AsyncKernelManager  # noqa: E402


def _png() -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return len(data).to_bytes(4, "big") + kind + data + zlib.crc32(kind + data).to_bytes(4, "big")

    header = (1).to_bytes(4, "big") * 2 + bytes([8, 0, 0, 0, 0])
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(b"\0\0")) + chunk(b"IEND", b"")


PICTURE = f"""from IPython.display import Image, display
import base64
display(Image(base64.b64decode("{base64.b64encode(_png()).decode()}")))"""

PAGE = f"""# Rain

There are <!-- value: gages --> gages, and `<!-- value: gages -->` is the mark.

<!-- file: list.yaml -->

```python
from hydro_fetch.product.projection import open_file

with open_file("sewells_point.nc") as opened:
    values = opened.values["water"].values.ravel().tolist()
gages = len(values) + 4
print("| level |\\n| - |\\n| " + str(values[-1]) + " |")
```

```python
{PICTURE}
```

```bash
pip install hydro-fetch | grep -o "already satisfied"
echo
cat list.yaml
```

<!-- output: hidden -->
```python
print("unseen")
```
"""


@pytest.fixture(scope="module")
def wheel(tmp_path_factory) -> Path:
    folder = tmp_path_factory.mktemp("wheel")
    subprocess.run(["uv", "build", "--quiet", "--wheel", "--out-dir", str(folder), str(ROOT)], check=True)
    (found,) = folder.glob("*.whl")
    return found


@pytest.fixture(scope="module")
def environment(wheel, tmp_path_factory) -> Path:
    return run_pages.make_environment(ROOT, wheel, tmp_path_factory.mktemp("environment"))


@pytest.fixture
def project(tmp_path: Path, environment, monkeypatch) -> Path:
    """A folder for one run, which uses the environment of the module."""
    monkeypatch.setattr(run_pages, "make_environment", lambda *_: environment)
    (tmp_path / "docs" / "examples").mkdir(parents=True)
    (tmp_path / "docs" / "examples" / "list.yaml").write_text("gages: 7\n", encoding="utf-8")
    (tmp_path / "copy").mkdir()
    return tmp_path


def run(project: Path, text: str, start: tuple[str, ...] = ("sewells_point.nc", "list.yaml")) -> str:
    """Run the page `rain.md` with `text`; return its copy."""
    page = project / "copy" / "rain.md"
    page.write_text(text, encoding="utf-8")
    run_pages.run(project, project / "copy", [{"page": "rain.md", "start": list(start)}], Path("a.whl"), None)
    return page.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("language", "code"),
    [
        ("bash", "false\necho after"),
        ("bash", "false | cat"),
        ("python", "raise ValueError('broken')"),
        ("python", "exit(1)"),
    ],
)
def test_a_failing_step_fails_the_page(project, language, code):
    with pytest.raises(run_pages.RunError, match=r"rain\.md:3: the step failed"):
        run(project, f"# Rain\n\n```{language}\n{code}\n```\n", ())


@pytest.mark.parametrize(
    ("mark", "language", "named"),
    [
        ("", "python", "the step failed"),
        ("<!-- output: hidden -->\n", "python", "the step failed"),
        ("<!-- by-hand: deliver, needs: trust-me -->\n", "bash", "cannot need `trust-me`"),
    ],
)
def test_a_broken_delivery_fails_after_a_sound_setup_whatever_its_mark(project, mark, language, named):
    broken = "from hydro_fetch.delivery.deliver import deliver\ndeliver('gone.nc', 'csv', 'out', {})"
    with pytest.raises(run_pages.RunError, match=named):
        run(project, f"# Rain\n\n```python\nimport hydro_fetch\n```\n\n{mark}```{language}\n{broken}\n```\n", ())


def test_results_stand_in_the_copy_and_in_the_second_site_program(project, tmp_path):
    copy = run(project, PAGE)
    assert "There are 7 gages, and `<!-- value: gages -->` is the mark." in copy
    assert "```yaml\ngages: 7\n```" in copy
    assert "```text\n| level |\n| - |\n| 3.0 |\n```" in copy
    assert "already satisfied\n\ngages: 7\n```" in copy
    assert "unseen\n```" not in copy
    assert "![Picture of the step](<rain-1.png>)" in copy
    assert (project / "copy" / "rain-1.png").read_bytes() == _png()
    assert "[notebook](<rain.ipynb>)" in copy and "[sewells_point.nc](<rain-files/sewells_point.nc>)" in copy
    assert (project / "copy" / "rain-files" / "list.yaml").read_text(encoding="utf-8") == "gages: 7\n"

    zensical = tmp_path / "zensical"
    shutil.copytree(project / "copy", zensical / "docs")
    (zensical / "zensical.toml").write_text('[project]\nsite_name = "x"\n', encoding="utf-8")
    subprocess.run([sys.executable, "-m", "zensical", "build"], cwd=zensical, check=True, capture_output=True)
    built = (zensical / "site" / "rain" / "index.html").read_text(encoding="utf-8")
    for shown in ("3.0", "There are 7 gages", "rain-1.png", "already satisfied"):
        assert shown in built, shown


def test_the_notebook_gives_the_results_of_the_page_from_its_start_files_alone(project, environment, tmp_path):
    copy = run(project, PAGE)
    notebook = nbformat.reads((project / "copy" / "rain.ipynb").read_text(encoding="utf-8"), as_version=4)
    code = [cell for cell in notebook.cells if cell.cell_type == "code"]
    assert len(code) == 4 and not any(cell.outputs for cell in code)
    assert "There are `gages` gages" in notebook.cells[0].source

    folder = tmp_path / "reader"
    shutil.copytree(project / "copy" / "rain-files", folder)
    specs = KernelSpecManager(kernel_dirs=[str(environment.parent / "kernels")])
    manager = AsyncKernelManager(kernel_name="steps", kernel_spec_manager=specs)
    client = nbclient.NotebookClient(notebook, km=manager, kernel_name="steps")
    client.execute(env=run_pages._variables(environment, None), cwd=str(folder), cleanup_kc=True)
    printed = ["".join(output.get("text", "") for output in cell.outputs).rstrip("\n") for cell in code]
    for number in (0, 2):
        assert f"```text\n{printed[number]}\n```" in copy


def test_a_page_without_the_passage_it_needs_fails(project):
    setup, use = "\n## Setup\n\n```python\nname = 1\n```\n", "\n## Use\n\n```python\nprint(name + 1)\n```\n"
    assert "```text\n2\n```" in run(project, "# T\n" + setup + use, ())
    assert "```python" in run(project, "# T\n" + setup, ())
    with pytest.raises(run_pages.RunError, match="NameError"):
        run(project, "# T\n" + use, ())


def test_a_typed_number_that_a_step_printed_is_refused(project):
    with pytest.raises(run_pages.RunError, match=r"rain\.md:3: the number 41 is printed"):
        run(project, "# T\n\nThe answer is 41.\n\n```python\nprint(41)\n```\n", ())


def test_the_source_of_a_page_is_not_touched_and_the_record_says_what_ran(wheel, tmp_path):
    """The whole build: it makes its own environment, and the stored files stand in for the sources."""
    import build

    docs = tmp_path / "docs"
    docs.mkdir()
    shutil.copyfile(ROOT / "docs" / "conf.py", docs / "conf.py")
    shutil.copytree(ROOT / "docs" / "_templates", docs / "_templates")
    (tmp_path / "pyproject.toml").write_bytes((ROOT / "pyproject.toml").read_bytes())
    (tmp_path / "uv.lock").write_bytes((ROOT / "uv.lock").read_bytes())
    source = (
        "# Start\n\n<!-- passage: start\nsystem: product\nrelies: nothing\nbecause: a test\n-->\n\n"
        "```python\nfrom hydro_fetch.acquisition import source\nprint(source.stored_files.name)\n"
        f"{PICTURE}\n```\n"
    )
    (docs / "index.md").write_text(source, encoding="utf-8")
    (docs / "pages.yaml").write_text("- {page: index.md, title: Home}\n", encoding="utf-8")
    (docs / "moved.yaml").write_text("{}\n", encoding="utf-8")
    with pytest.raises(build.BuildError, match="no wheel is given"):
        build.build(tmp_path)

    site = build.build(tmp_path, wheel=wheel)
    assert (docs / "index.md").read_text(encoding="utf-8") == source
    page = (site / "index.html").read_text(encoding="utf-8")
    assert "stored" in page and "index-1.png" in page and ".ipynb" in page
    record = json.loads((site.parent / "record.json").read_text(encoding="utf-8"))
    assert record["mode"] == "change" and record["pages"] == {"index.md": "none"} and record["wheel"]
    assert record["steps"] == [{"page": "index.md", "name": "line 9", "outcome": "passed", "by": "run"}]
