"""What the cascade step says, without widgets (#509): progress, the stop text, the RDF summary.

A STANDARD project's cascade asks Scopus Abstract Retrieval for RDF, one request per record, so
its texts differ from a COMPLETE or OpenAlex project's. Every function here is a plain read of
the progress value or of the RDF runs on disk.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from prismabib.capture.cascade import rdf_requests
from prismabib.capture.progress import CascadeProgress
from prismabib.project import Project
from prismabib.search_view import search_view

OPENALEX_NOTE = (
    "A Record the search missed needs a captured OpenAlex response before you can register it. "
    "This step asks OpenAlex for the candidates below, then rebuilds the store. "
    "It asks Scopus for nothing. Registering never starts it."
)
STANDARD_NOTE = (
    "This step asks Scopus Abstract Retrieval once for every record that has no answer yet, "
    "then asks OpenAlex for what is still missing, then rebuilds the store. It uses the keys "
    "you saved. Cancel stops it before the next request; the run stays unsealed and the next "
    "run continues it. Registering never starts it."
)
OPENALEX_STOPPED = (
    "**Stopped as you asked.** Responses already captured were kept. "
    "The store may not have been rebuilt: open the Build step and rebuild it "
    "before you register."
)
STANDARD_STOPPED = (
    "**Stopped as you asked.** The run is unsealed and the answers already received were kept. "
    "Run the cascade again: the next run continues it and asks only for the records "
    "without an answer."
)


def cascade_note(project: Project) -> str:
    """The note under the cascade heading, true for the project's Search view."""
    return STANDARD_NOTE if search_view(project) == "STANDARD" else OPENALEX_NOTE


def stopped_text(project: Project) -> str:
    """What a cancelled cascade leaves behind, true for the project's Search view."""
    return STANDARD_STOPPED if search_view(project) == "STANDARD" else OPENALEX_STOPPED


def progress_text(progress: Any) -> str:
    """A report line as it is, or the request count of a ``CascadeProgress``."""
    if isinstance(progress, CascadeProgress):
        return f"Request {progress.requests_done} of {progress.requests_planned}."
    return str(progress or "")


def progress_percent(progress: Any) -> int:
    """The bar's value: the share of requests done, or -1 (indeterminate) for anything else."""
    if isinstance(progress, CascadeProgress) and progress.requests_planned:
        return progress.requests_done * 100 // progress.requests_planned
    return -1


def result_word(outcome: str) -> str:
    """``answered``, ``refused`` or ``malformed``: Scopus's answer, even an empty or 404 one, counts."""
    return outcome if outcome in ("refused", "malformed") else "answered"


def summary_sentences(answers: Mapping[str, str]) -> list[str]:
    """One sentence per record, ``Scopus record <id>: <result>.``, in id order."""
    return [f"Scopus record {i}: {result_word(o)}." for i, o in sorted(answers.items())]


def rdf_answers(project: Project) -> dict[str, str]:
    """Each record's latest outcome across the project's RDF runs (the run to resume included)."""
    return {o.identifier: o.outcome for r in rdf_requests(project) for o in r.outcomes}


def rdf_summary(project: Project) -> list[str]:
    """The RDF step's result for each record; empty in a project that has none."""
    return summary_sentences(rdf_answers(project))
