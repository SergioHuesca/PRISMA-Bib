"""#496: one pass over a part, tested against a page-fetching function (seam d, synthetic data)."""

from __future__ import annotations

import pytest

from prismabib.capture.paging import EntryWithoutEidError, Part, read_pass

pytestmark = pytest.mark.unit

_PART_QUERY = '(TITLE-ABS-KEY("carbon")) AND PUBYEAR = 2020'


def _page(eids: list[str], total: int) -> dict[str, object]:
    entries: list[dict[str, str]] = [{"eid": e} for e in eids]
    return {"search-results": {"opensearch:totalResults": str(total), "entry": entries}}


class _Service:
    """A part of ``total`` records, ``2-s2.0-1``..; keeps every request it was sent."""

    def __init__(self, total: int, *, order: list[str] | None = None) -> None:
        self.total = total
        self.order = order or [f"2-s2.0-{n}" for n in range(1, total + 1)]
        self.calls: list[tuple[str, int, str | None]] = []

    def __call__(self, query: str, offset: int, sort: str | None) -> dict[str, object]:
        self.calls.append((query, offset, sort))
        return _page(self.order[offset : offset + 25], self.total)


def test_read_pass__reads_from_offset_zero_in_pages_of_25_to_the_total() -> None:
    service, seen = _Service(60), set[str]()
    read = read_pass(service, Part(_PART_QUERY, 60, "2020"), None, seen)
    assert [offset for _, offset, _ in service.calls] == [0, 25, 50]
    assert {query for query, _, _ in service.calls} == {_PART_QUERY}
    assert len(seen) == 60
    assert read == 60


def test_read_pass__stops_as_soon_as_the_part_is_complete() -> None:
    service = _Service(50)
    seen = {f"2-s2.0-{n}" for n in range(26, 51)}  # the records an earlier pass already holds
    read_pass(service, Part(_PART_QUERY, 50, "2020"), None, seen)
    assert [offset for _, offset, _ in service.calls] == [0]  # the first page completes the part


def test_read_pass__an_empty_page_ends_the_pass() -> None:
    service, seen = _Service(100), set[str]()
    service.order = service.order[:25]  # the service loses the rest of the part
    read = read_pass(service, Part(_PART_QUERY, 100, "2020"), None, seen)
    assert [offset for _, offset, _ in service.calls] == [0, 25]
    assert (len(seen), read) == (25, 25)


def test_read_pass__the_empty_result_placeholder_is_not_a_record() -> None:
    placeholder = {"search-results": {"entry": [{"error": "Result set was empty"}]}}
    seen = set[str]()
    read = read_pass(lambda *_: placeholder, Part(_PART_QUERY, 3, "2020"), None, seen)
    assert (len(seen), read) == (0, 0)


def test_read_pass__an_entry_without_an_eid_is_not_added_and_stops_the_call() -> None:
    page = _page(["2-s2.0-1"], 3)
    page["search-results"]["entry"].append({"dc:title": "no id"})  # type: ignore[index]
    seen = set[str]()
    with pytest.raises(EntryWithoutEidError, match="eid"):
        read_pass(lambda *_: page, Part(_PART_QUERY, 3, "2020"), None, seen)
    assert seen == set()  # the page is requested again on resume: none of it was kept


def test_read_pass__a_tie_repeated_across_a_page_boundary_is_counted_not_kept() -> None:
    order = (
        [f"2-s2.0-{n}" for n in range(1, 26)]
        + ["2-s2.0-25"]
        + [f"2-s2.0-{n}" for n in range(26, 50)]
    )
    service, seen = _Service(49, order=order), set[str]()
    read = read_pass(service, Part(_PART_QUERY, 49, "2020"), None, seen)
    assert len(seen) == 49
    assert read == 50  # one entry was read twice: a repeated entry, not a record


def test_read_pass__never_asks_past_start_plus_count_of_5000_and_passes_the_sort() -> None:
    service, seen = _Service(5000), set[str]()
    read_pass(service, Part(_PART_QUERY, 5000, "2020"), "+orig-load-date", seen)
    assert max(offset for _, offset, _ in service.calls) + 25 == 5000
    assert {sort for _, _, sort in service.calls} == {"+orig-load-date"}


def test_read_pass__calls_back_after_each_page_with_its_offset_and_page() -> None:
    service, seen, got = _Service(30), set[str](), []
    read_pass(
        service,
        Part(_PART_QUERY, 30, "2020"),
        None,
        seen,
        on_page=lambda offset, page: got.append(offset),
    )
    assert got == [0, 25]
