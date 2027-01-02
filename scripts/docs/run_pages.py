"""Run the steps of the pages and put their results into the copy of the pages.

A given wheel is installed, at the locked versions, into a new environment with the kernel that
runs the steps. Each page runs in a folder of its own outside the checkout, its blocks in their
order; pages run beside each other. Into the copy go below each step what it printed, each picture
as a file beside the page, each value at its mark, each file at its mark, and at the top the links
to the notebook of the page and to its start files. The sources of the pages are not touched.

Below a step run by hand stands what its record of `by_hand.py` says it printed, with date and
version. The calls that the processes of a page make are recorded: one that `docs/calls.yaml` lacks
fails the page, and a page that asked a source while stored files stood in says that its results
are a trial.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import by_hand
import jupytext
import nbclient
import nbformat
import steps
import uses
from jupyter_client.kernelspec import KernelSpecManager
from jupyter_client.manager import AsyncKernelManager
from passages import without_marks

HERE = Path(__file__).resolve().parent
# Pages outside `docs/`: their steps are run, and nothing of the run is shown.
OUTSIDE = by_hand.OUTSIDE
# The one function that asks a source, or the stored files that stand in for it.
ASKS = "hydro_fetch.acquisition.source.Adapter.source"
TRIAL = "Stored files stood in for the sources, so the results on this page are a trial."
PYTHON = "3.13"
BASH = "%%bash -e -o pipefail\n"
PICTURES = {"image/png": "png", "image/jpeg": "jpg", "image/svg+xml": "svg"}
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_NUMBER = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?(?!\w|\.\d)")
# The number of an item of an ordered list is no number of the prose.
_ITEM_NUMBER = re.compile(r"^([ \t>*+-]*)\d+[.)](?=\s|$)")
_NOT_PROSE = re.compile(r"<!--.*?-->|(?<!`)(`+)(?!`).+?(?<!`)\1(?!`)|\]\([^)]*\)|<https?:[^>]*>", re.DOTALL)
_FILE_MARK = re.compile(r"([ \t]*)<!--\s*file:\s*(\S+)\s*-->[ \t]*")
_LANGUAGES = {".py": "python", ".sh": "bash", ".yaml": "yaml", ".yml": "yaml", ".toml": "toml"}
_LANGUAGES |= {".json": "json", ".geojson": "json"}


class RunError(Exception):
    """Why the pages cannot be run, or which of their steps failed."""


def _do(*command: str | Path, cwd: Path, env: dict | None = None) -> str:
    done = subprocess.run([str(part) for part in command], cwd=cwd, capture_output=True, text=True, env=env)
    if done.returncode:
        raise RunError(f"{' '.join(map(str, command))}\n{done.stdout}{done.stderr}".rstrip())
    return done.stdout


def make_environment(root: Path, wheel: Path, folder: Path) -> Path:
    """A new environment in `folder` with `wheel` and the group `steps`; return its folder."""
    locked, environment = folder / "locked.txt", folder / "env"
    _do(
        *("uv", "export", "--quiet", "--locked", "--no-default-groups", "--group", "steps", "--no-emit-project"),
        *("--no-hashes", "--output-file", locked),
        cwd=root,
    )
    _do("uv", "venv", "--quiet", "--python", PYTHON, environment, cwd=folder)
    python = environment / "bin" / "python"
    _do(
        *("uv", "pip", "install", "--quiet", "--python", python, "--constraint", locked),
        *(wheel.resolve(), "ipykernel", "pip"),
        cwd=folder,
    )
    (packages,) = environment.glob("lib/python*/site-packages")
    for name in ("sitecustomize.py", "observe.py"):
        shutil.copyfile(HERE / "check_env" / name, packages / name)
    kernel = folder / "kernels" / "steps"
    kernel.mkdir(parents=True)
    argv = [str(python), "-m", "ipykernel_launcher", "-f", "{connection_file}"]
    (kernel / "kernel.json").write_text(
        json.dumps({"argv": argv, "display_name": "steps", "language": "python"}), encoding="utf-8"
    )
    return environment


def _variables(environment: Path, stored: Path | None) -> dict[str, str]:
    """The variables of a step: nothing of the setup of whoever runs the check."""
    env = {
        name: value
        for name, value in os.environ.items()
        if name not in ("PYTHONPATH", "PYTHONHOME") and not name.startswith("HYDRO_FETCH_")
    }
    env["PATH"] = f"{environment / 'bin'}{os.pathsep}{env.get('PATH', os.defpath)}"
    env["VIRTUAL_ENV"] = str(environment)
    env["IPYTHONDIR"] = str(environment.parent / "ipython")
    # `pip install` has no index, so it can only find what is installed.
    env["PIP_NO_INDEX"] = env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    if stored is not None:
        env["HYDRO_FETCH_CHECK_STORED"] = str(stored.resolve())
    return env


def _source(block: steps.Block) -> str:
    code = block.code.rstrip("\n")
    return BASH + code if block.language == "bash" else code


def _execute(page: str, cells: list[tuple[str, str]], environment: Path, folder: Path, env: dict) -> list[list]:
    """The outputs of each cell; `cells` are pairs of the place in the page and the code."""
    specs = KernelSpecManager(kernel_dirs=[str(environment.parent / "kernels")])
    manager = AsyncKernelManager(kernel_name="steps", kernel_spec_manager=specs)
    notebook = nbformat.v4.new_notebook(cells=[nbformat.v4.new_code_cell(code) for _, code in cells])

    def refuse_exit(cell_index: int, execute_reply: dict, **_) -> None:
        # `exit()` ends a cell without an error, and what follows it is not run.
        if any(payload.get("source") == "ask_exit" for payload in execute_reply["content"].get("payload", ())):
            raise RunError(f"{cells[cell_index][0]}: the step failed: it calls `exit()`, which skips what follows")

    client = nbclient.NotebookClient(
        notebook,
        km=manager,
        timeout=600,
        kernel_name="steps",
        resources={"metadata": {"path": str(folder)}},
        on_cell_executed=refuse_exit,
    )
    try:
        client.execute(env=env, cleanup_kc=True)
    except nbclient.exceptions.CellExecutionError as reason:
        where, cell = next(
            (where, cell)
            for (where, _), cell in zip(cells, notebook.cells, strict=True)
            if any(output.output_type == "error" for output in cell.outputs)
        )
        printed = "".join(output.get("text", "") for output in cell.outputs)
        raise RunError(f"{where}: the step failed\n{printed}{_ANSI.sub('', str(reason))}".rstrip()) from reason
    except RunError:
        raise
    except Exception as reason:  # a kernel that dies or a cell that takes too long
        raise RunError(f"{page}: the steps could not be run: {reason}") from reason
    return [cell.outputs for cell in notebook.cells]


def _results(outputs: list) -> tuple[str, list[tuple[str, bytes]]]:
    """What a step printed, and its pictures as (suffix, content). What went to stderr is not shown."""
    printed, pictures = "", []
    for output in outputs:
        if output.output_type == "stream":
            if output.name == "stdout":
                printed += output.text
            continue
        kind = next((kind for kind in PICTURES if kind in output.data), None)
        if kind:
            data = output.data[kind]
            content = data.encode() if kind == "image/svg+xml" else base64.b64decode(data)
            pictures.append((PICTURES[kind], content))
        elif "text/plain" in output.data:
            printed += output.data["text/plain"] + "\n"
    return _ANSI.sub("", printed).rstrip("\n"), pictures


def _fenced(language: str, content: str, indent: str) -> list[str]:
    longest = max((len(run) for run in re.findall(r"^\s*(`{3,})", content, re.MULTILINE)), default=2)
    fence = "`" * max(3, longest + 1)
    return [f"{indent}{line}" for line in (f"{fence}{language}", *content.split("\n"), fence)]


def _typed_numbers(name: str, page: steps.Page, lines: list[str], printed: dict[int, set[str]]) -> list[str]:
    """Numbers in the prose of a passage that a step of the same passage printed."""
    heading_lines = {line for first, end in page.headings for line in range(first, end)}
    skipped, items = page.code_lines | heading_lines, steps.item_lines("\n".join(lines))
    prose = "\n".join(
        "" if number in skipped else _ITEM_NUMBER.sub(r"\1", line) if number in items else line
        for number, line in enumerate(lines)
    )
    prose = _NOT_PROSE.sub(lambda found: "\n" * found[0].count("\n"), prose)
    problems = []
    for number, line in enumerate(prose.split("\n")):
        passage = sum(first <= number for first, _ in page.headings)
        problems += [
            f"{name}:{number + 1}: the number {found} is printed by a step; write it as `<!-- value: NAME -->`"
            for found in _NUMBER.findall(line)
            if found in printed.get(passage, ())
        ]
    return problems


def _with_files(name: str, lines: list[str], examples: Path) -> list[str]:
    """The lines with each file mark replaced by its file."""
    in_code = steps.code_lines("\n".join(lines))
    result = []
    for number, line in enumerate(lines):
        found = None if number in in_code else _FILE_MARK.fullmatch(line)
        if not found:
            result.append(line)
            continue
        file = examples / found[2]
        if not file.is_file():
            raise RunError(f"{name}: there is no file `{found[2]}` in {examples.name}/")
        content = file.read_text(encoding="utf-8").rstrip("\n")
        result += _fenced(_LANGUAGES.get(file.suffix, "text"), content, found[1])
    return result


def _notebook(name: str, lines: list[str], run: Sequence[steps.Block], examples: Path) -> str:
    """The notebook of a page: its steps as code without outputs, everything else as text."""
    cells, after = [], 0

    def text(first: int, end: int) -> None:
        shown = _with_files(name, lines[first:end], examples)
        words = "\n".join(
            steps.VALUE_OR_SPAN.sub(lambda found: found["code"] or f"`{found['name']}`", line) for line in shown
        ).strip()
        if words:
            cells.append(nbformat.v4.new_markdown_cell(words))

    for block in run:
        text(after, block.first)
        cells.append(nbformat.v4.new_code_cell(_source(block)))
        after = block.end
    text(after, len(lines))
    for number, cell in enumerate(cells):
        cell["id"] = f"cell-{number}"  # the same page gives the same file
    metadata = {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"}}
    return jupytext.writes(nbformat.v4.new_notebook(cells=cells, metadata=metadata), fmt="ipynb")


def _by_hand(block: steps.Block, line: str, record: dict) -> list[str]:
    """What stands below a step run by hand; `line` is the first line of its block."""
    ran = record.get("steps", {}).get(block.name)
    if ran is None:
        return []
    indent = line[: len(line) - len(line.lstrip())]
    added = ["", f"{indent}Run by hand on {record['date']} with version {record['version']}:"]
    if printed := ran["printed"].rstrip("\n"):
        added += ["", *_fenced("text", printed, indent)]
    return [*added, ""]


def _run_page(
    copy: Path,
    row: dict,
    text: str,
    page: steps.Page,
    environment: Path,
    examples: Path,
    stored: Path | None,
    calls: uses.Uses,
    record: dict,
) -> bool:
    """Run the steps of one page; write the results into its copy, unless it stands outside the site.

    Return whether the page asked a source.
    """
    name = row["page"]
    run = [block for block in page.blocks if block.fate == "step"]
    cells = []
    for position, block in enumerate(run):
        cells.append((block.where, _source(block)))
        if position + 1 == len(run) or run[position + 1].passage != block.passage:
            cells += [
                (f"{name}:{value.line + 1}", f"print({value.name})")
                for value in page.values
                if value.passage == block.passage
            ]
    start = row.get("start") or []
    with tempfile.TemporaryDirectory(prefix="hydro-fetch-page-") as scratch:
        folder = Path(scratch)
        env = _variables(environment, stored)
        if start:
            _do(environment / "bin" / "python", HERE / "start_files.py", folder, examples, *start, cwd=folder, env=env)
        # The downloads are taken before a step can change them.
        downloads = {
            path.relative_to(folder).as_posix(): path.read_bytes()
            for wanted in start
            for path in [folder / wanted, *sorted((folder / wanted).rglob("*"))]
            if path.is_file()
        }
        with tempfile.TemporaryDirectory(prefix="hydro-fetch-calls-") as made:
            outputs = iter(_execute(name, cells, environment, folder, env | {"HYDRO_FETCH_CHECK_CALLS": made}))
            observed = uses.Observed(calls)
            observed.read(Path(made))
    if unlisted := observed.unlisted():
        raise RunError("\n".join(f"{name}: {call}: the call has no row in calls.yaml" for call in unlisted))
    asked = ASKS in observed.reached

    results: dict[int, tuple[str, list]] = {}
    values: dict[int, dict[str, str]] = {}
    printed: dict[int, set[str]] = {}
    for position, block in enumerate(run):
        text_out, pictures = _results(next(outputs))
        results[block.first] = (text_out, pictures)
        printed.setdefault(block.passage, set()).update(_NUMBER.findall(text_out))
        if position + 1 == len(run) or run[position + 1].passage != block.passage:
            for value in page.values:
                if value.passage == block.passage:
                    values.setdefault(value.line, {})[value.name] = _results(next(outputs))[0]
    lines = text.split("\n")
    if problems := _typed_numbers(name, page, lines, printed):
        raise RunError("\n".join(problems))
    if name in OUTSIDE:
        return asked

    target = copy / name
    stem = target.stem
    notebook = _notebook(name, lines, run, examples)
    result = list(lines)
    for number, found_values in values.items():
        result[number] = steps.VALUE_OR_SPAN.sub(
            lambda found, known=found_values: found["code"] or known[found["name"]], result[number]
        )
    count = 0
    for block in reversed([block for block in page.blocks if block.fate in ("step", "by-hand")]):
        if block.fate == "by-hand":
            result[block.end : block.end] = _by_hand(block, lines[block.first], record)
            continue
        text_out, pictures = results[block.first]
        if block.hidden:
            continue
        indent = lines[block.first][: len(lines[block.first]) - len(lines[block.first].lstrip())]
        added = ["", *_fenced("text", text_out, indent)] if text_out else []
        for suffix, content in pictures:
            count += 1
            picture = f"{stem}-{count}.{suffix}"
            (target.parent / picture).write_bytes(content)
            added += ["", f"{indent}![Picture of the step](<{picture}>)"]
        if added:
            result[block.end : block.end] = [*added, ""]

    links = [f"[notebook](<{stem}.ipynb>)"]
    for file, content in downloads.items():
        beside = target.parent / f"{stem}-files" / file
        beside.parent.mkdir(parents=True, exist_ok=True)
        beside.write_bytes(content)
        links.append(f"[{file}](<{stem}-files/{file}>)")
    (target.parent / f"{stem}.ipynb").write_text(notebook, encoding="utf-8")
    result = _with_files(name, result, examples)
    # Below the title, or at the top of a page that has none.
    top = next((end for first, end in page.headings if lines[first].startswith("# ")), 0)
    trial = ["", TRIAL] if asked and stored is not None else []
    result[top:top] = [*trial, "", f"Files of this page: {', '.join(links)}.", ""]
    target.write_text("\n".join(result), encoding="utf-8")
    return asked


def run(
    root: Path, copy: Path, pages: list[dict], wheel: Path | None, stored: Path | None
) -> tuple[list[dict], dict[str, str]]:
    """Check and run the pages of `pages.yaml` in `copy`, and the README and the file for contributors.

    `stored` is the folder whose files stand in for the sources; without it, the sources are asked.
    Returns the record of each step and, for each page of the site, where its results come from.
    """
    tracked = set(_do("git", "ls-files", "-z", cwd=root).split("\0")) if (root / ".git").exists() else set()
    examples = root / "docs" / "examples"
    rows = [page for page in pages if not page.get("made")]
    texts = {row["page"]: (copy / row["page"]).read_text(encoding="utf-8") for row in rows}
    for name in OUTSIDE:
        if (root / name).is_file():
            rows.append({"page": name})
            texts[name] = without_marks((root / name).read_text(encoding="utf-8"))
    read = {
        row["page"]: steps.read(row["page"], texts[row["page"]], root, tracked, row.get("start") or ()) for row in rows
    }
    problems = [problem for page in read.values() for problem in page.problems]
    problems += [
        f"{row['page']}:1: pages.yaml calls the page an example, and it has no step"
        for row in rows
        if row.get("example") and not any(block.fate in ("step", "by-hand") for block in read[row["page"]].blocks)
    ]
    if problems:
        raise RunError("\n".join(problems))

    with_steps = [row for row in rows if any(block.fate == "step" for block in read[row["page"]].blocks)]
    records_by_hand = by_hand.records(root)
    # A page without a step still shows its files and its runs by hand.
    for row in rows:
        if row not in with_steps and row["page"] not in OUTSIDE:
            name = row["page"]
            lines = texts[name].split("\n")
            for block in reversed(read[name].blocks):
                if block.fate == "by-hand":
                    lines[block.end : block.end] = _by_hand(block, lines[block.first], records_by_hand.get(name, {}))
            (copy / name).write_text("\n".join(_with_files(name, lines, examples)), encoding="utf-8")
    asked: set[str] = set()
    if with_steps:
        if wheel is None:
            raise RunError("the pages have steps and no wheel is given; name its folder with `--files DIR`")
        with tempfile.TemporaryDirectory(prefix="hydro-fetch-steps-") as scratch:
            environment = make_environment(root, wheel, Path(scratch))
            calls = uses.Uses()
            with ThreadPoolExecutor(max_workers=min(len(with_steps), os.cpu_count() or 1)) as pool:
                jobs = {
                    row["page"]: pool.submit(
                        _run_page,
                        copy,
                        row,
                        texts[row["page"]],
                        read[row["page"]],
                        environment,
                        examples,
                        stored,
                        calls,
                        records_by_hand.get(row["page"], {}),
                    )
                    for row in with_steps
                }
            failed = []
            for name, job in jobs.items():
                try:
                    if job.result():
                        asked.add(name)
                except RunError as reason:
                    failed.append(str(reason))
            if failed:
                raise RunError("\n".join(failed))

    records = []
    for name, page in read.items():
        ran = records_by_hand.get(name, {}).get("steps", {})
        for block in page.blocks:
            if block.fate not in ("step", "by-hand"):
                continue
            outcome, by = "passed", "run"
            if block.fate == "by-hand":
                outcome, by = ran.get(block.name, {}).get("outcome", "not run"), "person"
                outcome = "passed" if outcome == "successful" else outcome
            records.append(
                {"page": name, "name": block.name or f"line {block.first + 1}", "outcome": outcome, "by": by}
            )
    origin = "real" if stored is None else "stored"
    return records, {page["page"]: origin if page["page"] in asked else "none" for page in pages}
