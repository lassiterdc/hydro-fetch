"""The identity map of a transform: one disposition for every field the profile declares.

Deleting a field is not a disposition. Physical and extension fields are ruled by what the class
of the new artifact declares, so a new class or class field is a profile entry alone. A core field
needs its own rule here.
"""

from __future__ import annotations

from collections.abc import Collection
from enum import StrEnum

from hydro_fetch.product.profile import Profile, load_profile

__all__ = ["Disposition", "TransformError", "identity_map"]


class Disposition(StrEnum):
    """What a transform does with one field."""

    CARRY = "carry"  # the parents' value stands
    UPDATE = "update"  # the new artifact states its own value
    SUPERSEDE = "supersede"  # the field stops applying; the parents' records keep their values


CORE_RULES = {
    "conforms_to": Disposition.UPDATE,
    "source_list": Disposition.UPDATE,
    "step_list": Disposition.UPDATE,
    "requested_span": Disposition.UPDATE,
    "retrieved_span": Disposition.UPDATE,
    "chain_complete": Disposition.UPDATE,
    "code_identity": Disposition.UPDATE,
    "config_identity": Disposition.UPDATE,
    "value_versions": Disposition.UPDATE,
    "source_files": Disposition.UPDATE,
    "lost_days": Disposition.UPDATE,
    "product_class": Disposition.UPDATE,
}


class TransformError(ValueError):
    """A field has no rule, or the map was asked about an undeclared class or field."""


def identity_map(
    class_name: str,
    stated: Collection[str] = (),
    *,
    profile: Profile | None = None,
) -> dict[str, Disposition]:
    """Return the disposition of every profile field for a new artifact of class `class_name`.

    `stated` names the physical and extension fields the new artifact declares itself.
    """
    profile = profile or load_profile()
    if class_name not in profile.classes:
        raise TransformError(f"class {class_name!r} is not declared in the profile")
    unknown = sorted(set(stated) - set(profile.fields))
    if unknown:
        raise TransformError(f"undeclared field(s) {', '.join(unknown)}")
    entry = profile.classes[class_name]

    out: dict[str, Disposition] = {}
    for name, declared in profile.fields.items():
        if declared.group == "core":
            if name not in CORE_RULES:
                raise TransformError(f"no identity rule covers the field {name!r}")
            out[name] = CORE_RULES[name]
        elif declared.group == "volatile":
            out[name] = Disposition.UPDATE
        else:
            applies = (
                entry.physical[name] != "not_applicable"
                if declared.group == "physical"
                else name in entry.extension_fields
            )
            if not applies:
                out[name] = Disposition.SUPERSEDE
            elif not declared.carried or name in stated:
                # A field the profile forbids carrying is never taken from a parent.
                out[name] = Disposition.UPDATE
            else:
                out[name] = Disposition.CARRY
    return out
