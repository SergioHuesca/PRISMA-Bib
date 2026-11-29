"""What a reviewer of a STANDARD project should know before screening (#490 Decision 29).

Two counts, never blocking: the records the cascade has not processed, and the records with no
abstract. Both front ends read them from here.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from prismabib.capture.cascade import HELD_OUTCOMES, sealed_rdf_requests
from prismabib.capture.cascade_rdf import search_scopus_ids
from prismabib.capture.manifest import CascadeRequest
from prismabib.project import Project
from prismabib.search_view import search_view
from prismabib.store.db import connect


@dataclass(frozen=True)
class ScreeningWarnings:
    """The two counts a STANDARD project shows before screening."""

    not_processed: int
    no_abstract: int


def unprocessed(targets: Iterable[str], requests: Iterable[CascadeRequest]) -> list[str]:
    """The ``targets`` without a sealed outcome other than refused or malformed."""
    processed = {o.identifier for r in requests for o in r.outcomes if o.outcome in HELD_OUTCOMES}
    return [t for t in targets if t not in processed]


def count_without_abstract(project: Project) -> int:
    """Records of the screening set (Registered ones too) whose abstract is unavailable."""
    connection = connect(project, read_only=True)
    try:
        row = connection.execute(
            "SELECT count(*) FROM records_all WHERE abstract_outcome = 'unavailable'"
        ).fetchone()
    finally:
        connection.close()
    return int(row[0]) if row else 0


def screening_warnings(project: Project) -> ScreeningWarnings | None:
    """The counts for a STANDARD project with a built store; ``None`` for any other view."""
    if search_view(project) != "STANDARD":
        return None
    missed = unprocessed(search_scopus_ids(project), sealed_rdf_requests(project))
    return ScreeningWarnings(len(missed), count_without_abstract(project))


def warning_lines(warnings: ScreeningWarnings) -> list[str]:
    """One sentence per non-zero count."""
    lines = []
    if warnings.not_processed:
        lines.append(
            f"WARNING: {warnings.not_processed} records have not been processed by the cascade "
            "(not asked yet, or refused or unreadable); run `prismabib cascade`. You can still screen."
        )
    if warnings.no_abstract:
        lines.append(
            f"WARNING: {warnings.no_abstract} records have no abstract; screen them on the title, "
            "or add one by hand and rebuild. You can still screen."
        )
    return lines
