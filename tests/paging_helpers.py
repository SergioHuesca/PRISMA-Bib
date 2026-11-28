"""Synthetic counting for the year split of a STANDARD search (#495): records per year."""

from __future__ import annotations

import re
from collections.abc import Mapping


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
        if (m := re.search(r"PUBYEAR = (\d+)$", query)) is not None:
            return self._years(int(m[1]), int(m[1]))
        if (m := re.search(r"PUBYEAR > (\d+) AND PUBYEAR < (\d+)$", query)) is not None:
            return self._years(int(m[1]) + 1, int(m[2]) - 1)
        if (m := re.search(r"PUBYEAR < (\d+)$", query)) is not None:
            return self._years(-(10**6), int(m[1]) - 1)
        if (m := re.search(r"PUBYEAR > (\d+)$", query)) is not None:
            return self._years(int(m[1]) + 1, 10**6)
        return sum(self.per_year.values()) + self.unyeared

    def _years(self, first: int, last: int) -> int:
        return sum(n for year, n in self.per_year.items() if first <= year <= last)
