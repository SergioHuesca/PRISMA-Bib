"""#495: the year split of a STANDARD search, tested against a counting function (synthetic data)."""

from __future__ import annotations

import re

import pytest

from prismabib.capture.paging import MAX_PART, split_by_year
from prismabib.errors import ConfigError, ValidationError
from tests.paging_helpers import FakeCounter

pytestmark = pytest.mark.unit

_BASE = 'TITLE-ABS-KEY("carbon")'
_LAST = 2027


def _spread(years: range, each: int) -> dict[int, int]:
    return dict.fromkeys(years, each)


def test_split__small_query__is_one_part_with_one_request() -> None:
    count = FakeCounter({2020: 400, 2021: 500})
    plan = split_by_year(_BASE, count, last_year=_LAST)
    assert plan.total == 900
    assert [(p.query, p.total) for p in plan.parts] == [(f"({_BASE})", 900)]
    assert count.queries == [_BASE]


def test_split__empty_query__has_no_parts() -> None:
    plan = split_by_year(_BASE, FakeCounter({}), last_year=_LAST)
    assert (plan.total, plan.parts) == (0, ())


def test_split__spread_over_years__parts_hold_at_most_1000_and_cover_the_query() -> None:
    per_year = _spread(range(1990, 2025), 120)  # 4,200 records
    count = FakeCounter(per_year)
    plan = split_by_year(_BASE, count, last_year=_LAST)
    assert plan.total == 4200
    assert sum(p.total for p in plan.parts) == 4200
    assert all(p.total <= MAX_PART for p in plan.parts)
    assert all(p.query.startswith(f"({_BASE}) AND PUBYEAR ") for p in plan.parts)
    # The part queries are the ones the counter answered, so a part's total is a real count.
    assert {p.query for p in plan.parts} <= set(count.queries)
    assert not any("facets" in q.lower() for q in count.queries)


def test_split__records_before_and_after_the_years__are_covered_by_open_ended_parts() -> None:
    per_year = {1850: 30, **_spread(range(2000, 2010), 150), 2031: 20}
    plan = split_by_year(_BASE, FakeCounter(per_year), last_year=_LAST)
    assert sum(p.total for p in plan.parts) == sum(per_year.values())
    clauses = [p.query.removeprefix(f"({_BASE}) AND ") for p in plan.parts]
    assert "PUBYEAR < 1900" in clauses
    assert f"PUBYEAR > {_LAST}" in clauses


def test_split__one_year_above_1000__is_kept_as_one_part() -> None:
    per_year = {2018: 300, 2019: 3500, 2020: 300}
    plan = split_by_year(_BASE, FakeCounter(per_year), last_year=_LAST)
    single = [p for p in plan.parts if p.query.endswith("PUBYEAR = 2019")]
    assert [p.total for p in single] == [3500]


def test_split__one_year_above_5000__refuses_and_names_the_year() -> None:
    per_year = {2018: 300, 2019: 5001, 2020: 300}
    with pytest.raises(ConfigError, match="2019"):
        split_by_year(_BASE, FakeCounter(per_year), last_year=_LAST)


def test_split__parts_that_do_not_add_up__stop_and_name_the_parent() -> None:
    # Five records have no year: no year clause can reach them, the whole count includes them.
    with pytest.raises(ValidationError, match=re.escape(_BASE)) as caught:
        split_by_year(
            _BASE, FakeCounter(_spread(range(2000, 2010), 150), unyeared=5), last_year=_LAST
        )
    assert "1,505" in str(caught.value)


def test_split__a_lower_level_that_does_not_add_up__names_that_parent() -> None:
    per_year = _spread(range(2000, 2010), 150)
    # 2000-2003 really holds 600; the answer 700 makes its parent 1996-2011 (1,500) not add up.
    lies = {f"({_BASE}) AND PUBYEAR > 1995 AND PUBYEAR < 2004": 700}
    parent = f"({_BASE}) AND PUBYEAR > 1995 AND PUBYEAR < 2012"
    with pytest.raises(ValidationError) as caught:
        split_by_year(_BASE, FakeCounter(per_year, lies=lies), last_year=_LAST)
    assert parent in str(caught.value)


def _assert_covers(plan: object, per_year: dict[int, int]) -> None:
    parts = plan.parts  # type: ignore[attr-defined]
    assert sum(p.total for p in parts) == sum(per_year.values())
    # only a single year may hold more than 1,000 records, and then at most 5,000
    assert all(p.total <= MAX_PART or re.search(r"PUBYEAR = \d+$", p.query) for p in parts)
    assert all(p.total <= 5_000 for p in parts)


def test_split__an_open_ended_edge_above_1000__is_split_like_any_range() -> None:
    per_year = {**_spread(range(1800, 1900), 25), **_spread(range(2000, 2005), 100)}
    plan = split_by_year(_BASE, FakeCounter(per_year), last_year=_LAST)

    _assert_covers(plan, per_year)
    assert all(p.total <= MAX_PART for p in plan.parts)  # 2,500 before 1900 is not one part


def test_split__the_edge_after_the_last_year__is_split_too() -> None:
    per_year = {**_spread(range(2000, 2005), 100), **_spread(range(2030, 2080), 30)}
    plan = split_by_year(_BASE, FakeCounter(per_year), last_year=_LAST)

    _assert_covers(plan, per_year)
    assert all(p.total <= MAX_PART for p in plan.parts)


def test_split__a_single_year_in_an_edge__may_hold_up_to_5000_and_no_more() -> None:
    plan = split_by_year(_BASE, FakeCounter({1850: 3000, 2001: 50}), last_year=_LAST)
    assert [p.total for p in plan.parts if p.query.endswith("PUBYEAR = 1850")] == [3000]

    with pytest.raises(ConfigError, match="1850"):
        split_by_year(_BASE, FakeCounter({1850: 5001, 2001: 50}), last_year=_LAST)


def test_split__a_range_that_cannot_be_narrowed__says_range_not_year() -> None:
    with pytest.raises(ConfigError) as caught:
        split_by_year(_BASE, FakeCounter({0: 2000, 2001: 50}), last_year=_LAST)

    assert "range" in str(caught.value) and "a year cannot" not in str(caught.value)
