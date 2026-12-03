from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from .parse import PointKey, read_points


@dataclass(frozen=True)
class Change:
    series: str
    at: str
    field: str
    before: str | None
    after: str | None

    @property
    def kind(self) -> str:
        if self.before is None:
            return "added"
        if self.after is None:
            return "removed"
        return "changed"


def _same(a: str, b: str) -> bool:
    try:
        return Decimal(a) == Decimal(b)
    except InvalidOperation:
        return a == b


def diff_bodies(before: bytes, after: bytes) -> list[Change]:
    """Values that differ between two responses to the same query.

    A value counts as changed only if its number differs (45.10 and 45.1 are
    the same). A value present in one response and missing from the other is
    reported as added or removed, never filled in.
    """
    old = read_points(before)
    new = read_points(after)
    changes = []
    for key in sorted(set(old) | set(new), key=lambda k: (k.series, k.at, k.field)):
        a, b = old.get(key), new.get(key)
        if a is not None and b is not None and _same(a, b):
            continue
        changes.append(Change(key.series, key.at, key.field, a, b))
    return changes


__all__ = ["Change", "PointKey", "diff_bodies"]
