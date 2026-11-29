"""The numbers and methods text that only a STANDARD project has (#490 Decisions 12, 14, 31).

The part and pass counts have no Layer 1 table (none may be added), so they are read from the
paging record in each raw run folder the store lists, after its digest is checked. A COMPLETE
project reads no paging file and gets none of these keys.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from prismabib.capture.layout import RUN_MANIFEST_FILENAME, SCOPUS_CASCADE_DIRNAME, is_sealed
from prismabib.capture.manifest import CascadeRunManifest
from prismabib.capture.search_plan import MEASURED_SIZE
from prismabib.capture.search_standard import read_paging_record
from prismabib.errors import StoreError
from prismabib.report.methods import CascadeField, cascade_text
from prismabib.search_view import search_view
from prismabib.sources.scopus import RDF_MEDIA_TYPE

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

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
    #: Records of the store with a ``value`` RDF answer in a sealed cascade run under ``raw/``.
    rdf_completed: int = 0


def _read_manifest(run_dir: Path) -> CascadeRunManifest:
    try:
        text = (run_dir / RUN_MANIFEST_FILENAME).read_text(encoding="utf-8")
        return CascadeRunManifest.model_validate_json(text)
    except ValueError as exc:
        raise StoreError(f"Cascade run {run_dir.name} has an unreadable manifest: {exc}") from exc


def _rdf_value_ids(manifest: CascadeRunManifest) -> set[str]:
    """Record ids with a ``value`` answer in an RDF run; none for any other kind of run."""
    if manifest.response_media_type != RDF_MEDIA_TYPE:
        return set()
    return {
        f"scopus:2-s2.0-{o.identifier}"
        for request in manifest.requests
        for o in request.outcomes
        if o.outcome == "value"
    }


def rdf_completed(project: Project, connection: duckdb.DuckDBPyConnection) -> int:
    """How many stored records have a ``value`` answer from Abstract Retrieval META (RDF).

    No table holds cascade outcomes (none may be added), so the sealed cascade manifests under
    ``raw/scopus-cascade`` are read; their outcomes were checked against the stored bytes when the
    store was built. A record counts once however many runs answered it. Read from raw, so it is
    true before a cascade has run (zero) and partway through one.

    Raises:
        StoreError: If a sealed cascade run has an unreadable manifest.
    """
    root = project.raw_dir / SCOPUS_CASCADE_DIRNAME
    answered: set[str] = set()
    for run_dir in sorted(root.iterdir()) if root.is_dir() else ():
        if run_dir.is_dir() and is_sealed(run_dir):
            answered |= _rdf_value_ids(_read_manifest(run_dir))
    stored = {str(r[0]) for r in connection.execute("SELECT record_id FROM records").fetchall()}
    return len(answered & stored)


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
        rdf_completed=rdf_completed(project, connection),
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
        "entry. Search affiliations are counted per record entry, not per institution. "
        f"{_plural(facts.rdf_completed, 'record was', 'records were')} completed by Abstract "
        "Retrieval META (RDF), counting only records with a value answer; authors and author "
        "keywords come from it, and its affiliations are loaded without a country and are left "
        "out of country analyses even when OpenAlex has a country."
    )
    return {
        VIEW_SENTENCE_KEY: view,
        SEARCH_SENTENCE_KEY: found,
        "methods.cascade_sentence": cascade_text(numbers, _STANDARD_FIELDS),
    }
