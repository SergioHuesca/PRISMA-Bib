"""#495: split a STANDARD search into year parts of at most 1,000 records, by counting requests.

The ``facets`` option is refused for the key (spec #490, Decision 6), so the ranges are found by
bisecting years and asking for each part's total. Every split is checked: the parts of a parent
must add up to it, or the search stops (nothing sealed) and the error names the parent.

A part is the base query in parentheses and a year clause. The one exception is a whole query of
at most 1,000 records, which is one part with no clause (it needs no split). The two open-ended
edges (``PUBYEAR < 1900`` and ``PUBYEAR > last year``) are split like any range: closed windows of
widening size are peeled off the open end, and the open remainder is counted again.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from prismabib.errors import ConfigError, ValidationError
from prismabib.sources.scopus import ScopusClient

#: Most records a range of several years may hold; a single year may hold up to MAX_YEAR.
MAX_PART = 1_000
#: Most records one year may hold: Scopus reads at most 5,000 records of a query (start + count).
MAX_YEAR = 5_000
#: Years before this one are an open-ended part (``PUBYEAR < 1900``), split if it holds over 1,000.
FIRST_YEAR = 1900
#: The first window peeled off an open end spans this many years; each next one doubles.
EDGE_WINDOW = 8
#: The years an open end can reach; beyond them a range that is still too big cannot be split.
EARLIEST_YEAR, LATEST_YEAR = 1, 9999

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

    def refuse_range(self, label: str, total: int) -> ConfigError:
        return ConfigError(
            f"{label} holds {total:,} records, more than the {MAX_PART:,} one part can hold, "
            "and the range cannot be narrowed further. Narrow the query."
        )

    def edge(self, bound: int, part: Part, *, before: bool) -> list[Part]:
        """The parts of an open-ended edge: ``PUBYEAR < bound`` (``before``) or ``PUBYEAR > bound``.

        While the open part holds over 1,000 records, a closed window next to ``bound`` is counted
        and split like any range, and the part left open beyond it is counted again.
        """
        parts: list[Part] = []
        width = EDGE_WINDOW
        while part.total > MAX_PART:
            if (bound <= EARLIEST_YEAR) if before else (bound >= LATEST_YEAR):
                raise self.refuse_range(part.label, part.total)
            if before:
                first, last = max(bound - width, EARLIEST_YEAR), bound - 1
                window, rest = self.counted(first, last), self.counted(None, first)
                bound = first
            else:
                first, last = bound + 1, min(bound + width, LATEST_YEAR)
                window, rest = self.counted(first, last), self.counted(last, None)
                bound = last
            self.check_sum(part.query, part.total, [window, rest])
            parts += self.bisect(first, last, window)
            part, width = rest, width * 2
        return [*parts, part]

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
        last_year: The latest year worth splitting (later years are an open-ended part).
        first_year: The earliest year worth splitting (earlier years are an open-ended part).

    Returns:
        The total of ``base`` and its parts, which add up to it.

    Raises:
        ConfigError: If one year holds more than 5,000 records, or an open-ended edge cannot be
            narrowed to parts of at most 1,000.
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
    parts = [
        *splitter.edge(first_year, low, before=True),
        *splitter.bisect(first_year, last_year, middle),
        *splitter.edge(last_year, high, before=False),
    ]
    return SplitPlan(total, tuple(parts))


#: Returns one page of a part: ``(part query, offset, sort)``; ``sort`` is ``None`` for the default order.
Fetch = Callable[[str, int, "str | None"], dict[str, Any]]

#: Records on one page of a STANDARD search.
PAGE_SIZE = ScopusClient.PAGE_SIZE
#: Scopus refuses a request whose ``start`` plus ``count`` exceeds this.
MAX_START_PLUS_COUNT = ScopusClient.MAX_START_PLUS_COUNT


class EntryWithoutEidError(ValidationError):
    """A page holds an entry with no ``eid``; none of that page is kept and the call stops."""

    def __init__(self, message: str, *, query: str, offset: int, entries: int) -> None:
        super().__init__(message)
        self.query, self.offset, self.entries = query, offset, entries


def page_entries(page: dict[str, Any]) -> list[dict[str, Any]]:
    """The records of a page; the empty-result placeholder (an entry with ``error``) is none."""
    results = page.get("search-results")
    entries = results.get("entry", []) if isinstance(results, dict) else []
    entries = entries if isinstance(entries, list) else [entries]
    return [e for e in entries if isinstance(e, dict) and "error" not in e]


def read_pass(
    fetch: Fetch,
    part: Part,
    sort: str | None,
    seen: set[str],
    *,
    on_page: Callable[[int, dict[str, Any]], None] | None = None,
    start: int = 0,
) -> int:
    """Read ``part`` once from offset ``start``, in one sort order, adding each record's EID to ``seen``.

    The pass ends at the part's total, at an empty page, or as soon as ``seen`` holds the
    part's total. ``on_page`` is called with each page's offset and page after its EIDs are kept.

    Returns:
        The entries read, repeated ones included; minus the new EIDs, that is the repeated entries.

    Raises:
        EntryWithoutEidError: If a page holds an entry with no ``eid``; nothing of it is added.
    """
    read, offset = 0, start
    while offset < part.total and offset + PAGE_SIZE <= MAX_START_PLUS_COUNT:
        page = fetch(part.query, offset, sort)
        entries = page_entries(page)
        if not entries:
            break
        if any(not isinstance(e.get("eid"), str) for e in entries):
            raise EntryWithoutEidError(
                f"A page of {part.query!r} at offset {offset} holds an entry with no eid; it was "
                "not kept and the search stops. Search again to request that page again.",
                query=part.query,
                offset=offset,
                entries=len(entries),
            )
        seen.update(e["eid"] for e in entries)
        read += len(entries)
        if on_page is not None:
            on_page(offset, page)
        if len(seen) >= part.total:
            break
        offset += PAGE_SIZE
    return read


#: Most passes one part gets in one call; fixed, not configurable (spec #490, Decision 8).
MAX_PASSES = 5
#: The sort of each pass in turn: the default order, then the load-date order, alternating.
PASS_SORTS: tuple[str | None, ...] = (None, "+orig-load-date")


@dataclass(frozen=True, slots=True)
class PassResult:
    """One pass over a part: its number (from 1), sort, entries read, new EIDs, distinct so far."""

    number: int
    sort: str | None
    entries_read: int
    new: int
    distinct: int

    @property
    def repeated(self) -> int:
        """Entries of this pass whose EID was already held (repeated entries, never duplicates)."""
        return self.entries_read - self.new


def read_part(
    fetch: Fetch,
    part: Part,
    seen: set[str],
    *,
    on_page: Callable[[int, int, dict[str, Any]], None] | None = None,
    on_pass: Callable[[PassResult], None] | None = None,
    resume: tuple[int, int] = (1, 0),
) -> list[PassResult]:
    """Read ``part`` in up to :data:`MAX_PASSES` passes until ``seen`` holds its total.

    ``seen`` is the union over the passes (it may start non-empty). ``on_page`` is called with
    the pass number, the page's offset and the page; ``on_pass`` with each finished pass. A part
    that is already complete is not read.

    ``resume`` is ``(number, offset)`` of the first pass to read. A non-zero offset is a pass that
    an earlier call cut short: it continues there, in its own sort order, and does not count among
    the :data:`MAX_PASSES` passes of this call (#498). If ``seen`` already holds the total then,
    that pass is reported once, with no entries read, and nothing is fetched.
    """
    first, offset = resume
    results: list[PassResult] = []
    for number in range(first, first + MAX_PASSES + (offset > 0)):
        complete = len(seen) >= part.total
        if complete and offset == 0:
            break
        sort, before = PASS_SORTS[(number - 1) % len(PASS_SORTS)], len(seen)
        hook = None if on_page is None else functools.partial(on_page, number)
        # A cut pass whose last kept page completed the part is still reported, with nothing to read.
        read = 0 if complete else read_pass(fetch, part, sort, seen, on_page=hook, start=offset)
        offset = 0
        results.append(PassResult(number, sort, read, len(seen) - before, len(seen)))
        if on_pass is not None:
            on_pass(results[-1])
    return results
