"""The model of a machine file, `machines/{machine-id}.yaml`, and of its settings for running."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Annotated, Any

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    WithJsonSchema,
    field_validator,
    model_validator,
)

from hydro_fetch.query import rules
from hydro_fetch.query.store_list import NAME_PATTERN, StoreName, named_keys

__all__ = [
    "BatchJob",
    "Job",
    "LargeJob",
    "Local",
    "MachineFile",
    "Modes",
    "Run",
    "Settings",
    "Share",
    "Slurm",
]

_MEGABYTES = {"MB": 1, "GB": 10**3, "TB": 10**6}
_SIZE = re.compile(r"([1-9][0-9]*) (MB|GB|TB)")
_TIME = re.compile(r"P(?:([1-9][0-9]*)D|T([1-9][0-9]*)H|T([1-9][0-9]*)M)")

# Pydantic refuses patterns that look ahead, so sizes, times and the image path keep their own check
# and state these patterns for the schema alone.
_SIZE_SCHEMA = r"^(?![\s\S]*\n)[1-9][0-9]* (MB|GB|TB)$"
_TIME_SCHEMA = r"^(?![\s\S]*\n)P([1-9][0-9]*D|T[1-9][0-9]*[HM])$"
_IMAGE_SCHEMA = r"^(?![\s\S]*[\u0000-\u001f\u007f])(/(?!\.{1,2}(/|$))[^/]+)+$"
_OUTPUTS_PATTERN = r"^(/[A-Za-z0-9._@+-]+)+$"
_SIZE_TEXT = "A whole number, a space and MB, GB or TB, in powers of 1000."
_TIME_TEXT = "An ISO 8601 duration in whole days, hours or minutes: P3D, PT8H, PT30M."


def _size(value: Any) -> int:
    match = _SIZE.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise ValueError("must be a whole number, a space and MB, GB or TB, such as '48 GB'")
    return int(match[1]) * _MEGABYTES[match[2]]


def _time(value: Any) -> int:
    match = _TIME.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise ValueError("must be whole days, hours or minutes, such as 'P3D', 'PT8H' or 'PT30M'")
    return sum(int(number or 0) * minutes for number, minutes in zip(match.groups(), (1440, 60, 1), strict=True))


def _image(value: Any) -> str:
    if (
        not isinstance(value, str)
        or not value.startswith("/")
        or value.endswith("/")
        or "//" in value
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
        or any(part in (".", "..") for part in value.split("/"))
    ):
        raise ValueError("must be an absolute path with no '.', '..' or control character, and no slash at the end")
    return value


def _root(value: Any) -> str:
    if not isinstance(value, str) or not value.startswith("/"):
        raise ValueError("the root must be an absolute path")
    return value


Megabytes = Annotated[int, BeforeValidator(_size), WithJsonSchema({"type": "string", "pattern": _SIZE_SCHEMA})]
Minutes = Annotated[int, BeforeValidator(_time), WithJsonSchema({"type": "string", "pattern": _TIME_SCHEMA})]
Count = Annotated[int, Field(ge=1, strict=True)]
Image = Annotated[str, BeforeValidator(_image), WithJsonSchema({"type": "string", "pattern": _IMAGE_SCHEMA})]
Root = Annotated[str, BeforeValidator(_root), WithJsonSchema({"type": "string", "pattern": "^/"})]


def _no_null(schema: dict[str, Any]) -> None:
    """A field may be left out and may not be empty, so the schema offers no null.

    The description of a model is one text, without the line breaks of its docstring.
    """
    if "description" in schema:
        schema["description"] = " ".join(schema["description"].split())
    for field in schema.get("properties", {}).values():
        if field.get("default", ...) is None:
            del field["default"]
        choices = [item for item in field.get("anyOf", ()) if item != {"type": "null"}]
        if len(choices) == 1:
            del field["anyOf"]
            field.update(choices[0])


class _Part(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, json_schema_extra=_no_null)

    @field_validator("*", mode="before")
    @classmethod
    def _stated(cls, value: Any) -> Any:
        if value is None:
            raise ValueError("must have a value or be left out")
        return value


class Share(_Part):
    """The part of the job's memory kept for the main process. It also keeps one core. The steps share the rest."""

    memory: Megabytes = Field(description=_SIZE_TEXT)


class Job(_Part):
    """The time and the memory of one cluster job."""

    time: Minutes = Field(description=_TIME_TEXT)
    memory: Megabytes = Field(description=_SIZE_TEXT)


class Local(_Part):
    """All steps on this machine: what they may use together."""

    cores: Count = Field(description="The most cores the steps use together.")
    memory: Megabytes = Field(description=_SIZE_TEXT)


class BatchJob(_Part):
    """One cluster job for each step."""

    simultaneous_jobs: Count | None = Field(
        default=None,
        description="The most step jobs queued or running at once. The job of the main process is not counted. "
        "Left out, there is no limit.",
    )
    main_process: Job = Field(description="The small job that sends the others.")


