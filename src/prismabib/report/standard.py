"""The numbers and methods text that only a STANDARD project has (#490 Decisions 12, 14, 31).

The part and pass counts have no Layer 1 table (none may be added), so they are read from the
paging record in each raw run folder the store lists, after its digest is checked. A COMPLETE
project reads no paging file and gets none of these keys.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from prismabib.capture.search_plan import MEASURED_SIZE
from prismabib.capture.search_standard import read_paging_record
from prismabib.report.methods import CascadeField, cascade_text
from prismabib.search_view import search_view

if TYPE_CHECKING:
    from collections.abc import Mapping

    import duckdb

    from prismabib.project import Project

VIEW_SENTENCE_KEY = "methods.search_view_sentence"
SEARCH_SENTENCE_KEY = "methods.standard_search_sentence"

_OPENALEX = ("level4", "from OpenAlex")
_MANUAL = ("manual", "entered manually")
#: Level 2 is the search itself here and level 3 is Scopus RDF; level 1 is zero by construction.
_STANDARD_FIELDS: tuple[CascadeField, ...] = (
    ("abstract", "Abstracts", "abstract", (_OPENALEX, _MANUAL)),
    ("authors", "Author lists", "author list", (("level3", "from Scopus RDF"), _OPENALEX, _MANUAL)),
    (
        "affiliations",
        "Affiliations",
        "affiliation data",
        (
            ("level2", "from the Scopus search"),
            ("level3", "from Scopus RDF"),
            _OPENALEX,
            _MANUAL,
        ),
    ),
    (
        "keywords",
        "Keywords",
        "keywords",
        (("level3", "from Scopus RDF"), ("level4", "from OpenAlex topics")),
    ),
)


@dataclass(frozen=True)
class SearchFacts:
    """Parts and passes summed over the earliest sealed run of each distinct query."""

    parts: int
    passes: int
    beyond_measured_size: bool


def search_facts(project: Project, connection: duckdb.DuckDBPyConnection) -> SearchFacts | None:
    """The paging facts of a STANDARD project, or ``None`` for a COMPLETE one (no file is read).

    Every run the store lists is checked, so a missing or altered record is refused even when
    its run is not the earliest of its query.

    Raises:
        StoreError: If a listed run has no paging record, or its digest does not match.
    """
    if search_view(project) != "STANDARD":
        return None
    rows = connection.execute("SELECT run_id, query FROM runs ORDER BY run_id").fetchall()
    records = {str(run): read_paging_record(project.raw_dir / str(run)) for run, _ in rows}
    earliest: dict[str, str] = {}
    for run, query in rows:
        earliest.setdefault(str(query), str(run))
    counted = [records[run] for run in earliest.values()]
    return SearchFacts(
        parts=sum(len(r["parts"]) for r in counted),
        passes=sum(len(r["passes"]) for r in counted),
        beyond_measured_size=any(r["beyond_measured_size"] for r in counted),
    )


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def standard_sentences(facts: SearchFacts | None, numbers: Mapping[str, Any]) -> dict[str, str]:
    """The two optional keys and the STANDARD cascade sentence; ``{}`` for a COMPLETE project."""
    if facts is None:
        return {}
    size = (
        f" The search is beyond the measured size of {MEASURED_SIZE:,} records."
        if facts.beyond_measured_size
        else ""
    )
    view = (
        "The Search view was STANDARD. Records were read by offset, without a cursor, in "
        "publication-year parts, and each part was read in repeated passes "
        f"({_plural(facts.parts, 'part', 'parts')} and "
        f"{_plural(facts.passes, 'pass', 'passes')}, summed over the earliest sealed run of "
        "each distinct query). A search is complete when its distinct records equal the total "
        "the Scopus API itself reports; there is no outside reference."
        f"{size} A repeated entry is never counted as a duplicate or as an identified record."
    )
    found = (
        "Records were found with Scopus STANDARD. Abstracts come from OpenAlex or manual "
        "entry. Search affiliations are counted per record entry, not per institution."
    )
    return {
        VIEW_SENTENCE_KEY: view,
        SEARCH_SENTENCE_KEY: found,
        "methods.cascade_sentence": cascade_text(numbers, _STANDARD_FIELDS),
    }
