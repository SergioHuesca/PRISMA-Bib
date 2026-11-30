"""#497: repeat passes over a part, tested against a page-fetching function (synthetic data)."""

from __future__ import annotations

import pytest

from prismabib.capture.paging import MAX_PASSES, Part, PassResult, read_part

pytestmark = pytest.mark.unit

_QUERY = '(TITLE-ABS-KEY("carbon")) AND PUBYEAR = 2020'
_LOAD = "+orig-load-date"


def _eids(n: int) -> list[str]:
    return [f"2-s2.0-{k}" for k in range(1, n + 1)]


class _Service:
    """A part whose served window per sort order is given; keeps every request."""

    def __init__(self, total: int, served: dict[str | None, list[str]]) -> None:
        self.total, self.served = total, served
        self.calls: list[tuple[int, str | None]] = []

    def __call__(self, query: str, offset: int, sort: str | None) -> dict[str, object]:
        self.calls.append((offset, sort))
        entries: list[dict[str, str]] = [
            {"eid": e} for e in self.served[sort][offset : offset + 25]
        ]
        return {"search-results": {"entry": entries}}

    def sorts(self) -> list[str | None]:
        return [sort for offset, sort in self.calls if offset == 0]


def test_read_part__a_complete_first_pass__is_the_only_pass() -> None:
    service = _Service(30, {None: _eids(30), _LOAD: _eids(30)})
    seen = set[str]()
    passes = read_part(service, Part(_QUERY, 30, "2020"), seen)
    assert [p.number for p in passes] == [1]
    assert service.sorts() == [None]
    assert len(seen) == 30


def test_read_part__lost_records__are_recovered_by_the_union_over_alternating_sorts() -> None:
    everything = _eids(30)
    # Each order loses a different record (and serves a repeat in its place), as measured.
    service = _Service(
        30,
        {
            None: [*everything[:10], *everything[11:], everything[0]],
            _LOAD: [*everything[:20], *everything[21:], everything[0]],
        },
    )
    seen = set[str]()
    passes = read_part(service, Part(_QUERY, 30, "2020"), seen)
    assert service.sorts() == [None, _LOAD]
    assert [(p.number, p.sort, p.entries_read, p.new, p.distinct) for p in passes] == [
        (1, None, 30, 29, 29),
        (2, _LOAD, 25, 1, 30),
    ]
    assert [p.repeated for p in passes] == [1, 24]


def test_read_part__the_second_pass_stops_as_soon_as_the_part_is_complete() -> None:
    everything = _eids(60)
    service = _Service(
        60, {None: everything[:25] + everything[26:], _LOAD: [everything[25], *everything]}
    )
    seen = set[str]()
    read_part(service, Part(_QUERY, 60, "2020"), seen)
    # The second order has the lost record on its first page, so it reads that page and stops.
    assert service.calls[-1] == (0, _LOAD)


def test_read_part__a_part_that_stays_short__gets_exactly_five_passes_alternating() -> None:
    short = _eids(29)
    service = _Service(30, {None: short, _LOAD: short})
    seen = set[str]()
    passes = read_part(service, Part(_QUERY, 30, "2020"), seen)
    assert MAX_PASSES == 5
    assert service.sorts() == [None, _LOAD, None, _LOAD, None]
    assert [p.number for p in passes] == [1, 2, 3, 4, 5]
    assert len(seen) == 29


def test_read_part__the_pass_callback_gets_the_pass_number() -> None:
    service = _Service(30, {None: _eids(29), _LOAD: _eids(30)})
    got: list[tuple[int, int]] = []
    read_part(
        service, Part(_QUERY, 30, "2020"), set(), on_page=lambda n, off, _p: got.append((n, off))
    )
    assert got == [(1, 0), (1, 25), (2, 0), (2, 25)]


def test_read_part__an_already_complete_part__is_not_read() -> None:
    service = _Service(30, {None: _eids(30), _LOAD: _eids(30)})
    assert read_part(service, Part(_QUERY, 30, "2020"), set(_eids(30))) == []
    assert service.calls == []


def test_read_part__a_cut_pass_resumed_on_a_complete_part__is_reported_without_a_read() -> None:
    service = _Service(30, {None: _eids(30), _LOAD: _eids(30)})
    done: list[PassResult] = []
    passes = read_part(
        service, Part(_QUERY, 30, "2020"), set(_eids(30)), on_pass=done.append, resume=(2, 50)
    )
    assert service.calls == []
    assert passes == done == [PassResult(2, _LOAD, 0, 0, 30)]