class LargeJob(Job):
    """One large cluster job that holds the main process and all steps: what the whole job asks for."""

    cores: Count = Field(description="Cores of the whole job.")
    main_process: Share = Field(
        description="The part of the job's memory kept for the main process. It also keeps one core. The steps share "
        "the rest."
    )


class Modes(_Part):
    """The modes this machine supports, each with its own settings. A mode without an entry is refused."""

    model_config = ConfigDict(json_schema_extra=lambda schema: (_no_null(schema), schema.update(minProperties=1)))

    local: Local | None = Field(default=None, description="All steps on this machine: what they may use together.")
    batch_job: BatchJob | None = Field(default=None, description="One cluster job for each step.")
    large_job: LargeJob | None = Field(
        default=None,
        alias="1_job_many_srun_tasks",
        description="One large cluster job that holds the main process and all steps: what the whole job asks for.",
    )

    @model_validator(mode="wrap")
    @classmethod
    def _run_rules(cls, raw: Any, handler: Callable[[Any], Any]) -> Any:
        return rules.validated("Modes", raw, handler)


class Run(_Part):
    """The settings of a run on this machine.

    None of them changes a value of a product. A machine without them runs nothing.
    """

    modes: Modes = Field(
        description="The modes this machine supports, each with its own settings. A mode without an entry is refused."
    )
    raw_limit: Megabytes | None = Field(
        default=None,
        description="The most bytes of raw files a run may have on disk at any moment, unfinished files and the "
        "replies of a look-up included. Left out, there is no limit.",
    )
    requests_per_source: dict[str, Count] | None = Field(
        default=None,
        description="The most requests all steps of a run together may have open to one source. `default` holds for "
        "every source without an entry of its own; every other key is the name of a source. Left out, there is no "
        "limit.",
        json_schema_extra={"required": ["default"], "propertyNames": {"pattern": NAME_PATTERN}},
    )
    image: Image | None = Field(
        default=None,
        description="Absolute path of the image file every step runs in, without `.` or `..` as a part. The schema "
        "judges the text alone; a run looks whether it is a file. Required for the cluster modes.",
    )
    step: Job | None = Field(
        default=None,
        description="The time the job of a step asks for, and the most memory a step may ask for. Each step states "
        "its own need. Required for the cluster modes.",
    )


class Slurm(_Part):
    """Present when this machine is a Slurm cluster: the account and the partition a job submits under."""

    account: str = Field(min_length=1, description="The Slurm account a job on this machine is charged to.")
    partition: str = Field(min_length=1, description="The Slurm partition a job on this machine is submitted to.")


class Settings(_Part):
    """The part of a machine file that says how to run there."""

    run: Run
    slurm: Slurm | None = None

    @property
    def raw_bytes(self) -> int | None:
        """The limit on raw files on disk, in bytes, or None where the machine states none."""
        return None if self.run.raw_limit is None else self.run.raw_limit * 10**6


def _machine_schema(schema: dict[str, Any]) -> None:
    _no_null(schema)
    cluster = {"anyOf": [{"required": ["batch_job"]}, {"required": ["1_job_many_srun_tasks"]}]}
    schema["if"] = {
        "required": ["run"],
        "properties": {"run": {"required": ["modes"], "properties": {"modes": cluster}}},
    }
    schema["then"] = {"required": ["slurm"], "properties": {"run": {"required": ["image", "step"]}}}


class MachineFile(_Part):
    """Every machine-specific value of one machine, tracked. Never a secret."""

    model_config = ConfigDict(title="machines/{machine-id}.yaml: one machine", json_schema_extra=_machine_schema)

    description: str = Field(min_length=1, description="Which machine this is, well enough to recognise it.")
    outputs_root: Annotated[str, StringConstraints(pattern=_OUTPUTS_PATTERN)] = Field(
        description="Absolute directory every run on this machine writes under, outside any git checkout. Written on "
        "one line, because scripts read it before a YAML reader exists."
    )
    stores: dict[StoreName, Root] = Field(
        description="Store name to that store's own absolute root. A name means the same store in every project.",
        json_schema_extra=named_keys,
    )
    slurm: Slurm | None = Field(
        default=None,
        description="Present when this machine is a Slurm cluster: the account and the partition a job submits under.",
    )
    run: Run | None = Field(
        default=None,
        description="The settings of a run on this machine. None of them changes a value of a product. A machine without "
        "them runs nothing.",
    )

    @field_validator("run")
    @classmethod
    def _source_names(cls, value: Run | None) -> Run | None:
        requests = value.requests_per_source if value is not None else None
        faulty = sorted(name for name in requests or () if not re.fullmatch(NAME_PATTERN, name))
        if faulty:
            raise ValueError(f"each source name must be a plain lower-case word: {', '.join(map(repr, faulty))}")
        return value

    @model_validator(mode="wrap")
    @classmethod
    def _run_rules(cls, raw: Any, handler: Callable[[Any], Any]) -> Any:
        return rules.validated("machine", raw, handler)
