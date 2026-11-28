"""#498: continue a pass that was cut short, and give a part 5 more passes (synthetic data)."""

from __future__ import annotations

import pytest

from prismabib.capture.paging import MAX_PASSES, Part, PassResult, read_part

pytestmark = pytest.mark.unit

_QUERY = '(TITLE-ABS-KEY("carbon")) AND PUBYEAR = 2020'
_LOAD = "+orig-load-date"
_PART = Part(_QUERY, 100, "2020")


class _Lossy:
    """A part of 100 records of which the last one is never served; keeps every request."""

    def __init__(self) -> None:
        self.calls: list[tuple[int, str | None]] = []

    def __call__(self, query: str, offset: int, sort: str | None) -> dict[str, object]:
        self.calls.append((offset, sort))
        eids = [f"2-s2.0-{k}" for k in range(99)]
        return {"search-results": {"entry": [{"eid": e} for e in eids[offset : offset + 25]]}}


def test_read_part__a_cut_pass__continues_at_its_offset_and_is_not_one_of_the_five() -> None:
    service, seen, done = _Lossy(), {f"2-s2.0-{k}" for k in range(50)}, list[PassResult]()
    results = read_part(service, _PART, seen, resume=(2, 50), on_pass=done.append)
    assert service.calls[:2] == [(50, _LOAD), (75, _LOAD)]  # same sort, next unread offset
    assert [r.number for r in results] == list(range(2, 2 + MAX_PASSES + 1))
    assert done == results


def test_read_part__a_new_call__gives_five_more_passes_from_the_next_number() -> None:
    service = _Lossy()
    results = read_part(service, _PART, set(), resume=(6, 0))
    assert [r.number for r in results] == [6, 7, 8, 9, 10]
    assert service.calls[0] == (0, _LOAD)  # pass 6 is an even pass
