"""What the size-check screen decides, without widgets (GUI spec #312, ticket #328)."""

from __future__ import annotations

from datetime import datetime, tzinfo
from typing import Final, Literal

from prismabib.capture.search_plan import MEASURED_SIZE
from prismabib.sizecheck import NOT_REPORTED, OpenAlexSizeCheck, ScopusSizeCheck

WARN_ABOVE: Final = 2_000
BLOCK_ABOVE: Final = 10_000

Verdict = Literal["ok", "warn", "block"]

WARN_TEXT: Final = (
    "This search matches a lot of Records. Screening them all takes a long time: "
    "narrow the query, or confirm below that you want to continue."
)
BLOCK_TEXT: Final = (
    "This search matches too many Records to continue. A very large set would slow the "
    "Screener: narrow the query (more specific terms, a shorter year range) and check again."
)


def verdict(count: int) -> Verdict:
    """2,000 and fewer pass, up to 10,000 warn and need a confirm, above 10,000 stop."""
    return "block" if count > BLOCK_ABOVE else "warn" if count > WARN_ABOVE else "ok"


def local_reset(moment: datetime, tz: tzinfo | None = None) -> str:
    """A UTC instant as local time (``tz`` for tests, else this machine's zone)."""
    return moment.astimezone(tz).strftime("%Y-%m-%d %H:%M %Z").strip()


def _allowance(value: int | str, what: str) -> str:
    return f"{what}: not reported by the service." if value == NOT_REPORTED else f"{what}: {value}"


STANDARD_FIGURE_NOTE: Final = (
    "In a STANDARD search this figure leaves out the counting requests and the repeat passes, "
    "so the search sends more requests than this."
)


def beyond_text(total: int | None) -> str:
    """The mark for a STANDARD total above the measured size; empty otherwise."""
    if total is None or total <= MEASURED_SIZE:
        return ""
    return f"This search is beyond the measured size of {MEASURED_SIZE:,} records; it still runs."


def scopus_lines(result: ScopusSizeCheck, *, standard: bool = False) -> list[str]:
    """The Scopus numbers, plus a sentence before any capture when the quota would run out."""
    lines = [
        f"Records: {result.record_count:,}",
        f"Quota cost: {result.quota_cost:,} requests",
        _allowance(result.weekly_remaining, "Remaining weekly allowance"),
    ]
    if standard:
        lines += [STANDARD_FIGURE_NOTE, beyond_text(result.record_count)]
    left = result.weekly_remaining
    if isinstance(left, int) and result.quota_cost > left:
        needs = "needs at least" if standard else "needs"
        lines.append(
            f"**The weekly quota would be exceeded:** this capture {needs} "
            f"{result.quota_cost:,} requests and {left:,} remain. "
            "Narrow the query or wait for the reset."
        )
    return [line for line in lines if line]


def openalex_lines(result: OpenAlexSizeCheck, tz: tzinfo | None = None) -> list[str]:
    """The OpenAlex numbers, with the reset shown in local time."""
    reset = result.resets_at
    return [
        f"Records: {result.record_count:,}",
        f"Cost bound: ${result.cost_bound_usd:,.2f}",
        f"Page budget: {result.pages:,} pages",
        _allowance(result.daily_remaining, "Remaining daily allowance"),
        "Allowance resets: not reported by the service."
        if isinstance(reset, str)
        else f"Allowance resets: {local_reset(reset, tz)}",
    ]
