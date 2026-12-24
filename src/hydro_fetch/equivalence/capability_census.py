"""Compare the declared capabilities with the items, in both directions."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from hydro_fetch.equivalence.corpus_record import Void
from hydro_fetch.markers import promotable


@dataclass(frozen=True)
class RejectedArms:
    """A capability and the item keys of its other legacy versions. There may be none."""

    capability: str
    keys: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.keys, tuple):
            raise ValueError("keys must be a tuple of item keys")


@dataclass(frozen=True)
class Census:
    unclaimed: tuple[str, ...]
    empty: tuple[str, ...]
    read: int


@promotable("equivalence")
def census(
    keys: Iterable[str], declarations: Mapping[str, Iterable[str]], verdicts: Mapping[str, str]
) -> Census | Void:
    """Keys nothing claims that have no verdict, and capabilities that claim no existing item."""
    if not declarations:
        return Void("no capability is declared, so the census shows nothing")
    keys = list(keys)
    known = set(keys)
    claimed = {name: set(claims) for name, claims in declarations.items()}
    every = set().union(*claimed.values())
    return Census(
        unclaimed=tuple(k for k in keys if k not in every and k not in verdicts),
        empty=tuple(sorted(name for name, claims in claimed.items() if not claims & known)),
        read=len(keys),
    )
