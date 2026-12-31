"""The text of the workflow file: a table with one line for each step, and one rule for each kind.

A step is the download of a unit, the making of a product for a day, or the deletion of the raw
files of a unit. The text depends on its inputs only. A line names the endings its step comes after,
and what the step hands to its function goes through ``params``. A held product stands there too, so
no rule can make it. One rule for each step would read the same, but Snakemake takes far longer
over many rules than over many steps of one rule.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from hydro_fetch.orchestration.space import Order
from hydro_fetch.orchestration.steps import ENDINGS, Step
from hydro_fetch.orchestration.work import Work, megabytes, requests_of
from hydro_fetch.product.canonical import canonical_json

__all__ = ["Workflow", "write_workflow"]

_HEAD = """rule all:
    input:
        [f"{endings}/{{name}}.json" for name in STEPS],
"""
_RULE = """rule {kind}:
    input:
        after=lambda wildcards: STEPS["{kind}-" + wildcards.name]["after"],
        waits=lambda wildcards: STEPS["{kind}-" + wildcards.name]["waits"],
    output:
        "{endings}/{kind}-{{name}}.json",
{local}    params:
        work=lambda wildcards: STEPS["{kind}-" + wildcards.name]["work"],
    threads: lambda wildcards: STEPS["{kind}-" + wildcards.name]["cores"]
    resources:
{counted}        tries_left=lambda wildcards, attempt: STEPS["{kind}-" + wildcards.name]["repeats"] + 1 - attempt,
    retries: {repeats}
    shell:
        "exec python -m hydro_fetch.orchestration.steps {kind} --ending {{output}}"
        " --after {{input.after}} --waits {{input.waits}} --work {{params.work:q}}"
        " --tries-left {{resources.tries_left}}"
"""


@dataclass(frozen=True)
class Workflow:
    """The workflow file and its steps in the order they stand there."""

    text: str
    steps: tuple[Step, ...]


def write_workflow(work: Work, order: Order) -> Workflow:
    """Write the workflow of ``work`` with the downloads in ``order``."""
    units = {unit.name: unit for unit in work.units}
    readers: dict[str, list[str]] = {name: [] for name in units}
    products = {task.name: task.product for task in work.tasks}
    steps: list[Step] = []
    lines: list[str] = []
    kinds: dict[str, int] = {}

    def add(
        kind: str,
        name: str,
        given: Mapping[str, Any],
        after: Sequence[str] = (),
        waits: Sequence[str] = (),
        **asked: int,
    ) -> str:
        step = f"{kind}-{name}"
        line = {
            "after": [f"{ENDINGS}/{other}.json" for other in after],
            "waits": [f"{ENDINGS}/{other}.json" for other in waits],
            "cores": 1,
            "repeats": 0,
            **asked,
            "work": canonical_json({"label": name, **given}),
        }
        kinds[kind] = max(kinds.get(kind, 0), line["repeats"])
        lines.append(f"    {step!r}: {line!r},\n")
        steps.append(Step(step, kind, name, (*after, *waits)))
        return step

    for name in order.units:
        unit = units[name]
        given = {
            "call": unit.fetch,
            "values": unit.values,
            "most_bytes": unit.size if unit.size is not None else unit.bound,
            "requests": unit.requests,
            "cores": unit.cores,
            "memory": unit.memory,
        }
        waits = [f"delete-{other}" for other in order.waits[name]]
        asked = {requests_of(unit.source): unit.requests, "cores": unit.cores, "mem_mb": megabytes(unit.memory)}
        add("fetch", name, given, waits=waits, repeats=unit.repeats, **asked)
    for task in work.tasks:
        given = {
            "call": task.make,
            "values": task.values,
            "target": task.product,
            "units": task.units,
            "products": [products[name] for name in task.needs] + [item.product for item in task.held],
            "held": [{"product": item.product, "record": item.record, "digest": item.digest} for item in task.held],
            "cores": task.cores,
            "memory": task.memory,
        }
        after = [*(f"fetch-{name}" for name in task.units), *(f"make-{name}" for name in task.needs)]
        asked = {"cores": task.cores, "mem_mb": megabytes(task.memory)}
        made = add("make", task.name, given, after, repeats=task.repeats, **asked)
        for name in task.units:
            readers[name].append(made)
    if not work.keep_raw:
        for name in order.units:
            given = {"call": units[name].delete, "values": units[name].values}
            add("delete", name, given, [f"fetch-{name}", *readers[name]])

    counted = {"make": ["mem_mb"], "delete": []}
    counted["fetch"] = ["mem_mb", *sorted({requests_of(unit.source) for unit in work.units})]
    rules = [_rule(kind, repeats, counted[kind]) for kind, repeats in kinds.items()]
    return Workflow(
        "\n".join(["STEPS = {\n" + "".join(lines) + "}\n", _HEAD.format(endings=ENDINGS), *rules]), tuple(steps)
    )


def _rule(kind: str, repeats: int, resources: Sequence[str]) -> str:
    look = f'lambda wildcards: STEPS["{kind}-" + wildcards.name].get'
    return _RULE.format(
        kind=kind,
        endings=ENDINGS,
        # Deleting takes no time worth a wait in the queue of a cluster.
        local="    localrule: True\n" if kind == "delete" else "",
        counted="".join(f'        {name}={look}("{name}", 0),\n' for name in resources),
        repeats=repeats,
    )
