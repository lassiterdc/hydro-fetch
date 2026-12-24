"""Which files outside the legacy tree must be tested against it, and whether any of them imports it.

Imports are read from source text. Nothing is imported to compute the list.
"""

from __future__ import annotations

import ast
import os
from collections.abc import Iterator
from functools import partial
from pathlib import Path

from hydro_fetch.equivalence.corpus_record import LEGACY, Check, Clean, Findings, NotMeasured, Result
from hydro_fetch.equivalence.range_cutter import tracked_files

PACKAGE = "src/hydro_fetch"
OWN = f"{PACKAGE}/equivalence/"


def _imports(source: str) -> Iterator[tuple[int, int, str]]:
    """(line, relative level, dotted name) for every name a source may import."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, 0, alias.name
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            for alias in node.names:
                yield node.lineno, node.level, base
                if alias.name != "*":
                    yield node.lineno, node.level, f"{base}.{alias.name}".lstrip(".")


def _resolve(name: str, level: int, importer: Path, roots: list[Path], known: set[Path]) -> set[Path]:
    """The known files an import of `name` runs, packages on the way included."""
    if level:
        roots = [importer.parents[level - 1]]
    parts = name.split(".") if name else []
    for base in roots:
        found = set()
        for depth in range(len(parts) + 1):
            here = base.joinpath(*parts[:depth])
            candidates = [here / "__init__.py"]
            if depth:
                candidates.append(here.parent / f"{here.name}.py")
            found.update(c for c in candidates if c in known and (depth or level))
        if found:
            return found
    return set()


def _follow(start: list[Path], repository: Path, legacy_root: Path) -> tuple[set[Path], list[str]]:
    """Every file reached from `start`, and one finding per import that reaches the legacy tree."""
    legacy = {legacy_root / p for p in tracked_files(legacy_root, LEGACY) if p.endswith(".py")}
    known = {repository / p for p in tracked_files(repository, "*.py")} | legacy
    shared = [repository, repository / "src", legacy_root, legacy_root / "src"]
    legacy_folders = sorted({p.parent for p in legacy})
    reached, queue, findings = set(start), list(start), []
    while queue:
        path = queue.pop()
        name_in_report = path.relative_to(repository).as_posix()
        try:
            imports = list(_imports(path.read_text(encoding="utf-8-sig")))
        except (SyntaxError, ValueError) as error:
            findings.append(f"{name_in_report}: cannot be read for imports ({error})")
            continue
        for line, level, name in imports:
            targets = _resolve(name, level, path, [*shared, path.parent], known) or _resolve(
                name, level, path, legacy_folders, legacy
            )
            for target in targets:
                if target in legacy:
                    where = target.relative_to(legacy_root).as_posix()
                    finding = f"{name_in_report}:{line} imports the legacy file {where}"
                    if finding not in findings:
                        findings.append(finding)
                elif target not in reached:
                    reached.add(target)
                    queue.append(target)
    return reached, findings


def _report(title: str, repository: Path, start: list[Path], legacy_root: Path) -> Result:
    reached, findings = _follow(start, repository, legacy_root)
    names = sorted(name for p in reached if not (name := p.relative_to(repository).as_posix()).startswith(OWN))
    print(f"{title}: {len(names)} file(s) to test against the legacy code", *names, sep="\n  ")
    if findings:
        return Findings(tuple(sorted(findings)))
    return Clean({"files": names})


def check_package(root: Path) -> Result:
    modules = [root / p for p in tracked_files(root, PACKAGE) if p.endswith(".py") and not p.startswith(OWN)]
    return _report("package", root, modules, root)


def check_projects(root: Path, projects: Path | None) -> Result:
    if projects is None or not projects.is_dir():
        return NotMeasured("the hydro-fetch_projects repository (set HYDRO_FETCH_PROJECTS)")
    start = [projects / p for p in tracked_files(projects, "*.py")]
    return _report("hydro-fetch_projects", projects, start, root)


def checks(projects: Path | None = None) -> list[Check]:
    """The two retrofit checks. `projects` defaults to the HYDRO_FETCH_PROJECTS variable."""
    if projects is None and os.environ.get("HYDRO_FETCH_PROJECTS"):
        projects = Path(os.environ["HYDRO_FETCH_PROJECTS"])
    return [
        Check("retrofit surface, package", None, check_package),
        Check(
            "retrofit surface, hydro-fetch_projects",
            None,
            partial(check_projects, projects=projects),
            may_be_unmeasured=True,
        ),
    ]
