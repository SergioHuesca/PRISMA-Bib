"""Semantic Scholar classification table for citation-search registrations (ADR 0050).

A citation-search registration (ADR 0050) whose paper OpenAlex does not hold can be registered
from a sealed Semantic Scholar Graph API response instead. Its ``doc_type``, ``venue_type`` and
venue name are derived from the stored paper through the fixed tables below, in the style of
:mod:`prismabib.openalex_map`: anything they do not cover is a refusal, never a guess.

* ``PUBLICATION_TYPE_TO_DOC_TYPE``: a Semantic Scholar ``publicationTypes`` value to the engine's
  ``doc_type``. A paper lists several types; the first of ``PUBLICATION_TYPE_PRECEDENCE`` it
  carries wins, so a paper typed both ``JournalArticle`` and ``Review`` is a review, as Scopus
  would file it. A paper with no mapped type but an arXiv id is a ``preprint``; any other paper
  is refused.
* ``DOC_TYPE_TO_VENUE_TYPE``: the ``venue_type`` each of those doc types is stored with.
* ``VENUE_FIELDS``: where the venue name is read from, in order; ``arXiv`` when only an arXiv id
  exists (ADR 0032 Decision 5 otherwise still holds: a paper with no venue is refused).

Semantic Scholar carries neither a subject area nor a language, so a registration from it has
neither; the citation-search route skips the subject test, and a missing language passes.

The tables are pinned by ``S2_MAP_VERSION`` and ``S2_MAP_SHA256`` (the canonical JSON of
:func:`canonical_tables`, as for ``MAP_SHA256``). Any change to them bumps the version.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any, Final

#: The Graph API base; requests are ``/paper/{id}`` and ``/paper/search/match``.
ENDPOINT: Final = "https://api.semanticscholar.org/graph/v1"
#: The fields every request asks for (the ``fields`` parameter).
FIELDS: Final = (
    "paperId,externalIds,title,year,publicationDate,abstract,publicationTypes,"
    "journal,venue,publicationVenue,authors"
)

S2_MAP_VERSION: Final = "s2-1"
S2_MAP_SHA256: Final = (
    "a4a7730a2c4178f121affb11d71d9c1b35b60cb47dad2dffc661e4c74663f13b"  # pragma: allowlist secret
)

_PUBLICATION_TYPE_ROWS: Final[tuple[tuple[str, str], ...]] = (
    ("Review", "review"),
    ("Conference", "conference paper"),
    ("JournalArticle", "article"),
)
#: A paper with no mapped type but an arXiv id.
ARXIV_DOC_TYPE: Final = "preprint"
_VENUE_TYPE_ROWS: Final[tuple[tuple[str, str], ...]] = (
    ("article", "journal"),
    ("review", "journal"),
    ("conference paper", "conference"),
    ("preprint", "other"),
)
#: Venue name sources, in order; ``arXiv`` is the last resort for a paper with an arXiv id.
VENUE_FIELDS: Final[tuple[str, ...]] = ("journal.name", "venue", "publicationVenue.name")
ARXIV_VENUE_NAME: Final = "arXiv"

PUBLICATION_TYPE_TO_DOC_TYPE: Final[Mapping[str, str]] = dict(_PUBLICATION_TYPE_ROWS)
PUBLICATION_TYPE_PRECEDENCE: Final[tuple[str, ...]] = tuple(t for t, _ in _PUBLICATION_TYPE_ROWS)
DOC_TYPE_TO_VENUE_TYPE: Final[Mapping[str, str]] = dict(_VENUE_TYPE_ROWS)


def canonical_tables() -> dict[str, Any]:
    """The tables in the canonical shape ``S2_MAP_SHA256`` hashes."""
    return {
        "PUBLICATION_TYPE_PRECEDENCE": list(PUBLICATION_TYPE_PRECEDENCE),
        "PUBLICATION_TYPE_TO_DOC_TYPE": dict(_PUBLICATION_TYPE_ROWS),
        "ARXIV_DOC_TYPE": ARXIV_DOC_TYPE,
        "DOC_TYPE_TO_VENUE_TYPE": dict(_VENUE_TYPE_ROWS),
        "VENUE_FIELDS": list(VENUE_FIELDS),
        "ARXIV_VENUE_NAME": ARXIV_VENUE_NAME,
    }


def compute_s2_map_sha256() -> str:
    """Recompute the digest from the tables (``S2_MAP_SHA256`` must equal it)."""
    blob = json.dumps(canonical_tables(), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


__all__ = [
    "ARXIV_DOC_TYPE",
    "ARXIV_VENUE_NAME",
    "DOC_TYPE_TO_VENUE_TYPE",
    "ENDPOINT",
    "FIELDS",
    "PUBLICATION_TYPE_PRECEDENCE",
    "PUBLICATION_TYPE_TO_DOC_TYPE",
    "S2_MAP_SHA256",
    "S2_MAP_VERSION",
    "VENUE_FIELDS",
    "canonical_tables",
    "compute_s2_map_sha256",
]
