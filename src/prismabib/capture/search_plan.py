"""#495: the plan of a STANDARD search and its dry run (spec #490, Decisions 6, 10, 11).

A dry run sends only counting requests, builds the year split, and writes nothing: no run
directory, no counts file, and no discard of an unfinished run of the other Search view (it
does not call :func:`~prismabib.capture.writer.check_search_can_start`, which does).
"""

from __future__ import annotations

import functools
from datetime import UTC, datetime
from math import ceil

import httpx

from prismabib.capture.paging import SplitPlan, split_by_year
from prismabib.capture.search_cap import RequestBudget
from prismabib.capture.search_counts import KeptCounts
from prismabib.capture.writer import _require_search_view_ready
from prismabib.config import Settings
from prismabib.errors import ConfigError, QuotaExceededError, ValidationError
from prismabib.project import Project
from prismabib.query import build_query_for_project
from prismabib.source_mode import require_capability
from prismabib.sources.scopus import ScopusClient

#: The largest result set measured to be readable (#490, Decision 10); above it is allowed.
MEASURED_SIZE = 6_602


def counted_plan(
    base: str, client: ScopusClient, budget: RequestBudget, kept: KeptCounts, *, unfinished: str
) -> SplitPlan:
    """Count and split ``base``: the whole query live, the other counts from ``kept`` if it holds them.

    Every live count is kept as it is made. ``unfinished`` is what the stop message says about the
    counting when the cap or the weekly quota stops it.

    Raises:
        SearchStoppedError: If the cap or the weekly quota stops the counting.
        ValidationError: If the parts of a parent do not add up to it; the kept counts are removed.
    """
    live = budget.guard(client.count_total)
    try:
        return split_by_year(
            base,
            functools.partial(kept.count, live=live),
            last_year=datetime.now(UTC).year + 1,
        )
    except ValidationError:
        kept.remove()
        raise
    except QuotaExceededError as exc:
        raise budget.stopped(exc, unfinished) from exc


_DRY_UNFINISHED = (
    "The dry run's counting is unfinished and nothing was written. The search can resume: run it "
    "again, and it counts again."
)


def dry_run_plan(
    project: Project,
    settings: Settings | None = None,
    query: str | None = None,
    *,
    max_requests: int | None = None,
) -> tuple[SplitPlan, int]:
    """Count and split the project's query without writing anything.

    It may read the counts a search kept, and never keeps, changes or removes them.

    Returns:
        The split, and the number of counting requests sent.

    Raises:
        ConfigError: In a COMPLETE project, or on any refusal that needs no request.
        ValidationError: If the parts of a parent do not add up to it.
        AuthError: On a 401, with the search message of the Search view setting.
        EntitlementError: On a 403, likewise.
        SearchStoppedError: If ``max_requests`` or the weekly quota stops the counting.
    """
    require_capability(project, "scopus_search")
    settings = settings or Settings()
    if _require_search_view_ready(project, settings) != "STANDARD":
        raise ConfigError(
            "--dry-run plans a STANDARD search; this project's Search view is COMPLETE, "
            "whose search reads by cursor and has no plan. Nothing was requested."
        )
    resolved = query if query is not None else build_query_for_project(project)
    budget, kept = (
        RequestBudget(max_requests),
        KeptCounts(project.raw_dir, resolved, writable=False),
    )
    http = httpx.Client(timeout=30.0, event_hooks={"response": [budget]})
    with http, ScopusClient(settings, http_client=http) as client:  # no cache: counts are live
        plan = counted_plan(resolved, client, budget, kept, unfinished=_DRY_UNFINISHED)
        return plan, client.network_requests


def requests_per_pass(plan: SplitPlan) -> int:
    """Page requests of one pass: a part is read in pages of 25; a part of 0 is not read."""
    return sum(ceil(part.total / ScopusClient.PAGE_SIZE) for part in plan.parts)


def format_plan(plan: SplitPlan, counting_requests: int | None = None) -> list[str]:
    """The lines of the plan: totals, each part, requests per pass.

    A dry run passes the counting requests it sent and gets the two closing lines; a search
    that goes on to read leaves it ``None`` and prints the plan alone.
    """
    beyond = (
        f" -- beyond the measured size of {MEASURED_SIZE:,} records"
        if (plan.total > MEASURED_SIZE)
        else ""
    )
    lines = [f"Query total: {plan.total:,} records{beyond}", f"Parts: {len(plan.parts)}"]
    lines += [
        f"  {part.label}: {part.total:,} records, {ceil(part.total / ScopusClient.PAGE_SIZE):,} requests"
        for part in plan.parts
    ]
    lines += [
        (
            f"Requests per pass: {requests_per_pass(plan):,} (pages of {ScopusClient.PAGE_SIZE}; "
            "each part gets up to 5 passes, fewer once it is complete)"
        ),
    ]
    if counting_requests is not None:
        lines += [
            f"Counting requests sent: {counting_requests:,}",
            "Dry run: nothing was written.",
        ]
    return lines
