"""Synthetic counting for the year split of a STANDARD search (#495): records per year."""

from __future__ import annotations

import re
from collections.abc import Mapping

_OPEN = 10**6


def years_in(query: str) -> tuple[int, int]:
    """The closed year range a query's last clause selects; a query with no clause selects all."""
    if (m := re.search(r"PUBYEAR = (\d+)$", query)) is not None:
        return int(m[1]), int(m[1])
    if (m := re.search(r"PUBYEAR > (\d+) AND PUBYEAR < (\d+)$", query)) is not None:
        return int(m[1]) + 1, int(m[2]) - 1
    if (m := re.search(r"PUBYEAR < (\d+)$", query)) is not None:
        return -_OPEN, int(m[1]) - 1
    if (m := re.search(r"PUBYEAR > (\d+)$", query)) is not None:
        return int(m[1]) + 1, _OPEN
    return -_OPEN, _OPEN


class FakeCounter:
    """Answers a count request from records per year; keeps every query it was asked."""

    def __init__(
        self,
        per_year: Mapping[int, int],
        *,
        unyeared: int = 0,
        lies: Mapping[str, int] | None = None,
    ) -> None:
        self.per_year = per_year
        self.unyeared = unyeared
        self.lies = lies or {}
        self.queries: list[str] = []

    def __call__(self, query: str) -> int:
        self.queries.append(query)
        if query in self.lies:
            return self.lies[query]
        first, last = years_in(query)
        total = sum(n for year, n in self.per_year.items() if first <= year <= last)
        return total + (self.unyeared if (first, last) == (-_OPEN, _OPEN) else 0)
