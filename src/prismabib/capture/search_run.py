"""One entry point for a project's Scopus search, in whichever Search view it is set to (#490).

``capture_search`` is the COMPLETE search by cursor and refuses a STANDARD project;
``capture_standard_search`` is the STANDARD search by offset. :func:`run_search` is the one place
that chooses between them, so no caller repeats the choice and none can send a COMPLETE request
in a STANDARD project.
"""

from __future__ import annotations

import threading
from collections.abc import Callable

from prismabib.capture.manifest import RunManifest
from prismabib.capture.paging import SplitPlan
from prismabib.capture.progress import CaptureProgress
from prismabib.capture.search_cap import refuse_cap_on_complete
from prismabib.capture.search_standard import capture_standard_search
from prismabib.capture.writer import capture_search
from prismabib.config import Settings
from prismabib.project import Project
from prismabib.search_view import is_standard
from prismabib.sources.ratelimit import RateLimiter


def run_search(
    project: Project,
    *,
    query: str | None = None,
    cancel: threading.Event | None = None,
    on_progress: Callable[[CaptureProgress], None] | None = None,
    on_plan: Callable[[SplitPlan], None] | None = None,
    settings: Settings | None = None,
    rate_limiter: RateLimiter | None = None,
    max_requests: int | None = None,
) -> RunManifest:
    """Run (or resume) the project's search and seal it.

    ``on_plan``, ``rate_limiter`` and ``max_requests`` belong to the STANDARD search: a COMPLETE
    project has no plan, and its cursor search keeps its current options, so ``on_plan`` and
    ``rate_limiter`` are not used there and ``max_requests`` is refused.

    Returns:
        The sealed run's manifest.

    Raises:
        ConfigError: As :func:`~prismabib.capture.writer.capture_search` or
            :func:`~prismabib.capture.search_standard.capture_standard_search`, and a
            ``max_requests`` in a COMPLETE project.
    """
    if is_standard(project):
        return capture_standard_search(
            project,
            query=query,
            cancel=cancel,
            on_progress=on_progress,
            on_plan=on_plan,
            settings=settings,
            rate_limiter=rate_limiter,
            max_requests=max_requests,
        )
    refuse_cap_on_complete(max_requests, "COMPLETE")
    return capture_search(
        project, query=query, cancel=cancel, on_progress=on_progress, settings=settings
    )


__all__ = ["run_search"]
