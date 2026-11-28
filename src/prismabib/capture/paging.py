"""#495: split a STANDARD search into year parts of at most 1,000 records, by counting requests.

The ``facets`` option is refused for the key (spec #490, Decision 6), so the ranges are found by
bisecting years and asking for each part's total. Every split is checked: the parts of a parent
must add up to it, or the search stops (nothing sealed) and the error names the parent.

A part is the base query in parentheses and a year clause. The one exception is a whole query of
at most 1,000 records, which is one part with no clause (it needs no split).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from prismabib.errors import ConfigError, ValidationError

#: Most records a range of several years may hold; a single year may hold up to MAX_YEAR.
MAX_PART = 1_000
#: Most records one year may hold: Scopus reads at most 5,000 records of a query (start + count).
MAX_YEAR = 5_000
#: Years before this one are one open-ended part (``PUBYEAR < 1900``).
FIRST_YEAR = 1900

#: Returns the total number of records a query matches (one counting request).
Counter = Callable[[str], int]


@dataclass(frozen=True, slots=True)
class Part:
    """One part of a split query: the query to read and the total it reported."""

    query: str
    total: int
    label: str  # the year clause, or "all years" for a query that needed no split


@dataclass(frozen=True, slots=True)
class SplitPlan:
    """The whole query's total and the parts that together hold it."""

    total: int
    parts: tuple[Part, ...]


def _clause(first: int | None, last: int | None) -> str:
    """The year clause of the closed range ``first..last``; ``None`` leaves that side open."""
    if first is None:
        return f"PUBYEAR < {last}"
    if last is None:
        return f"PUBYEAR > {first}"
    if first == last:
        return f"PUBYEAR = {first}"
    return f"PUBYEAR > {first - 1} AND PUBYEAR < {last + 1}"


class _Splitter:
    """Counts and splits one base query; the recursion holds the counting function."""

    def __init__(self, base: str, count: Counter) -> None:
        self.base = base
        self.count = count

    def query(self, first: int | None, last: int | None) -> str:
        return f"({self.base}) AND {_clause(first, last)}"

    def check_sum(self, parent: str, total: int, children: list[Part]) -> None:
        got = sum(part.total for part in children)
        if got != total:
            raise ValidationError(
                f"The parts of the query {parent!r} add up to {got:,} records, not the {total:,} "
                "it reports. The search is stopped and nothing is sealed."
            )

    def counted(self, first: int | None, last: int | None) -> Part:
        query = self.query(first, last)
        return Part(query, self.count(query), _clause(first, last))

    def refuse_year(self, label: str, total: int) -> ConfigError:
        return ConfigError(
            f"{label} holds {total:,} records, more than the {MAX_YEAR:,} one part can read, "
            "and a year cannot be split further. Narrow the query."
        )

    def bisect(self, first: int, last: int, part: Part) -> list[Part]:
        """The parts of the closed year range ``first..last``, whose own count is ``part``."""
        if part.total <= MAX_PART or part.total == 0:
            return [part]
        if first == last:
            if part.total > MAX_YEAR:
                raise self.refuse_year(f"The year {first}", part.total)
            return [part]
        middle = (first + last) // 2
        left, right = self.counted(first, middle), self.counted(middle + 1, last)
        self.check_sum(part.query, part.total, [left, right])
        return [*self.bisect(first, middle, left), *self.bisect(middle + 1, last, right)]


def split_by_year(
    base: str, count: Counter, *, last_year: int, first_year: int = FIRST_YEAR
) -> SplitPlan:
    """Split ``base`` into parts of at most 1,000 records (a single year: up to 5,000).

    Args:
        base: The query to read, as the project built it.
        count: Returns the total of a query; the only way records are counted.
        last_year: The latest year worth splitting (later years are one open-ended part).
        first_year: The earliest year worth splitting (earlier years are one open-ended part).

    Returns:
        The total of ``base`` and its parts, which add up to it.

    Raises:
        ConfigError: If one year (or an open-ended edge) holds more than 5,000 records.
        ValidationError: If the parts of any parent do not add up to it.
    """
    total = count(base)
    if total <= MAX_PART:
        return SplitPlan(total, (Part(f"({base})", total, "all years"),) if total else ())
    splitter = _Splitter(base, count)
    low = splitter.counted(None, first_year)
    middle = splitter.counted(first_year, last_year)
    high = splitter.counted(last_year, None)
    splitter.check_sum(base, total, [low, middle, high])
    parts: list[Part] = []
    for edge, label in ((low, f"Before {first_year}"), (high, f"After {last_year}")):
        if edge.total > MAX_YEAR:
            raise splitter.refuse_year(label, edge.total)
    parts.extend([low, *splitter.bisect(first_year, last_year, middle), high])
    return SplitPlan(total, tuple(parts))
