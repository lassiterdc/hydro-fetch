"""Pair a current method with its legacy side, and swap a product's paired steps.

``@replaces(legacy, pair_id=...)`` of ``hydro_fetch.markers`` marks a current method and returns it
unchanged; it stands there because code that computes values may not import this package. The
committed list of pairs, ``method_pairs.json``, is generated from the decorators by this module with
``python -m hydro_fetch.equivalence.method_pairs --write``. The ``ast`` scan it uses lives in
``ledger_check``, which may import nothing of the package.

``swap_preserved`` replaces each paired step of a product with the preserved option of the same
decision when a run asks for the pre-refactor method.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from hydro_fetch.equivalence import divergence_ledger, ledger_check
from hydro_fetch.product import options as option_registry
from hydro_fetch.product.identity import MethodStep
from hydro_fetch.product.options import OptionRefused, Registry

__all__ = [
    "PAIRS_PATH",
    "Pair",
    "Swapped",
    "activation_gaps",
    "load_pairs",
    "pairs_text",
    "preserved_methods",
    "scan_pairs",
    "swap_preserved",
    "unpaired_methods",
    "write_pairs",
]

ROOT = Path(__file__).resolve().parents[3]
PAIRS_PATH = Path(__file__).with_name("method_pairs.json")
PAIRS_RELATIVE = Path("src/hydro_fetch/equivalence/method_pairs.json")
LEDGER_RELATIVE = Path("src/hydro_fetch/equivalence/divergence_ledger.toml")
WORKFLOW = Path(".github/workflows/checks.yml")
SETTINGS = Path(".github/settings.yaml")
PRE_COMMIT = Path(".pre-commit-config.yaml")
JOB_ID = "divergence-ledger"
HOOK_ID = "divergence-ledger"
REQUIRED_CHECK = "checks-passed"
EXTRACTION_KEY = re.compile(r"^.+:\d+-\d+$")
_MISSING = object()


@dataclass(frozen=True)
class Pair:
    """One pair: the current side of a method and the legacy side it replaces."""

    pair_id: str
    current: str
    legacy: str


@dataclass(frozen=True)
class Swapped:
    """The result of ``swap_preserved``: the steps, the replaced pairs and the ledger version."""

    steps: tuple[MethodStep, ...]
    pairs: tuple[str, ...] | None
    ledger_version: str | None
    stays: tuple[str, ...] = ()

    def statement(self) -> dict[str, Any] | None:
        """Return the plain data a caller puts into the configuration it records, or None."""
        if self.ledger_version is None:
            return None
        return {"ledger_version": self.ledger_version, "pairs": list(self.pairs or ())}


# The list of pairs.


def scan_pairs(root: str | Path | None = None) -> tuple[Pair, ...]:
    """Generate the pairs from the decorators in the source under `root/src`."""
    return tuple(
        Pair(item["pair_id"], item["current"], item["legacy"]) for item in ledger_check.scan_pairs(Path(root or ROOT))
    )


def pairs_text(pairs: Sequence[Pair]) -> str:
    """Return the JSON text of `pairs`, sorted by pair id."""
    data = [
        {"pair_id": pair.pair_id, "current": pair.current, "legacy": pair.legacy}
        for pair in sorted(pairs, key=lambda pair: pair.pair_id)
    ]
    return json.dumps(data, indent=2) + "\n"


def write_pairs(root: str | Path | None = None) -> Path:
    """Write the generated list of pairs below `root` and return its path."""
    base = Path(root or ROOT)
    path = base / PAIRS_RELATIVE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(pairs_text(scan_pairs(base)), encoding="utf-8")
    return path


def load_pairs(path: str | Path | None = None) -> tuple[Pair, ...]:
    """Read a committed list of pairs (the package's own by default)."""
    pairs_path = PAIRS_PATH if path is None else Path(path)
    try:
        raw = json.loads(pairs_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{pairs_path}: cannot read the list of pairs: {exc}") from exc
    if not isinstance(raw, list):
        raise ValueError(f"{pairs_path}: expected a list of pairs")
    pairs = []
    for index, item in enumerate(raw, 1):
        if not isinstance(item, Mapping) or not all(
            isinstance(item.get(name), str) and item.get(name) for name in ("pair_id", "current", "legacy")
        ):
            raise ValueError(f"{pairs_path}: pair {index} needs string pair_id, current and legacy")
        pairs.append(Pair(item["pair_id"], item["current"], item["legacy"]))
    return tuple(pairs)


def preserved_methods(registry: Registry) -> tuple[tuple[str, str, Any], ...]:
    """Return ``(decision, option, entry)`` for every registered option that has a pair_id setting."""
    return tuple(
        (decision_name, option_name, option)
        for decision_name, decision in registry.decisions.items()
        for option_name, option in decision.options.items()
        if "pair_id" in option.settings
    )


def unpaired_methods(registry: Registry, pairs: Sequence[Pair]) -> tuple[str, ...]:
    """Name every preserved option whose method no decorator names as a legacy side."""
    named = {pair.legacy for pair in pairs}
    return tuple(
        f"{decision}={option}"
        for decision, option, entry in preserved_methods(registry)
        if entry.implementation not in named
    )


def pairs_without_rows(pairs: Sequence[Pair], ledger: divergence_ledger.Ledger) -> tuple[str, ...]:
    """Name every pair that has no row in `ledger`."""
    have = {row.pair_id for row in ledger.rows}
    return tuple(pair.pair_id for pair in pairs if pair.pair_id not in have)


def rows_without_pair(pairs: Sequence[Pair], ledger: divergence_ledger.Ledger) -> tuple[str, ...]:
    """Name every pair id that a row of `ledger` gives but `pairs` does not hold."""
    have = {pair.pair_id for pair in pairs}
    return tuple(sorted({row.pair_id for row in ledger.rows if row.pair_id not in have}))


# The swap.


def swap_preserved(
    steps: Sequence[MethodStep],
    *,
    pre_refactor_method: bool = False,
    preserved_settings: Mapping[str, Mapping[str, Any]] | None = None,
    registry: Registry | None = None,
    pairs: Sequence[Pair] | None = None,
    ledger: divergence_ledger.Ledger | None = None,
) -> Swapped:
    """Return the steps of a product with every paired current step replaced by its preserved one.

    With `pre_refactor_method=True` each step whose option names the current side of a pair is
    replaced by the preserved option of the same decision, built with ``options.resolve``: it
    gets the settings both options declare, then the entries of ``preserved_settings[pair_id]``
    for the settings only the preserved option has. `inputs`, `produces` and `final` are kept.
    The ledger rows of the replaced pairs are printed. A step whose pair has only a stored
    extraction stays on its current method; that pair's id is named in `stays`. Each replaced
    pair is named in `pairs` by its id.

    With `pre_refactor_method=False` the steps are returned unchanged and `pairs` and
    `ledger_version` are None.
    """
    ordered = tuple(steps)
    if not pre_refactor_method:
        return Swapped(ordered, None, None)
    registry = registry or option_registry.load_registry()
    found_pairs = tuple(pairs) if pairs is not None else load_pairs()
    ledger = ledger if ledger is not None else divergence_ledger.load()
    by_current = {pair.current: pair for pair in found_pairs}
    given = {} if preserved_settings is None else {str(key): value for key, value in preserved_settings.items()}
    out: list[MethodStep] = []
    replaced: list[str] = []
    stays: list[str] = []
    for step in ordered:
        decision = registry.decisions.get(step.decision)
        current = None if decision is None else decision.options.get(step.option)
        implementation = None if current is None else current.implementation
        pair = None if implementation is None else by_current.get(implementation)
        if pair is None:
            out.append(step)
            continue
        if EXTRACTION_KEY.match(pair.legacy):
            stays.append(pair.pair_id)
            out.append(step)
            continue
        preserved_name = None
        preserved = None
        if decision is not None:
            for name, entry in decision.options.items():
                if entry.implementation == pair.legacy:
                    preserved_name, preserved = name, entry
                    break
        if preserved_name is None or preserved is None:
            raise OptionRefused(
                step.decision,
                pair.legacy,
                f"pair {pair.pair_id!r} names a preserved method that is no option of this decision",
            )
        shared = {}
        if current is not None:
            for name in current.settings:
                if name in preserved.settings and name in step.settings:
                    shared[name] = step.settings[name]
        extra = given.get(pair.pair_id, {})
        if not isinstance(extra, Mapping):
            raise OptionRefused(step.decision, extra, f"preserved_settings[{pair.pair_id!r}] must be a mapping")
        resolved = option_registry.resolve(step.decision, preserved_name, {**shared, **extra}, registry=registry)
        out.append(
            MethodStep(
                decision=resolved.decision,
                option=resolved.option,
                settings=resolved.settings,
                inputs=step.inputs,
                produces=step.produces,
                final=step.final,
            )
        )
        if pair.pair_id not in replaced:
            replaced.append(pair.pair_id)
        rows = ledger.rows_for(pair.pair_id)
        if rows:
            for row in rows:
                print(row.as_text())
        else:
            print(f"pair {pair.pair_id}: no ledger row")
    return Swapped(tuple(out), tuple(replaced), ledger.version, tuple(stays))


# The resting job and hook.


def _load_yaml(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _triggers(document: Mapping[str, Any]) -> Any:
    for key, value in document.items():
        if key == "on" or key is True:
            return value
    return None


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


def _matched(value: str, patterns: Sequence[Any]) -> bool:
    return any(fnmatch.fnmatchcase(value, str(pattern)) for pattern in patterns)


def _push_branch_covered(
    branch: str,
    branches: Sequence[Any] | None,
    branches_ignore: Sequence[Any] | None,
    has_tag_filter: bool,
) -> bool:
    if has_tag_filter and branches is None and branches_ignore is None:
        return False
    if branches is not None and not _matched(branch, branches):
        return False
    return not (branches_ignore is not None and _matched(branch, branches_ignore))


def _push_gaps(push: Mapping[str, Any]) -> list[str]:
    branches = None if "branches" not in push else _as_list(push["branches"])
    branches_ignore = None if "branches-ignore" not in push else _as_list(push["branches-ignore"])
    has_tag_filter = "tags" in push or "tags-ignore" in push
    return [
        f"workflow trigger push to {branch} is missing"
        for branch in ("develop", "main")
        if not _push_branch_covered(branch, branches, branches_ignore, has_tag_filter)
    ]


def _required_check_job_gaps(jobs: Any) -> list[str]:
    job = jobs.get(REQUIRED_CHECK) if isinstance(jobs, Mapping) else None
    if not isinstance(job, Mapping):
        return [f"workflow job {REQUIRED_CHECK} is missing"]
    gaps: list[str] = []
    if job.get("name") != REQUIRED_CHECK:
        gaps.append(f"workflow job {REQUIRED_CHECK} name is {job.get('name')!r}, not {REQUIRED_CHECK!r}")
    if JOB_ID not in _as_list(job.get("needs", [])):
        gaps.append(f"workflow job {REQUIRED_CHECK} does not need {JOB_ID}")
    # GitHub counts a skipped required check as passed, and a job whose need failed is skipped.
    if job.get("if") != "always()":
        gaps.append(f"workflow job {REQUIRED_CHECK} does not have if: always()")
    return gaps


def _workflow_gaps(root: Path) -> list[str]:
    path = root / WORKFLOW
    if not path.is_file():
        return [f"workflow file {WORKFLOW} is missing"]
    try:
        document = _load_yaml(path)
    except (OSError, yaml.YAMLError) as exc:
        return [f"workflow file {WORKFLOW} cannot be read: {exc}"]
    if not isinstance(document, Mapping):
        return [f"workflow file {WORKFLOW} cannot be read"]
    gaps: list[str] = []
    jobs = document.get("jobs")
    job = jobs.get(JOB_ID) if isinstance(jobs, Mapping) else None
    if not isinstance(job, Mapping):
        gaps.append(f"workflow job {JOB_ID} is missing")
    else:
        if job.get("name") != JOB_ID:
            gaps.append(f"workflow job {JOB_ID} name is {job.get('name')!r}, not {JOB_ID!r}")
        if "if" in job or "continue-on-error" in job:
            gaps.append(f"workflow job {JOB_ID} has if or continue-on-error")
        steps = job.get("steps")
        runs = (
            [step for step in steps if isinstance(step, Mapping) and "ledger_check.py" in str(step.get("run", ""))]
            if isinstance(steps, list)
            else []
        )
        if not runs:
            gaps.append(f"workflow job {JOB_ID} has no step that starts ledger_check.py")
        for step in runs:
            if "if" in step or "continue-on-error" in step:
                gaps.append(f"workflow step that starts ledger_check.py in job {JOB_ID} has if or continue-on-error")
                break
    gaps.extend(_required_check_job_gaps(jobs))
    triggers = _triggers(document)
    if isinstance(triggers, str):
        triggers = {triggers: None}
    if isinstance(triggers, list):
        triggers = {str(item): None for item in triggers}
    if not isinstance(triggers, Mapping):
        triggers = {}
    if "pull_request" not in triggers:
        gaps.append("workflow trigger pull_request is missing")
    # A version tag is checked by the workflow that calls this one.
    if "workflow_call" not in triggers:
        gaps.append("workflow trigger workflow_call is missing")
    push = triggers.get("push", _MISSING)
    if push is _MISSING:
        gaps.extend(f"workflow trigger push to {branch} is missing" for branch in ("develop", "main"))
    elif isinstance(push, Mapping):
        gaps.extend(_push_gaps(push))
    return gaps


def _branch_named(entry: str, branch: str) -> bool:
    return entry == branch or entry.endswith(f"/{branch}") or fnmatch.fnmatchcase(branch, entry)


def _ruleset_requires_check(ruleset: Any, branch: str) -> bool:
    """Whether `ruleset` blocks a merge into `branch` until the required check has passed."""
    if not isinstance(ruleset, Mapping) or ruleset.get("enforcement") != "active":
        return False
    if ruleset.get("target") not in (None, "branch"):
        return False
    conditions = ruleset.get("conditions")
    ref_name = conditions.get("ref_name") if isinstance(conditions, Mapping) else None
    include = ref_name.get("include") if isinstance(ref_name, Mapping) else None
    if not isinstance(include, list) or not any(_branch_named(str(entry), branch) for entry in include):
        return False
    exclude = ref_name.get("exclude")
    if isinstance(exclude, list) and any(
        str(entry) in ("~ALL", "~DEFAULT_BRANCH") or _branch_named(str(entry), branch) for entry in exclude
    ):
        return False
    rules = ruleset.get("rules")
    if not isinstance(rules, list):
        return False
    for rule in rules:
        if not isinstance(rule, Mapping) or rule.get("type") != "required_status_checks":
            continue
        parameters = rule.get("parameters")
        checks = parameters.get("required_status_checks") if isinstance(parameters, Mapping) else None
        if isinstance(checks, list) and any(
            isinstance(check, Mapping) and check.get("context") == REQUIRED_CHECK for check in checks
        ):
            return True
    return False


def _settings_gaps(root: Path) -> list[str]:
    path = root / SETTINGS
    if not path.is_file():
        return [f"settings file {SETTINGS} is missing"]
    try:
        document = _load_yaml(path)
    except (OSError, yaml.YAMLError) as exc:
        return [f"settings file {SETTINGS} cannot be read: {exc}"]
    repository = document.get("public_repository") if isinstance(document, Mapping) else None
    rulesets = repository.get("rules") if isinstance(repository, Mapping) else None
    found = list(rulesets.values()) if isinstance(rulesets, Mapping) else []
    return [
        f"required check {REQUIRED_CHECK} on {branch} is missing from {SETTINGS}"
        " (once committed, also apply it with scripts/check_settings.py; the file alone blocks no merge)"
        for branch in ("develop", "main")
        if not any(_ruleset_requires_check(ruleset, branch) for ruleset in found)
    ]


def _hook_gaps(root: Path) -> list[str]:
    path = root / PRE_COMMIT
    if not path.is_file():
        return [f"pre-commit hook {HOOK_ID} is missing"]
    try:
        document = _load_yaml(path)
    except (OSError, yaml.YAMLError) as exc:
        return [f"pre-commit file {PRE_COMMIT} cannot be read: {exc}"]
    hooks: list[Mapping[str, Any]] = []
    repos = document.get("repos") if isinstance(document, Mapping) else None
    if isinstance(repos, list):
        for repo in repos:
            if not isinstance(repo, Mapping) or not isinstance(repo.get("hooks"), list):
                continue
            hooks.extend(hook for hook in repo["hooks"] if isinstance(hook, Mapping) and hook.get("id") == HOOK_ID)
    if not hooks:
        return [f"pre-commit hook {HOOK_ID} is missing"]
    gaps: list[str] = []
    for hook in hooks:
        if "ledger_check.py" not in str(hook.get("entry", "")):
            gaps.append(f"pre-commit hook {HOOK_ID} does not start ledger_check.py")
        if "stages" in hook and "pre-commit" not in _as_list(hook["stages"]):
            gaps.append(f"pre-commit hook {HOOK_ID} does not run on every commit (stages {hook['stages']!r})")
    return gaps


def activation_gaps(root: str | Path | None = None) -> list[str]:
    """Name what is missing from the activation of the check, once a pair or a row exists.

    While the repository has neither a pair nor a ledger row, the check is at rest and nothing is
    missing: an empty list is returned. Otherwise every gap is named on its own.
    """
    base = Path(root or ROOT)
    pairs = scan_pairs(base)
    committed = []
    pairs_path = base / PAIRS_RELATIVE
    if pairs_path.is_file():
        try:
            loaded = json.loads(pairs_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            loaded = []
        committed = loaded if isinstance(loaded, list) else []
    ledger_text = ""
    ledger_path = base / LEDGER_RELATIVE
    if ledger_path.is_file():
        ledger_text = ledger_path.read_text(encoding="utf-8", errors="replace")
    has_row = any(line.strip() == "[[row]]" for line in ledger_text.splitlines())
    if not pairs and not committed and not has_row:
        return []
    return [*_workflow_gaps(base), *_settings_gaps(base), *_hook_gaps(base)]


def main(argv: list[str] | None = None) -> int:
    """Write the generated list of pairs with ``--write``; print it otherwise."""
    parser = argparse.ArgumentParser(description="Generate the list of method pairs from the source.")
    parser.add_argument("--write", action="store_true", help="write method_pairs.json")
    args = parser.parse_args(argv)
    if args.write:
        print(write_pairs())
        return 0
    print(pairs_text(scan_pairs()), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
