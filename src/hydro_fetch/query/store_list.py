"""The model of the store list, `stores.yaml`: the external stores a project reads."""

from __future__ import annotations

import re
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, WithJsonSchema

__all__ = ["NAME_PATTERN", "STORE_CLASSES", "StoreList", "StoreName", "named_keys"]

NAME_PATTERN = r"^[a-z][a-z0-9_]*$"
STORE_CLASSES = ("raw-retrieval", "derived")


def _store_name(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(NAME_PATTERN, value):
        raise ValueError("each store name must be a plain lower-case word")
    return value


def _store_class(value: Any) -> str:
    if not isinstance(value, str) or value not in STORE_CLASSES:
        raise ValueError(f"the store class must be one of {', '.join(STORE_CLASSES)}")
    return value


StoreName = Annotated[str, BeforeValidator(_store_name), WithJsonSchema({"type": "string", "pattern": NAME_PATTERN})]
StoreClass = Annotated[str, BeforeValidator(_store_class), WithJsonSchema({"enum": list(STORE_CLASSES)})]


def named_keys(schema: dict[str, Any]) -> None:
    """State the form of the names beside the form of the values: every name has to have it."""
    pattern, value = schema.pop("patternProperties").popitem()
    schema.update(additionalProperties=value, propertyNames={"pattern": pattern})


class StoreList(BaseModel):
    """The store list of a project."""

    model_config = ConfigDict(
        extra="forbid",
        title="stores.yaml: the external stores a project reads",
        json_schema_extra={
            "description": "Maps store name to store class. It holds no path: each store's root is in "
            "machines/{machine-id}.yaml under the same name."
        },
    )

    stores: dict[StoreName, StoreClass] = Field(
        min_length=1,
        json_schema_extra=named_keys,
        description="Each store of the project, mapped to its class: raw-retrieval or derived.",
    )
