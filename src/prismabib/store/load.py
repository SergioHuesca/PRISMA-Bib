"""Build and read the Layer 1 normalised store (BUILD_PLAN §Stage 3, lines 841-931).

:func:`build_store` is the *one function* §2.2 (lines 104-105) requires:
"Layer 1 must be reconstructible from Layer 0 by running one function."
Nothing else in prismabib writes to ``project.db_path`` -- if a number
belongs in the store, it is derived here from ``raw/`` and ``schema.sql``,
never hand-edited into the database. :class:`Corpus` is the read-only
counterpart every later analysis stage is meant to use instead of talking
to DuckDB directly.

**Where each record comes from.** Layer 0 (:mod:`prismabib.capture.writer`)
writes one ``raw/<run_id>/page-NNNN.jsonl`` file per fetched Scopus Search
API page, true JSON Lines: **one Scopus entry object per line**, with the
page's response envelope (``opensearch:totalResults``, ``cursor``, ``link``,
...) written separately to the sibling ``page-NNNN.meta.json``, which this
module never reads (every table it populates is derived from either an
entry or ``manifest.json``, never the envelope). The run is sealed with
``raw/<run_id>/manifest.json`` once every page is written. This module
scans ``project.raw_dir`` for *sealed* run directories only
(:func:`~prismabib.capture.layout.is_sealed`), skipping by name every
directory under ``raw/`` that is not a search run
(:data:`~prismabib.capture.layout.NON_RUN_DIRNAMES`: the HTTP cache
``raw/_cache/``, and ``raw/abstracts/``, whose nested Abstract Retrieval
runs carry a different manifest schema -- see below), and walks each run's
``manifest.payload_files`` in fetch order, each page's lines in file order
(:func:`_iter_page_entries`). That traversal order -- sorted ``run_id``
(sortable by construction, oldest first), then ``payload_files`` order,
then line order -- is fixed and is what makes two runs of
:func:`build_store` over identical Layer 0 input produce byte-identical
table checksums (S03-AC1): nothing here depends on filesystem
directory-listing order or dict iteration order.

**Abstract Retrieval runs (ADR 0018).** ``raw/abstracts/<run_id>/`` is a
second, nested tree of sealed runs -- :mod:`prismabib.capture.enrich`'s
output, one :class:`~prismabib.capture.manifest.AbstractRunManifest` and one
``manifest.json`` seal per run, exactly as :func:`is_sealed` expects, but a
different payload shape entirely: verbatim Abstract Retrieval responses, not
search entries. :func:`_sealed_abstract_run_dirs` walks these separately from
:func:`_sealed_run_dirs`, sorted by ``run_id`` the same way, and folds them
in only *after* every search run has been loaded -- an abstract run
identifies no record (it re-describes one a search run already found) and
therefore writes no ``runs`` row, but it does write one ``abstract_runs`` row
per run and, per record it covers that is also in ``records``, one
``record_subject_area_coverage`` row recording whether Scopus assigned
areas, assigned none, or could not be reached (``not_found``/
``not_entitled``) -- the three states :class:`~prismabib.capture.manifest.AbstractUnavailableReason`
already names, plus the successful case. A record with no coverage row for a
given run was never asked, in that run; that is the fourth state, and
absence is how it is represented (adding a row for it would multiply the
table by the corpus size to record that nothing happened). Where two sealed
abstract runs both observe one record, the later ``run_id``'s codes replace
the earlier's in ``subject_areas`` -- a re-enrichment reports Scopus as it is
now -- while both runs' coverage rows are kept, since
``record_subject_area_coverage``'s primary key is ``(record_id, run_id)``. A
record an abstract run describes that is not in ``records`` at all (no
search run ever loaded it) is skipped, not written, and counted in
``StoreStats.unmatched_abstract_record_ids`` rather than silently dropped.
See ADR 0018 for the full design and the alternatives it rejects.

**Provenance (``payload_file``/``payload_line``).** Because each
``page-NNNN.jsonl`` line *is* one record, ``records.payload_line`` is that
record's real 0-based line index in the file -- not a constant -- and
``PayloadRef(path, line).resolve()`` returns exactly that record's raw JSON
object, not the whole page. This is what makes S03-AC2 ("every
``payload_file``/``payload_line`` pair resolves to a valid raw JSON
object") a genuine provenance guarantee rather than a vacuously true one
(see ``capture/writer.py::_write_page``'s docstring for why the format
changed to this from an earlier one-line-per-page encoding).

**Deliberate scope: what this loader parses from the Scopus wire format.**
The Search API's ``view=COMPLETE`` response (the view a COMPLETE project
requests for a search, BUILD_PLAN §5 risk 1; a STANDARD project's ``view=STANDARD``
entries carry neither authors' keywords nor subject areas either) does not carry Scopus
subject-area codes or indexed (non-author) keyword terms -- those live in
the separate Abstract Retrieval API. ``index_keywords`` is therefore always
``[]`` for every record this loader produces (Stage 2 never calls that API),
and a captured *search* entry carrying its own ``subject-area`` array is
schema-supported but currently unobserved in practice (see the module
docstring's "Abstract Retrieval runs" section above for the API that
actually supplies this data, now that :mod:`prismabib.capture.enrich` and
this loader both exist). ``keywords``/``record_keywords`` (kind
``"index"``) has no rows to insert from either source today. This is a
data-source limitation, not a modelling gap: nothing here silently drops a
field that Layer 0 did capture.

**Re-captured records.** The same Scopus paper can legitimately appear in
more than one sealed run (e.g. the same query re-run later to refresh
citation counts). ``records.record_id`` is a primary key, so its row --
and every table it fans out to (``venues``, ``authors``,
``record_authors``, ``affiliations``, ``record_affiliations``,
``keywords``, ``record_keywords``, ``subject_areas``) -- is populated once,
from the run in which the record was *first* seen (per the traversal order
above). A later run's re-capture of the same paper still contributes its
own row to ``citation_snapshots`` (see below) -- that is the one piece of
information a re-capture actually carries that the first capture could not
have.

**Citation snapshots and ``retrieved_at``.** Every entry's
``citedby-count`` becomes one ``citation_snapshots`` row keyed on
``(record_id, retrieved_at)``, with ``retrieved_at`` set to that entry's
*run's* ``RunManifest.started_at`` -- never ``datetime.now()`` at load
time. This is the only choice consistent with S03-AC1 and S03-AC4: Layer 1
is derived purely from Layer 0, and Layer 0 already records exactly when
the citation count was observed (when the acquisition run that captured it
began). Stamping the load-time wall clock instead would give every
``build_store(rebuild=True)`` call a different ``retrieved_at`` -- a
different primary key on an unchanged input, which breaks both
"byte-stable checksums on the same Layer 0 input" and "loading twice does
not duplicate rows" (a second load would insert a second, distinct
snapshot row instead of being a no-op). All records captured by the same
run therefore share one ``retrieved_at`` timestamp, which is also the
methodologically honest granularity: Scopus reports every citation count
in a page as of that request, and a run's pages are fetched within seconds
of each other.

**Duplicate reporting (BUILD_PLAN critical modelling note 4).** Dedup is
reported, not applied: the frozen ``records`` schema has no duplicate-flag
column, so both records in a duplicate pair are always retained as
ordinary rows. What is *reported* is a normalised-DOI collision --
``StoreStats.duplicate_doi_groups``/``duplicate_records`` -- computed via a
``GROUP BY doi HAVING COUNT(*) > 1`` query, which is BUILD_PLAN's own
example ("a duplicate DOI keeps both records and flags them") and the case
`test_load__duplicate_doi__both_records_retained_and_flagged` names. The
richer ``(normalised_title, first_author_surname, year)`` fallback key of
BUILD_PLAN §3.2 is deliberately *not* reimplemented here in SQL: it already
has one authoritative implementation, :func:`prismabib.models.dedup_key`,
directly unit-tested by its own Stage 3 test cases
(`test_dedup_key__*`); duplicating its normalisation rules in SQL would
create a second, driftable definition of the same key for no
loader-visible benefit beyond DOI collisions.

**``PrismaStage`` delegates to the Stage 4 PRISMA engine.**
``Corpus.records``/``keywords`` take a
:class:`~prismabib.stage.PrismaStage`. :attr:`~prismabib.stage.PrismaStage.RAW`
is answered directly from ``records`` -- everything else is delegated to
:mod:`prismabib.prisma.engine`, which is the only place that knows how to
compute a set past "everything captured" (``criteria.yaml`` plus the
Layer 2 decision log). That delegation is a **function-local** import
inside :meth:`Corpus._prisma_stage_record_ids`, not a module-level one:
BUILD_PLAN §0 rule 1 forbids ``store/`` from depending on ``prisma/`` at
import time (Stage 3 may not depend on Stage 4), so
``prismabib.prisma.engine`` is only imported once a non-``RAW`` stage is
actually requested, and only for a :class:`Corpus` opened from a
:class:`~prismabib.project.Project` (see :meth:`Corpus.open`) -- a bare
``Corpus(connection)`` has no project to resolve ``criteria.yaml`` or the
decision log against, and raises rather than guessing one. This inverted
dependency direction (``store`` reaching *up* into ``prisma`` at call time)
is flagged for architect-reviewer to confirm or overturn. The delegation
passes this ``Corpus``'s own connection down to the engine rather than
letting it open a second one: DuckDB rejects a second connection to one
file from one process when their configurations differ, so a ``Corpus``
opened writable would otherwise crash on any non-``RAW`` stage.
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
from collections.abc import Iterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from hashlib import sha1, sha256
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Literal

import duckdb
import pandas as pd
import polars as pl
import structlog
from pydantic import BaseModel, ConfigDict, Field

from prismabib.capture.cascade import _entry_ref, _outcomes, rdf_outcomes, rdf_outcomes_agree
from prismabib.capture.layout import (
    ABSTRACTS_DIRNAME,
    NON_RUN_DIRNAMES,
    OPENALEX_DIRNAME,
    OPENALEX_SEARCH_DIRNAME,
    RUN_MANIFEST_FILENAME,
    SCOPUS_CASCADE_DIRNAME,
    is_sealed,
)
from prismabib.capture.manifest import (
    AbstractRunManifest,
    CascadeRequest,
    CascadeRunManifest,
    FullTextRunManifest,
    OpenAlexOutcome,
    OpenAlexRequest,
    OpenAlexRunManifest,
    OpenAlexSearchRequest,
    OpenAlexSearchRunManifest,
    OpenAlexTitle,
    RunManifest,
    opt_in_accepted,
)
from prismabib.capture.registrations import (
    RECORD_ID_PREFIX,
    DerivedRegistration,
    RegisteredValues,
    RegisterEvent,
    RegistrationRefusal,
    active_registrations,
    derive_registered_values,
    derive_registration,
    load_registration_events,
    supersede_registration,
)
from prismabib.capture.search_standard import verify_raw_pages
from prismabib.capture.writer import payload_sha256
from prismabib.countries import ALPHA2_TO_ALPHA3, normalise_country
from prismabib.errors import LogError, StoreError, ValidationError
from prismabib.fulltext.capture import sealed_fulltext_run_dirs
from prismabib.fulltext.extract import Section, extract_pdf, extract_sciencedirect_xml
from prismabib.fulltext.resolve import _refusal_entitled
from prismabib.models import (
    Affiliation,
    Author,
    ConflictResolution,
    ConflictReverse,
    ManualEntry,
    ManualReverse,
    PayloadRef,
    Record,
    Venue,
    load_conflict_events,
    load_manual_events,
    normalise_doi,
)
from prismabib.openalex_map import ClassificationRefusal
from prismabib.progress import ProgressCallback, checkpoint
from prismabib.project import CONFLICT_RESOLUTIONS_FILENAME, MANUAL_ENTRIES_FILENAME, Project
from prismabib.source_mode import checked_mode
from prismabib.source_mode import keyword_kind as _project_keyword_kind
from prismabib.sources import openalex as _openalex
from prismabib.sources.scopus import RDF_MEDIA_TYPE, _as_list
from prismabib.sources.scopus_rdf import RdfRecord, parse_rdf
from prismabib.stage import PrismaStage
from prismabib.store.checksums import TABLE_NAMES
from prismabib.store.db import connect
from prismabib.store.openalex_search import (
    REASON_MALFORMED_SEARCH_WORK,
    SearchWork,
    parse_search_work,
    work_id,
)
from prismabib.store.stamp import stamp_path, write_stamp
from prismabib.titles import normalise_title

if TYPE_CHECKING:
    import threading

logger = structlog.get_logger(__name__)

_SCHEMA_PATH = Path(__file__).with_name("schema.sql")

#: The allowed ``record_keywords.kind`` values, written once (ADR 0030 Decision 3).
#: ``schema.sql``'s CHECK must list exactly these; a test asserts it.
RECORD_KEYWORD_KINDS: Final = ("author", "index", _openalex.KEYWORD_KIND)

VenueType = Literal["journal", "conference", "book", "other"]

# BUILD_PLAN modelling note 3 gives one worked example
# ("convolutional neural networks" -> "convolutional neural network") and
# calls for "a small closed list", not general English stemming -- a
# stemmer would also mangle non-plural terms ending in "s" (e.g. "means",
# "bayes"). This list is deliberately short and reviewable; extend it by
# adding entries, never by switching to a heuristic.
_KEYWORD_SINGULARISATION: dict[str, str] = {
    "convolutional neural networks": "convolutional neural network",
    "generative adversarial networks": "generative adversarial network",
    "recurrent neural networks": "recurrent neural network",
    "graph neural networks": "graph neural network",
    "support vector machines": "support vector machine",
    "long short-term memory networks": "long short-term memory network",
}

# Scopus prism:aggregationType values seen in practice, folded to the
# Venue.venue_type closed set (BUILD_PLAN schema line 861). Not part of the
# frozen spec -- a loader-level judgement call; anything unrecognised maps
# to "other" rather than raising, since a venue type is metadata, not an
# identifier a downstream join depends on.
_AGGREGATION_TYPE_TO_VENUE_TYPE: dict[str, VenueType] = {
    "journal": "journal",
    "trade journal": "journal",
    "conference proceeding": "conference",
    "conference proceedings": "conference",
    "book series": "book",
    "book": "book",
}

_PUNCTUATION_RE = re.compile(r"[^\w\s-]")
_WHITESPACE_RE = re.compile(r"\s+")

# The closed vocabulary of `malformed_entries.reason` (ADR 0012). Short, stable
# codes rather than the exception message: those messages embed the entry's
# absolute path, and an absolute path in a checksummed table would make
# S03-AC1's byte-stable checksums depend on where the repository is checked
# out. The message, path and all, goes to the log instead.
_REASON_MISSING_EID: Final = "missing_eid"
_REASON_INVALID_FIELD: Final = "invalid_field"
#: An OpenAlex response body (HTTP 200) that is not the documented shape (ADR 0031 Decision 8).
_REASON_MALFORMED_OPENALEX_BODY: Final = "malformed_openalex_body"

#: The share of a capture's entries that may be skipped before
#: :func:`_guard_against_unloadable_capture` refuses to write a store, and the
#: number of skips below which the ratio is not consulted at all. See that
#: function for why these numbers.
_MAX_SKIPPED_ENTRY_RATIO: Final = 0.05
_MIN_SKIPS_FOR_RATIO_GUARD: Final = 10

#: How many skipped-entry references the end-of-build warning names before it
#: says "and N more". The real capture that motivated skipping had 1 skip out
#: of 1,945; a systematically broken one has thousands, and a log line
#: carrying every one of them is unreadable in a terminal and expensive in a
#: structured log sink. The full list is in `malformed_entries`, which is
#: queryable and does not scroll past.
_MAX_LOGGED_MALFORMED_ENTRIES: Final = 20


class StoreStats(BaseModel):
    """Summary counts from one :func:`build_store` call.

    Every field below except ``unmatched_abstract_record_ids`` is read back
    out of the Layer 1 store *after* loading -- a ``SELECT COUNT(*)``, an
    equivalent grouped query, or (for the tuple-valued fields) a ``SELECT``
    over the rows themselves -- never an in-memory tally kept alongside the
    load, so a caller reading ``StoreStats`` and a caller running the same
    query against :func:`prismabib.store.db.connect` always agree.

    That is why ``malformed_entries_skipped`` has a table behind it
    (``malformed_entries``, ADR 0012) rather than being a list the loader
    happened to accumulate. An in-memory tally is empty on the
    ``rebuild=False`` reuse path -- which is the path ``prismabib build``
    takes by default -- and an empty tuple there would read as "nothing was
    skipped" rather than "this call did not load anything".
    ``unmatched_abstract_record_ids`` is the one deliberate exception to that
    rule -- see its own docstring for why ADR 0018 does not add a table for
    it too."""

    model_config = ConfigDict(frozen=True)

    rebuilt: bool
    """Whether this call actually (re)loaded Layer 0 (``True``), or reused
    an already-built store because ``rebuild=False`` and one existed
    (``False``). See :func:`build_store`."""

    runs_loaded: int
    """Rows in ``runs`` -- the number of sealed Layer 0 run directories
    folded into this store."""

    records_loaded: int
    """Rows in ``records`` -- distinct Scopus records (by ``record_id``).
    A paper re-captured by more than one run is counted once, at its
    first-seen run; see the module docstring."""

    duplicate_doi_groups: int
    """Number of distinct normalised DOIs shared by two or more rows in
    ``records`` (``GROUP BY doi HAVING COUNT(*) > 1``). Dedup is *reported*
    here, never applied: every one of those rows is still present in
    ``records``."""

    duplicate_records: int
    """Total number of ``records`` rows that belong to one of
    ``duplicate_doi_groups`` (always ``>= 2 * duplicate_doi_groups``)."""

    authors_loaded: int
    """Distinct authors in ``authors`` (by Scopus ``author_id``, used as-is
    per BUILD_PLAN modelling note 4 -- no disambiguation is performed)."""

    affiliations_loaded: int
    """Distinct institutions in ``affiliations`` (by Scopus ``afid``)."""

    venues_loaded: int
    """Distinct venues in ``venues``."""

    keywords_loaded: int
    """Distinct normalised terms in ``keywords`` (deduplicated by
    ``term_norm`` across both author and index keywords, and across every
    record)."""

    record_keyword_links_loaded: int
    """Rows in ``record_keywords`` -- one per (record, keyword, kind)
    occurrence."""

    record_keyword_links_by_kind: dict[str, int] = Field(default_factory=dict, exclude=True)
    """``record_keywords`` rows per ``kind`` (ADR 0030 Decision 4), only kinds
    with at least one row. A store with no OpenAlex topics has no
    ``"openalex-topic"`` key -- visible, not silent. Excluded from
    ``model_dump`` so the frozen reference golden's ``row_counts`` (a dump of
    this model) does not change for Scopus-only input (ADR 0030 Decision 5)."""

    subject_area_links_loaded: int
    """Rows in ``subject_areas``. ``0`` for a store built purely from Scopus
    Search API ``view=COMPLETE`` captures (see the module docstring); once a
    project has sealed Abstract Retrieval runs (``prismabib enrich``) and
    those runs have been folded in, this is one row per (record, area code)
    the *latest* covering run reported (ADR 0018's "the later run wins")."""

    citation_snapshots_loaded: int
    """Rows in ``citation_snapshots`` -- one per (record, run) pair whose
    entry carried a parseable ``citedby-count``."""

    malformed_entries_skipped: tuple[str, ...]
    """``"<run_id>/<page>:<line>"`` for every row in ``malformed_entries``,
    sorted -- one per Layer 0 **entry** the loader could not turn into a
    record and therefore skipped rather than aborting on. One bad entry out of
    thousands must not make the rest unloadable; a real capture returned 1,945
    records of which exactly one lacked ``dc:title``, and the load refused all
    1,944 others.

    **Entries, not records.** ``records_loaded`` counts distinct records, and
    a skipped entry is not necessarily a lost record: a re-capture of a paper
    an earlier run already loaded can be skipped here while the record stays
    in the store (its citation snapshot is kept too -- see
    :func:`_resolve_pending_snapshots`). A non-empty tuple therefore means
    "some entry did not parse", not "the corpus is short by this many
    records". Subtracting it from anything is a mistake.

    **What counts as malformed.** Two things, distinguished by
    ``malformed_entries.reason``: an entry with no usable ``eid``
    (``"missing_eid"``, so there is no record id to key on), and an entry
    whose ``dc:title`` or ``prism:coverDate`` is absent or unparseable
    (``"invalid_field"``). Both are fields Scopus always sends. A *pydantic*
    failure constructing :class:`~prismabib.models.Record` is deliberately
    **not** in this set and still aborts the whole load -- see the comment at
    the ``except`` in :func:`_load_run` for why that line is where it is.

    A wholesale failure is not reported here at all:
    :func:`_guard_against_unloadable_capture` raises
    :class:`~prismabib.errors.StoreError` instead of returning a
    suspiciously small corpus with a long list attached."""

    unmapped_country_values: tuple[str, ...]
    """The sorted, deduplicated set of raw ``affiliation-country`` strings
    currently stored in ``affiliations.country_iso3`` that did not map to
    an ISO 3166-1 alpha-3 code (BUILD_PLAN §5 risk 8). Never a count of
    dropped rows -- every affiliation these strings came from is still
    present in ``affiliations``/``record_affiliations``; only the country
    field itself stays as the original free text, which
    :mod:`prismabib.countries` already logs a warning for at construction
    time."""

    abstract_runs_loaded: int
    """Rows in ``abstract_runs`` (ADR 0018) -- the number of sealed
    ``raw/abstracts/<run_id>/`` directories folded into this store. ``0``
    for a project that has never run ``prismabib enrich``."""

    record_subject_area_coverage_loaded: int
    """Rows in ``record_subject_area_coverage`` (ADR 0018) -- one per
    (record, abstract run) pair this store can say something about:
    ``"assigned"``, ``"none_assigned"``, ``"not_found"`` or
    ``"not_entitled"``. A record covered by more than one abstract run
    contributes one row per run, so this can exceed ``records_loaded``. A
    record with **no** row for a given run was never asked about in that
    run -- the fourth state, and the reason absence rather than a fourth
    status value represents it (see the module docstring)."""

    unmatched_abstract_record_ids: tuple[str, ...]
    """Sorted, deduplicated record ids that at least one loaded abstract run
    described but that are not in ``records`` -- e.g. an abstract run
    enriching a record a search run later stopped identifying, or run
    against a ``record_ids`` list that included one Layer 0 never captured.
    Per ADR 0018 / BUILD_PLAN §5 risk 8, such a record contributes **no**
    ``subject_areas`` or ``record_subject_area_coverage`` row -- there is
    nothing in ``records`` to attach one to -- so this tuple is the only
    place it is visible at all; skipped, never silently dropped.

    Unlike ``malformed_entries_skipped``/``unmapped_country_values``, this is
    **not** backed by a Layer 1 table (no table records what was skipped for
    this specific reason, and ADR 0018 adds exactly two): it is accumulated
    only during a real load and is therefore always ``()`` on the
    ``rebuild=False`` reuse path, even if a prior rebuild reported some. A
    caller that needs this number after the fact must call
    ``build_store(project, rebuild=True)`` again."""

    fulltext_runs_loaded: int
    """How many sealed ``fulltext/runs/<run_id>/`` directories (ADR 0019
    Decision 0) were folded into this store. ``0`` for a project that has
    never run ``prismabib fulltext``. Like ``unmatched_abstract_record_ids``,
    **not** backed by a Layer 1 table -- no table records "how many runs", and
    adding one would be a fifth schema addition ADR 0019 does not authorise --
    so this is always ``0`` on the ``rebuild=False`` reuse path even if a
    prior rebuild loaded some."""

    fulltext_assets_loaded: int
    """Rows in ``fulltext_assets`` -- one per (record, resolver) pair at
    least one sealed full-text run recorded an attempt for."""

    fulltext_sections_loaded: int
    """Rows in ``fulltext_sections`` -- extracted, from the sealed
    ``assets/`` bytes, fresh on every rebuild (see
    :func:`_finalise_fulltext_sections`)."""

    provenance_report: dict[str, int | str] = Field(default_factory=dict, exclude=True)
    """The ADR 0041 part of the build report: ``unidata_version`` (Risk 3), the
    ``manual_superseded`` / ``manual_orphaned`` and ``conflict_resolution_orphaned`` /
    ``conflict_resolution_stale`` counters (Decisions 2 and 4), and
    ``previous_store_had_provenance`` (``0`` or ``1``) when a store existed before this rebuild.
    Not a Layer 1 table, so empty on the ``rebuild=False`` reuse path; excluded from
    ``model_dump`` so the frozen ``row_counts`` golden does not move."""

    openalex_records_loaded: int = Field(default=0, exclude=True)
    """Rows in ``openalex_records`` (ADR 0042): the OpenAlex search works of a project in mode
    ``openalex``; ``0`` in every other mode. Excluded from ``model_dump`` so the frozen
    ``row_counts`` golden does not move."""

    openalex_search_runs_loaded: int = Field(default=0, exclude=True)
    """Rows in ``openalex_search_runs`` (ADR 0042): the sealed search runs folded in."""

    unmatched_fulltext_record_ids: tuple[str, ...]
    """Sorted, deduplicated record ids that at least one loaded full-text run
    described but that are not in ``records``. The same ADR 0018-style
    "skipped, never silently dropped" treatment as
    ``unmatched_abstract_record_ids``, and the same reuse-path caveat: always
    ``()`` unless this call actually rebuilt."""


@dataclass
class _SearchMember:
    """One OpenAlex search work admitted to ``openalex_records``, and where each field came from.

    ``work`` and the payload position are those of the earliest sealed run that holds it;
    ``latest`` maps a field to the newest ``(work, payload ref)`` that had a value for it (ADR 0031
    Decision 7: a newer run without the field never replaces an older value).
    """

    work: SearchWork
    run_id: str
    payload_file: str
    payload_line: int
    retrieved_at: datetime
    latest: dict[str, tuple[SearchWork, str]] = field(default_factory=dict)


@dataclass
class _Accumulator:
    """In-memory staging area for one full :func:`build_store` pass.

    Every table is accumulated as plain Python rows (tuples, in the exact
    column order of ``schema.sql``) before a single bulk write per table
    (:func:`_write_accumulator`); tables keyed by a natural id
    (``venues``, ``authors``, ``affiliations``, ``keywords``) are
    dict-accumulated so a value repeated across many records is inserted
    once ("first seen wins" for anything beyond the id itself, e.g. a
    keyword's ``term_raw``).
    """

    runs: list[tuple[Any, ...]] = field(default_factory=list)
    records: list[tuple[Any, ...]] = field(default_factory=list)
    venues: dict[str, tuple[Any, ...]] = field(default_factory=dict)
    authors: dict[str, tuple[Any, ...]] = field(default_factory=dict)
    record_authors: list[tuple[Any, ...]] = field(default_factory=list)
    affiliations: dict[str, tuple[Any, ...]] = field(default_factory=dict)
    record_affiliations: list[tuple[Any, ...]] = field(default_factory=list)
    keywords: dict[str, tuple[Any, ...]] = field(default_factory=dict)
    record_keywords: set[tuple[str, str, str]] = field(default_factory=set)
    subject_areas: set[tuple[str, str]] = field(default_factory=set)
    citation_snapshots: dict[tuple[str, datetime], int] = field(default_factory=dict)
    seen_record_ids: set[str] = field(default_factory=set)
    #: ``record_id -> doi`` for every record loaded, so the full-text
    #: loader can attribute a refusal to a publisher (ADR 0021 Decision
    #: 1b). Layer 0 records the raw 403; which publisher it counts
    #: against is derived here, so a rebuild re-interprets runs sealed
    #: before that ADR without re-fetching anything.
    doi_by_record_id: dict[str, str | None] = field(default_factory=dict)
    #: ``(query, record_id)`` pairs already counted toward `identified`.
    #:
    #: A *set of pairs*, not a record -> first-query mapping. The mapping was
    #: wrong in a way that only shows up with three runs: a record first seen
    #: under query A, re-found by B, then re-found again by a *refresh of B*
    #: compares unequal to A both times and is counted as a duplicate twice.
    #: `identified` adds each distinct query once, so each (query, record) may
    #: be subtracted at most once. Asking "has this record already been counted
    #: under *this* query" is the question that matches.
    counted_query_records: set[tuple[str, str]] = field(default_factory=set)
    #: ``malformed_entries`` rows, in ``schema.sql`` column order, for every
    #: entry that could not be turned into a record. Rows, not a count,
    #: because the operator's next question is always *which one* -- and
    #: Layer 0 is immutable, so the answer has to survive in Layer 1 rather
    #: than only in the return value of the call that happened to rebuild.
    malformed_entries: list[tuple[Any, ...]] = field(default_factory=list)
    #: Records already loaded by an earlier run -- PRISMA's "duplicates removed
    #: before screening". Observable only during the load: `records.run_id` keeps
    #: the FIRST run that loaded a record, so afterwards nothing in Layer 1 can
    #: say how many runs a record appeared in.
    cross_run_duplicates: dict[str, int] = field(default_factory=dict)
    #: Citation snapshots read off entries that were then skipped as
    #: malformed. Held back rather than written straight into
    #: ``citation_snapshots`` because the schema declares no foreign keys at
    #: all, so a snapshot for a record no run ever loaded would be an orphan
    #: row nothing would catch. :func:`_resolve_pending_snapshots` promotes
    #: exactly those whose record was loaded from some other run.
    pending_citation_snapshots: dict[tuple[str, datetime], int] = field(default_factory=dict)
    #: How many Layer 0 lines were considered as candidate records across
    #: every run -- the denominator :func:`_guard_against_unloadable_capture`
    #: measures the skipped share against. Excludes unparseable JSON lines
    #: and Scopus's empty-result-set placeholder, neither of which is an
    #: entry anyone claimed was a record.
    entries_seen: int = 0
    #: Works examined in the earliest sealed run of each OpenAlex search query (a refresh
    #: admits nothing, so it is not counted) -- the denominator of
    #: :func:`_guard_against_unloadable_openalex_capture`.
    openalex_works_seen: int = 0
    #: ``abstract_runs`` rows, in ``schema.sql`` column order, one per sealed
    #: ``raw/abstracts/<run_id>/`` directory (ADR 0018). Never a ``runs`` row --
    #: see :func:`_load_abstract_run`.
    abstract_runs: list[tuple[Any, ...]] = field(default_factory=list)
    #: ``record_subject_area_coverage`` rows, in ``schema.sql`` column order,
    #: one per (record, abstract run) pair whose record is also in ``records``
    #: (ADR 0018). Populated by :func:`_load_abstract_run`; sorted before
    #: insertion since it is built from dict iteration, per §3.7.3's rule
    #: against depending on that order.
    record_subject_area_coverage: list[tuple[Any, ...]] = field(default_factory=list)
    #: record_id -> the winning subject-area codes contributed by Abstract
    #: Retrieval runs (ADR 0018), resolved to the *latest* covering run by
    #: the time every abstract run has been folded in -- abstract runs are
    #: walked in ascending `run_id` order (:func:`_sealed_abstract_run_dirs`),
    #: and each successful (`assigned`/`none_assigned`) observation of a
    #: record simply replaces this dict's previous entry for it, so no
    #: explicit run-id comparison is needed; the value present at the end is
    #: always the last one written. Applied over `subject_areas` by
    #: :func:`_finalise_subject_areas`, which also lets an abstract
    #: observation replace a subject-area row a rare search-entry
    #: contribution had already added for the same record (see the module
    #: docstring).
    abstract_subject_areas: dict[str, frozenset[str]] = field(default_factory=dict)
    #: record_ids at least one loaded abstract run described that are not in
    #: `records` (ADR 0018 / BUILD_PLAN §5 risk 8: skipped, never silently
    #: dropped). See `StoreStats.unmatched_abstract_record_ids` for why this
    #: is reported as a set accumulated during the load rather than read back
    #: from a table.
    unmatched_abstract_record_ids: set[str] = field(default_factory=set)
    #: `fulltext_assets` rows, keyed by the table's own primary key
    #: `(record_id, resolver_name)` (ADR 0019 Decision 0). A dict, not a list: two
    #: sealed full-text runs can legitimately both carry an attempt for the same
    #: (record, resolver) pair -- a record still pending after run 1's refusal is a
    #: valid target for run 2 -- and the later run's observation must win, exactly
    #: the `INSERT OR REPLACE` semantics this table had when a resolver wrote it
    #: directly. Runs are folded in oldest-first (`sealed_fulltext_run_dirs`), so a
    #: plain dict assignment already gives "the later run wins" with no explicit
    #: comparison, the same pattern `abstract_subject_areas` uses.
    fulltext_assets: dict[tuple[str, str], tuple[Any, ...]] = field(default_factory=dict)
    #: record_id -> (media_type, absolute asset path) for the one resolved asset a
    #: record has, across every sealed full-text run folded in so far -- the input
    #: `_finalise_fulltext_sections` extracts `fulltext_sections` rows from. A
    #: record has at most one resolved asset in practice
    #: (`already_resolved_record_ids` never lets a resolved record be re-attempted
    #: by a later run), but this is still a plain assignment (not `setdefault`) so
    #: a later run's observation would win if that ever changed.
    fulltext_resolved_assets: dict[str, tuple[str | None, Path]] = field(default_factory=dict)
    #: `fulltext_sections` rows, populated by `_finalise_fulltext_sections` after
    #: every sealed full-text run has been folded in.
    fulltext_sections: list[tuple[Any, ...]] = field(default_factory=list)
    #: How many sealed `fulltext/runs/<run_id>/` directories were folded in.
    fulltext_runs_loaded: int = 0
    #: record_ids at least one loaded full-text run described that are not in
    #: `records` -- the same "skipped, never silently dropped" treatment ADR 0018
    #: gives `unmatched_abstract_record_ids`, for the same reason: a record a
    #: search run stopped identifying, or a stale explicit `record_ids` target.
    unmatched_fulltext_record_ids: set[str] = field(default_factory=set)
    #: record_id -> the topic names of the latest sealed OpenAlex run whose
    #: ``keywords`` outcome for it was a ``value`` (ADR 0031 Decision 7: a newer
    #: ``absent``/``not_found`` never replaces it). Turned into ``record_keywords``
    #: rows by :func:`_finalise_openalex_topics`, after the Scopus pass.
    openalex_topics: dict[str, tuple[str, ...]] = field(default_factory=dict)
    #: Identifiers (DOI or title/year) of OpenAlex ``value`` outcomes that matched no
    #: record; logged, since nothing in Layer 1 can hold them (ADR 0031 Decision 8).
    unmatched_openalex_identifiers: set[str] = field(default_factory=set)
    #: ``registered_records`` rows, in schema column order, from :func:`_fold_registrations`
    #: (ADR 0032); empty for a store with no registration.
    registered_rows: list[tuple[Any, ...]] = field(default_factory=list)
    #: record_id -> field -> the level-1 candidate of a first-seen Scopus record (ADR 0041).
    level1: dict[str, dict[str, _Cand]] = field(default_factory=dict)
    #: record_id -> {2 or 3: the affiliation candidate of the latest sealed cascade run with a value}.
    cascade_affiliations: dict[str, dict[int, _Cand]] = field(default_factory=dict)
    #: record_id -> ``authors`` or ``keywords`` -> the level-3 candidate of the latest sealed RDF
    #: run with a value for that field (#490 Decision 17).
    rdf_fields: dict[str, dict[str, _Cand]] = field(default_factory=dict)
    #: record_id -> field -> the level-4 candidate of the latest sealed OpenAlex run with a value.
    openalex_fields: dict[str, dict[str, _Cand]] = field(default_factory=dict)
    #: ``provenance_conflicts`` rows, in ``schema.sql`` column order, from :func:`_apply_provenance`.
    conflicts: list[tuple[Any, ...]] = field(default_factory=list)
    #: ``openalex_search_runs`` rows, one per sealed search run (ADR 0042 Decision 5).
    openalex_search_runs: list[tuple[Any, ...]] = field(default_factory=list)
    #: ``query_key`` of every search run folded so far; a run whose key is already here is a
    #: refresh: it updates values and adds no member (ADR 0042 Decision 4, "Resume, budget and reuse").
    openalex_query_keys: set[str] = field(default_factory=set)
    #: ``record_id`` -> the search work that is a member, and the latest value per field.
    openalex_works: dict[str, _SearchMember] = field(default_factory=dict)
    #: Normalised DOIs of the members, for the DOI-first deduplication key (OQ-16, Q-C).
    openalex_dois: set[str] = field(default_factory=set)
    #: Malformed works of the earliest runs, ``(run_id, file, index, openalex_id, doi)``,
    #: settled by :func:`_settle_malformed_search_works` once every member is known.
    openalex_malformed: list[tuple[str, str, int, str | None, str | None]] = field(
        default_factory=list
    )
    #: ``openalex_records`` rows, in ``schema.sql`` column order, from :func:`_finalise_openalex_search`.
    openalex_rows: list[tuple[Any, ...]] = field(default_factory=list)
    #: ``(register event_id, openalex record_id, rule)`` for each active registration that an
    #: ``openalex_records`` row also holds by DOI or title and year (ADR 0042 Decision 9). Reported,
    #: and superseded by :func:`_append_supersedes` (the registration is not loaded).
    registration_overlaps: list[tuple[str, str, str]] = field(default_factory=list)


def _optional_str(value: object) -> str | None:
    """Coerce a raw JSON value to ``str | None``, treating an empty string as absent.

    Args:
        value: A value read from a parsed Scopus entry via ``.get(...)``.

    Returns:
        ``None`` if ``value`` is ``None`` or an empty/whitespace-only
        string; otherwise ``str(value)``.
    """
    if value is None:
        return None
    text = str(value).strip()
    return text if text else None


def _sealed_run_dirs(raw_dir: Path) -> list[Path]:
    """List every sealed Layer 0 run directory under ``raw_dir``, oldest first.

    Args:
        raw_dir: A project's ``raw/`` directory (``project.raw_dir``).

    Returns:
        Sealed *search* run directories (those carrying ``manifest.json``,
        BUILD_PLAN §2.2), excluding every non-run directory under ``raw/``
        (:data:`~prismabib.capture.layout.NON_RUN_DIRNAMES`: the shared HTTP
        cache ``_cache``, and ``abstracts/``, whose nested runs carry a
        different manifest schema and whose payloads are Abstract Retrieval
        responses, not search entries) and any unsealed (in-progress or
        interrupted) run. Sorted by directory name, which sorts
        chronologically by construction
        (:func:`prismabib.capture.layout.new_run_id`) -- this is the
        traversal order the module docstring's reproducibility argument
        depends on. Returns ``[]`` if ``raw_dir`` does not exist.
    """
    if not raw_dir.is_dir():
        return []
    candidates = [
        entry
        for entry in raw_dir.iterdir()
        if entry.is_dir() and entry.name not in NON_RUN_DIRNAMES and is_sealed(entry)
    ]
    return sorted(candidates, key=lambda path: path.name)


def _sealed_abstract_run_dirs(raw_dir: Path) -> list[Path]:
    """List every sealed Layer 0 abstract-retrieval run directory, oldest first (ADR 0018).

    Args:
        raw_dir: A project's ``raw/`` directory (``project.raw_dir``).

    Returns:
        Sealed run directories under ``raw/abstracts/`` -- those carrying
        ``manifest.json``, exactly as :func:`_sealed_run_dirs` requires of a
        search run (:func:`~prismabib.capture.layout.is_sealed` answers the
        question for either without knowing which kind it is looking at) --
        sorted by directory name, which sorts chronologically by construction
        (:func:`prismabib.capture.layout.new_run_id`). This is the traversal
        order ADR 0018's "the later run wins" rule for ``subject_areas``
        depends on, and it is the reason abstract runs must be folded in only
        *after* this ordering has been established. An unsealed
        (in-progress or interrupted) abstract run is skipped entirely -- a
        partial load is worse than none. Returns ``[]`` if
        ``raw_dir / "abstracts"`` does not exist.
    """
    abstracts_dir = raw_dir / ABSTRACTS_DIRNAME
    if not abstracts_dir.is_dir():
        return []
    candidates = [entry for entry in abstracts_dir.iterdir() if entry.is_dir() and is_sealed(entry)]
    return sorted(candidates, key=lambda path: path.name)


def _sealed_openalex_run_dirs(raw_dir: Path) -> list[Path]:
    """List every sealed OpenAlex run directory under ``raw/openalex/``, oldest first (ADR 0031).

    Args:
        raw_dir: A project's ``raw/`` directory (``project.raw_dir``).

    Returns:
        Children of ``raw/openalex/`` carrying ``manifest.json``, sorted by
        name (run ids sort chronologically, which the latest-wins rule
        depends on). An unsealed run, including a refused dead end, is skipped.
        ``[]`` if the directory does not exist.
    """
    openalex_dir = raw_dir / OPENALEX_DIRNAME
    if not openalex_dir.is_dir():
        return []
    candidates = [entry for entry in openalex_dir.iterdir() if entry.is_dir() and is_sealed(entry)]
    return sorted(candidates, key=lambda path: path.name)


def _iter_page_entries(path: Path) -> Iterator[tuple[int, dict[str, Any]]]:
    """Iterate one page file's records, true JSON Lines (one entry per line).

    Args:
        path: A ``raw/<run_id>/page-NNNN.jsonl`` file (BUILD_PLAN §2.2 /
            Stage 2's ``capture/writer.py::_write_page``): one Scopus entry
            object per line, with the response envelope
            (``opensearch:totalResults``, ``cursor``, ``link``, ...)
            written separately to the sibling ``page-NNNN.meta.json``,
            which this loader never needs to read -- every table it
            populates is derived from either an entry or ``manifest.json``.

    Yields:
        ``(line_index, entry)`` for every non-blank line, where
        ``line_index`` is the 0-based line index into ``path`` -- exactly
        :class:`~prismabib.models.PayloadRef.line`'s convention, so a
        ``(payload_file, payload_line)`` pair this loader writes into
        ``records`` and ``PayloadRef(path, line).resolve()`` always agree
        on the same record (S03-AC2). A blank line, if the file ever has
        one, is skipped as a non-entry but still advances the index, since
        it still occupies a line position.
    """
    with path.open("r", encoding="utf-8") as handle:
        for line_index, raw_line in enumerate(handle):
            stripped = raw_line.strip()
            if not stripped:
                continue
            entry = json.loads(stripped)
            if isinstance(entry, dict):
                yield line_index, entry


def _record_id_from_entry(entry: dict[str, Any]) -> str | None:
    """Compute the canonical ``scopus:<eid>`` record id (BUILD_PLAN §3.2, line 372).

    Args:
        entry: One parsed Scopus search result entry.

    Returns:
        ``f"scopus:{eid}"``, or ``None`` if ``entry`` has no non-empty
        string ``eid`` -- a pseudo-entry (e.g. Scopus's empty-result-set
        placeholder, which carries an ``"error"`` key instead of a record)
        or a malformed entry, neither of which can be keyed.
    """
    eid = entry.get("eid")
    return f"scopus:{eid}" if isinstance(eid, str) and eid else None


def _cover_date_from_entry(entry: dict[str, Any], *, payload_ref: PayloadRef) -> date:
    """Parse an entry's ``prism:coverDate`` into a :class:`datetime.date`.

    Args:
        entry: One parsed Scopus search result entry.
        payload_ref: Where ``entry`` came from, for the error message.

    Returns:
        The parsed cover date, which also determines ``records.year``.

    Raises:
        ValidationError: If ``prism:coverDate`` is missing or not an
            ISO-8601 date string. Every Scopus Search API entry carries
            this field; its absence indicates a malformed capture, not a
            legitimate gap, so this fails loudly rather than guessing a
            year. :func:`_load_run` catches it and skips that one entry;
            the load as a whole continues.
    """
    raw = entry.get("prism:coverDate")
    if not isinstance(raw, str) or not raw:
        raise ValidationError(
            f"Scopus entry at {payload_ref.path}:{payload_ref.line} is missing "
            "'prism:coverDate'; cannot derive a publication year."
        )
    try:
        return date.fromisoformat(raw)
    except ValueError as exc:
        raise ValidationError(
            f"Scopus entry at {payload_ref.path}:{payload_ref.line} has an "
            f"unparseable prism:coverDate {raw!r}: {exc}"
        ) from exc


def _title_from_entry(entry: dict[str, Any], *, payload_ref: PayloadRef) -> str:
    """Read an entry's ``dc:title``, failing loudly if absent.

    Args:
        entry: One parsed Scopus search result entry.
        payload_ref: Where ``entry`` came from, for the error message.

    Returns:
        The title.

    Raises:
        ValidationError: If ``dc:title`` is missing or empty.
            :func:`_load_run` catches it and skips that one entry; the load
            as a whole continues.
    """
    raw = entry.get("dc:title")
    if not isinstance(raw, str) or not raw:
        raise ValidationError(
            f"Scopus entry at {payload_ref.path}:{payload_ref.line} is missing 'dc:title'."
        )
    return raw


def _doc_type_from_entry(entry: dict[str, Any]) -> str:
    """Read an entry's document type, preferring the human-readable form.

    Args:
        entry: One parsed Scopus search result entry.

    Returns:
        ``entry["subtypeDescription"]`` (e.g. ``"Conference Paper"``) when
        present; otherwise the raw ``entry["subtype"]`` code; otherwise
        ``"unknown"``.
    """
    for key in ("subtypeDescription", "subtype"):
        raw = entry.get(key)
        if isinstance(raw, str) and raw:
            return raw
    return "unknown"


def _open_access_from_entry(entry: dict[str, Any]) -> bool | None:
    """Read an entry's open-access flag.

    Args:
        entry: One parsed Scopus search result entry.

    Returns:
        ``entry["openaccessFlag"]`` when it is already a boolean;
        otherwise ``entry["openaccess"]`` ("0"/"1") coerced to ``bool``;
        otherwise ``None`` when neither field is present.
    """
    flag = entry.get("openaccessFlag")
    if isinstance(flag, bool):
        return flag
    raw = entry.get("openaccess")
    if isinstance(raw, str) and raw in ("0", "1"):
        return raw == "1"
    return None


def _cited_by_count_from_entry(entry: dict[str, Any]) -> int | None:
    """Parse an entry's ``citedby-count``.

    Args:
        entry: One parsed Scopus search result entry.

    Returns:
        The count as an ``int``, or ``None`` if the field is missing or not
        an integer string -- callers skip creating a citation snapshot row
        in that case rather than recording a fabricated ``0``.
    """
    raw = entry.get("citedby-count")
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _doi_from_entry(entry: dict[str, Any]) -> str | None:
    """Read and normalise an entry's DOI (BUILD_PLAN §3.2, line 373).

    Args:
        entry: One parsed Scopus search result entry.

    Returns:
        ``normalise_doi(entry["prism:doi"])``, or ``None`` if the entry
        carries no DOI (common for editorials, conference reviews, and
        similar front-matter entries).
    """
    raw = entry.get("prism:doi")
    if isinstance(raw, str) and raw.strip():
        return normalise_doi(raw)
    return None


def _venue_type_from_entry(entry: dict[str, Any]) -> VenueType:
    """Map an entry's ``prism:aggregationType`` to the closed ``Venue.venue_type`` set.

    Args:
        entry: One parsed Scopus search result entry.

    Returns:
        The mapped venue type via :data:`_AGGREGATION_TYPE_TO_VENUE_TYPE`
        (case-insensitively), or ``"other"`` for anything unrecognised or
        absent.
    """
    raw = entry.get("prism:aggregationType")
    if isinstance(raw, str):
        mapped = _AGGREGATION_TYPE_TO_VENUE_TYPE.get(raw.strip().casefold())
        if mapped is not None:
            return mapped
    return "other"


def _venue_from_entry(entry: dict[str, Any]) -> Venue:
    """Build the :class:`~prismabib.models.Venue` for an entry.

    Args:
        entry: One parsed Scopus search result entry.

    Returns:
        A :class:`~prismabib.models.Venue`. Scopus's Search API never
        supplies a separate abbreviation field, so ``abbreviation`` is
        always ``None`` here.
    """
    return Venue(
        name=str(entry.get("prism:publicationName") or ""),
        issn=_optional_str(entry.get("prism:issn")),
        eissn=_optional_str(entry.get("prism:eIssn")),
        venue_type=_venue_type_from_entry(entry),
        abbreviation=None,
    )


def _venue_id_from_entry(entry: dict[str, Any], venue: Venue) -> str:
    """Compute a deterministic ``venues.venue_id``.

    Args:
        entry: One parsed Scopus search result entry.
        venue: This entry's already-built :class:`~prismabib.models.Venue`,
            used only for the fallback hash below.

    Returns:
        ``f"scopus-source:{entry['source-id']}"`` when the entry carries a
        Scopus source id (the normal case -- every fixture entry observed
        has one); otherwise a stable hash of the venue's
        name/ISSN/eISSN, so two entries describing the same nameless venue
        still collapse to one ``venues`` row instead of one per record.
        Deterministic in both cases, which is required for byte-stable
        checksums (S03-AC1).
    """
    source_id = entry.get("source-id")
    if isinstance(source_id, str) and source_id:
        return f"scopus-source:{source_id}"
    digest = sha1(f"{venue.name}|{venue.issn or ''}|{venue.eissn or ''}".encode()).hexdigest()
    return f"venue-hash:{digest[:16]}"


def _authors_from_entry(entry: dict[str, Any]) -> list[Author]:
    """Build the author list for an entry.

    Args:
        entry: One parsed Scopus search result entry.

    Returns:
        One :class:`~prismabib.models.Author` per item of ``entry["author"]``
        when that list is present (the ``view=COMPLETE`` normal case);
        otherwise a single best-effort :class:`~prismabib.models.Author`
        built from ``entry["dc:creator"]`` (a bare display-name string,
        e.g. ``"Dubois H."``, stored as ``surname`` with no ``author_id``)
        when only that is present; otherwise ``[]`` (entries such as
        Scopus's own front-matter "Conference Review" records carry no
        author information at all).
    """
    raw_authors = entry.get("author")
    if isinstance(raw_authors, list):
        authors = []
        for item in raw_authors:
            if not isinstance(item, dict):
                continue
            authors.append(
                Author(
                    author_id=_optional_str(item.get("authid")),
                    surname=str(item.get("surname") or item.get("authname") or ""),
                    given_name=_optional_str(item.get("given-name")),
                    initials=_optional_str(item.get("initials")),
                )
            )
        return authors
    creator = entry.get("dc:creator")
    if isinstance(creator, str) and creator.strip():
        return [Author(author_id=None, surname=creator.strip(), given_name=None, initials=None)]
    return []


def _affiliations_from_entry(entry: dict[str, Any]) -> list[Affiliation]:
    """Build the affiliation list for an entry.

    Args:
        entry: One parsed Scopus search result entry.

    Returns:
        One :class:`~prismabib.models.Affiliation` per item of
        ``entry["affiliation"]`` (already coerced to a list if Scopus
        emitted a single bare object -- see
        :class:`~prismabib.models.Record`'s own docstring for why that
        coercion exists); ``[]`` if the entry carries no affiliation data.
        Country normalisation, including the unmapped-country warning
        (BUILD_PLAN §5 risk 8), happens inside
        :class:`~prismabib.models.Affiliation`'s own validator -- this
        function does not duplicate that logic.
    """
    raw = entry.get("affiliation")
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    affiliations = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        affiliations.append(
            Affiliation(
                afid=item.get("afid"),
                name=str(item.get("affilname") or ""),
                city=_optional_str(item.get("affiliation-city")),
                country=_optional_str(item.get("affiliation-country")),
            )
        )
    return affiliations


def _split_keywords(raw: object) -> list[str]:
    """Split Scopus's ``" | "``-joined ``authkeywords`` string into terms.

    Args:
        raw: ``entry.get("authkeywords")``.

    Returns:
        Each non-empty, stripped term between ``"|"`` separators; ``[]`` if
        ``raw`` is not a string or is empty/whitespace-only (no phantom
        keyword for a record with zero keywords).
    """
    if not isinstance(raw, str):
        return []
    return [term.strip() for term in raw.split("|") if term.strip()]


def _subject_areas_from_entry(entry: dict[str, Any]) -> list[str]:
    """Extract subject-area codes for an entry, if the capture carries any.

    Args:
        entry: One parsed Scopus search result entry.

    Returns:
        Area codes from ``entry["subject-area"]``, accepting either a list
        of plain strings or Scopus's richer ``{"@code": ..., "$": ...}``
        shape (preferring ``@code``); ``[]`` if the entry carries no
        subject-area data, which is every entry the Search API
        ``view=COMPLETE`` currently returns -- see the module docstring.
    """
    raw = entry.get("subject-area")
    if not isinstance(raw, list):
        return []
    codes = []
    for item in raw:
        if isinstance(item, dict):
            code = item.get("@code") or item.get("$")
            if isinstance(code, str) and code:
                codes.append(code)
        elif isinstance(item, str) and item:
            codes.append(item)
    return codes


def _coredata_from_abstract_payload(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Read one Abstract Retrieval payload line's ``coredata`` object (ADR 0018).

    Args:
        payload: One parsed, verbatim
            ``raw/abstracts/<run_id>/abstracts-NNNN.jsonl`` line -- the whole
            ``{"abstracts-retrieval-response": {...}}`` response, exactly as
            Scopus sent it (:mod:`prismabib.capture.enrich`'s module
            docstring: no envelope of prismabib's own).

    Returns:
        ``payload["abstracts-retrieval-response"]["coredata"]``, or ``None``
        if either key is absent or not a mapping -- a payload this loader
        cannot recover a record id or subject-area data from at all, and
        which :func:`_load_abstract_run` therefore skips with a warning
        rather than crashing the whole build on.
    """
    retrieval = payload.get("abstracts-retrieval-response")
    if not isinstance(retrieval, dict):
        return None
    coredata = retrieval.get("coredata")
    return coredata if isinstance(coredata, dict) else None


def _subject_area_entries_from_abstract_payload(payload: dict[str, Any]) -> list[Any]:
    """Read the raw ``subject-area`` entries out of one Abstract Retrieval payload line.

    Args:
        payload: One parsed, verbatim Abstract Retrieval response; see
            :func:`_coredata_from_abstract_payload`.

    Returns:
        ``payload["abstracts-retrieval-response"]["subject-areas"]["subject-area"]``,
        normalised to a list. Scopus writes this as a lone mapping, not a
        one-item list, when a record has exactly one subject area (the same
        scalar-vs-list inconsistency
        :func:`prismabib.capture.enrich._subject_area_entries` already
        normalises on the write side, for the same reason -- see that
        function's docstring); ``[]`` if the payload carries no
        recognisable subject-area data at all.
    """
    retrieval = payload.get("abstracts-retrieval-response")
    if not isinstance(retrieval, dict):
        return []
    areas = retrieval.get("subject-areas")
    if not isinstance(areas, dict):
        return []
    entries = areas.get("subject-area")
    if isinstance(entries, dict):
        return [entries]
    if isinstance(entries, list):
        return entries
    return []


def _subject_areas_from_abstract_payload(payload: dict[str, Any]) -> list[str]:
    """Extract subject-area codes from one Abstract Retrieval payload line (ADR 0018).

    Args:
        payload: One parsed, verbatim Abstract Retrieval response.

    Returns:
        Every entry's ``@code``, in payload order. Entries without a
        non-empty ``@code`` are dropped.

    ``@code`` **only** -- deliberately not the ``@code or $`` fallback
    :func:`_subject_areas_from_entry` applies to a search entry. The write
    side already decided this question: ``capture.enrich._has_subject_areas``
    counts a record as carrying areas only if some entry has a non-empty
    ``@code``, "because an entry without a code cannot be matched against
    ``criteria.yaml``'s ``subject_areas`` list, so it is not evidence that
    the record has codes", and seals such a record as ``no_subject_areas``.

    Reusing the lenient extraction made the two layers contradict each
    other: Layer 0 said "no areas observed -- keep this record", Layer 1
    stored ``"Artificial Intelligence"`` as an area code, recorded the
    record as ``assigned``, and then *excluded* it, because a
    human-readable name matches no ASJC grouping. A record dropped from a
    published corpus on the strength of a log line is BUILD_PLAN §1.4, so
    the two predicates must agree by construction.
    """
    return [
        code
        for entry in _subject_area_entries_from_abstract_payload(payload)
        if isinstance(entry, dict)
        for code in [entry.get("@code")]
        if isinstance(code, str) and code
    ]


def _record_from_entry(entry: dict[str, Any], *, record_id: str, payload_ref: PayloadRef) -> Record:
    """Build the full :class:`~prismabib.models.Record` for one Scopus entry.

    Args:
        entry: One parsed Scopus search result entry.
        record_id: This entry's canonical id (see
            :func:`_record_id_from_entry`).
        payload_ref: Where ``entry`` came from.

    Returns:
        The normalised :class:`~prismabib.models.Record`. Every field
        pydantic validator on :class:`~prismabib.models.Record`,
        :class:`~prismabib.models.Affiliation`, etc. runs as part of this
        construction (country normalisation, the affiliation
        scalar-vs-list coercion, ...).

    Raises:
        ValidationError: Via :func:`_title_from_entry` or
            :func:`_cover_date_from_entry`.
    """
    cover_date = _cover_date_from_entry(entry, payload_ref=payload_ref)
    return Record(
        record_id=record_id,
        doi=_doi_from_entry(entry),
        title=_title_from_entry(entry, payload_ref=payload_ref),
        abstract=_optional_str(entry.get("dc:description")),
        year=cover_date.year,
        cover_date=cover_date,
        doc_type=_doc_type_from_entry(entry),
        language=_optional_str(entry.get("language") or entry.get("dc:language")),
        venue=_venue_from_entry(entry),
        authors=_authors_from_entry(entry),
        affiliations=_affiliations_from_entry(entry),
        author_keywords=_split_keywords(entry.get("authkeywords")),
        # Never populated from a Search API capture -- see the module docstring.
        index_keywords=[],
        subject_areas=_subject_areas_from_entry(entry),
        open_access=_open_access_from_entry(entry),
        source_payload_ref=payload_ref,
    )


def _normalise_keyword_term(raw: str) -> str:
    """Normalise one keyword term (BUILD_PLAN modelling note 3, line 885).

    Args:
        raw: The raw term, e.g. as split by :func:`_split_keywords`.

    Returns:
        ``raw`` casefolded, with punctuation replaced by whitespace,
        internal whitespace runs collapsed to a single space, surrounding
        whitespace stripped, and singularised via
        :data:`_KEYWORD_SINGULARISATION` when it matches an entry there.
        ``raw`` itself is never discarded by this function -- callers store
        it separately as ``term_raw``.
    """
    folded = raw.casefold()
    stripped = _PUNCTUATION_RE.sub(" ", folded)
    collapsed = _WHITESPACE_RE.sub(" ", stripped).strip()
    return _KEYWORD_SINGULARISATION.get(collapsed, collapsed)


def _keyword_id(term_norm: str) -> str:
    """Compute a deterministic ``keywords.keyword_id`` for a normalised term.

    Args:
        term_norm: An already-normalised term (see
            :func:`_normalise_keyword_term`).

    Returns:
        A stable id derived from ``term_norm`` alone, so the same
        normalised term always maps to the same row regardless of which
        record or run it was first seen in (required for byte-stable
        checksums, S03-AC1).
    """
    return f"kw:{sha1(term_norm.encode()).hexdigest()[:16]}"


def _accumulate_keyword(acc: _Accumulator, *, record_id: str, raw_term: str, kind: str) -> None:
    """Register one (record, keyword, kind) occurrence into ``acc``.

    Args:
        acc: The in-progress load accumulator.
        record_id: The owning record.
        raw_term: The keyword's raw (pre-normalisation) text.
        kind: One of :data:`RECORD_KEYWORD_KINDS` (the ``record_keywords`` CHECK).

    A blank normalised term (e.g. a raw term that is pure punctuation)
    contributes no row -- see `test_load__record_with_zero_keywords`-style
    edge cases in the module docstring.
    """
    term_norm = _normalise_keyword_term(raw_term)
    if not term_norm:
        return
    keyword_id = _keyword_id(term_norm)
    # First-seen raw form wins for a given normalised term across the whole
    # store -- the frozen `keywords` schema has one term_raw column per
    # keyword_id, not one per occurrence, so this is the loader's one
    # necessary interpretation of "never discard the raw form" (it is
    # preserved, just not once per occurrence). See the module docstring.
    acc.keywords.setdefault(keyword_id, (keyword_id, raw_term, term_norm))
    acc.record_keywords.add((record_id, keyword_id, kind))


# -- field-level provenance (ADR 0041) -----------------------------------------------------------

_FIELDS: Final = ("abstract", "authors", "affiliations", "keywords")
#: The fields that can conflict and take a manual value; keywords do neither (Decisions 1b and 4).
_CONFLICT_FIELDS: Final = ("abstract", "authors", "affiliations")
_LEVELS: Final = {
    "scopus-complete": 1,
    "scopus-standard": 2,
    "scopus-meta": 3,
    "openalex": 4,
    "openalex-topic": 4,
    "manual": 5,
}
#: A 200 cascade body that is not the documented shape (ADR 0041 Decision 6; ADR 0012).
_REASON_MALFORMED_CASCADE_BODY: Final = "malformed_cascade_body"

_Person = tuple[str, str | None]  # (surname, given_name)
_Institution = tuple[str, str | None, str | None, str | None]  # (name, city, country_iso3, afid)


@dataclass(frozen=True)
class _Cand:
    """One level's candidate value for one field of one record (ADR 0041 Decision 2).

    ``value`` is the content that goes to ``provenance_conflicts`` as canonical JSON: a ``str``
    for an abstract, a ``list[str]`` otherwise. ``people`` and ``institutions`` are the rows the
    value becomes in ``authors`` / ``affiliations`` when this candidate is the one kept; ids are
    ``<id_prefix>:<n>`` unless the institution carries its own Scopus ``afid``.
    """

    source: str
    ref: str
    value: Any
    people: tuple[_Person, ...] = ()
    institutions: tuple[_Institution, ...] = ()
    id_prefix: str = ""
    #: The Scopus author id of each of ``people`` (``None`` where Scopus gave none).
    ids: tuple[str | None, ...] = ()

    @property
    def level(self) -> int:
        return _LEVELS[self.source]


def _normal_form(text: str) -> str:
    """The fixed comparison form (ADR 0041 Decision 2): NFKC, casefold, one space, stripped."""
    return _WHITESPACE_RE.sub(" ", unicodedata.normalize("NFKC", text).casefold()).strip()


def _canon(value: Any) -> str:
    """The canonical JSON text of a conflict value (ADR 0041 Decision 2, "New table")."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def _names_value(names: Sequence[str]) -> list[str]:
    """Institution names unique and sorted by their normal form (blank names dropped)."""
    by_form: dict[str, str] = {}
    for name in names:
        by_form.setdefault(_normal_form(name), name)
    by_form.pop("", None)
    return [by_form[form] for form in sorted(by_form)]


def _surname_of(display_name: str) -> str:
    """The comparison surname of a non-Scopus author string (ADR 0041 Decision 2).

    ``Surname, Given`` takes the text before the first comma; anything else takes its last
    whitespace-separated token. Particles are not split.
    """
    if "," in display_name:
        return display_name.split(",", 1)[0].strip()
    tokens = display_name.split()
    return tokens[-1] if tokens else ""


def _split_display_name(display_name: str) -> _Person:
    """An OpenAlex display name as ``(surname, given)``: last token, and the tokens before it."""
    tokens = display_name.split()
    return (tokens[-1], " ".join(tokens[:-1]) or None) if tokens else ("", None)


def _countries(cand: _Cand) -> frozenset[str]:
    """The alpha-3 codes of a candidate's institutions; ``unmapped`` ones are removed."""
    codes = set()
    for _, _, country, _ in cand.institutions:
        if country:
            code, matched = normalise_country(country)
            if matched:
                codes.add(code)
    return frozenset(codes)


def _differs(field: str, scopus: _Cand, openalex: _Cand) -> bool:
    """Whether a Scopus candidate and the OpenAlex one disagree under the fixed rule (Decision 2)."""
    if field == "abstract":
        return _normal_form(scopus.value) != _normal_form(openalex.value)
    if field == "authors":
        return [_normal_form(s) for s, _ in scopus.people] != [
            _normal_form(s) for s, _ in openalex.people
        ]
    if scopus.level == 1:
        return {_normal_form(i[0]) for i in scopus.institutions} != {
            _normal_form(i[0]) for i in openalex.institutions
        }
    left, right = _countries(scopus), _countries(openalex)
    return bool(left) and bool(right) and left != right


def _level1_cands(record: Record, entry: dict[str, Any], ref: str) -> dict[str, _Cand]:
    """The level-1 candidates of one Scopus record; a field with no value has no entry."""
    out: dict[str, _Cand] = {}
    if record.abstract:
        out["abstract"] = _Cand("scopus-complete", ref, record.abstract)
    # A bare `dc:creator` is a first author only, and is not an author list (Decision 1a).
    people = tuple((a.surname, a.given_name) for a in record.authors if a.surname.strip())
    if isinstance(entry.get("author"), list) and people:
        value = [f"{surname}, {given}" if given else surname for surname, given in people]
        out["authors"] = _Cand("scopus-complete", ref, value, people=people)
    if record.affiliations:
        institutions = tuple((a.name, a.city, a.country, a.afid) for a in record.affiliations)
        out["affiliations"] = _Cand(
            "scopus-complete",
            ref,
            _names_value([i[0] for i in institutions]),
            institutions=institutions,
        )
    terms = [*record.author_keywords, *record.index_keywords]
    if any(_normalise_keyword_term(term) for term in terms):
        out["keywords"] = _Cand("scopus-complete", ref, terms)
    return out


def _standard_affiliation_cand(record: Record, ref: str) -> _Cand | None:
    """The level-2 candidate of a STANDARD search entry's affiliations (#490 Decision 16).

    Each institution without a Scopus id gets ``search:<ref>:<position>`` in ``_materialise``, so
    the id depends on the payload reference and the position only, and an institution is counted
    once per record entry.
    """
    if not record.affiliations:
        return None
    institutions = tuple((a.name, a.city, a.country, a.afid) for a in record.affiliations)
    countries = sorted({i[2] for i in institutions if i[2]})
    return _Cand(
        "scopus-standard", ref, countries, institutions=institutions, id_prefix=f"search:{ref}"
    )


def _rdf_author_cand(record: RdfRecord, ref: str, prefix: str) -> _Cand | None:
    """The level-3 author list of an RDF answer, without nameless authors; ids stay aligned."""
    authors = [a for a in record.authors if a.surname.strip()]
    if not authors:
        return None
    people = tuple((a.surname, a.given_name or None) for a in authors)
    return _Cand(
        "scopus-meta",
        ref,
        [f"{surname}, {given}" if given else surname for surname, given in people],
        people=people,
        id_prefix=prefix,
        ids=tuple(a.author_id or None for a in authors),
    )


def _rdf_cands(record: RdfRecord, ref: str) -> dict[str, _Cand]:
    """The level-3 candidates of one RDF answer; a field the answer leaves empty has no entry.

    Affiliations keep their Scopus id and get no city and no country: the RDF carries none, and
    none is read from a name (#490 Decision 18).
    """
    prefix = f"cascade:{record.eid.removeprefix('2-s2.0-')}"
    out: dict[str, _Cand] = {}
    if authors := _rdf_author_cand(record, ref, prefix):
        out["authors"] = authors
    if any(_normalise_keyword_term(term) for term in record.keywords):
        out["keywords"] = _Cand("scopus-meta", ref, list(record.keywords))
    if record.affiliations:
        institutions = tuple((a.name, None, None, a.afid) for a in record.affiliations)
        out["affiliations"] = _Cand(
            "scopus-meta", ref, [], institutions=institutions, id_prefix=prefix
        )
    return out


def _fold_entry_by_view(
    acc: _Accumulator, view: str, record: Record, entry: dict[str, Any], ref: str
) -> Record:
    """Register what a search entry supplies for each provenance-tracked field; return its record.

    A COMPLETE entry supplies all four fields at level 1 (ADR 0041). A STANDARD entry supplies the
    record itself and only affiliations (level 2), and never an abstract, an author list or
    keywords, so the record that goes on to the level-1 rows is stripped of them (Decision 16).
    """
    record_id = record.record_id
    if view != "STANDARD":
        acc.level1[record_id] = _level1_cands(entry=entry, record=record, ref=ref)
        return record
    acc.level1[record_id] = {}
    cand = _standard_affiliation_cand(record, ref)
    if cand is not None:
        acc.cascade_affiliations.setdefault(record_id, {})[2] = cand
    return record.model_copy(
        update={
            "abstract": None,
            "authors": [],
            "affiliations": [],
            "author_keywords": [],
            "index_keywords": [],
        }
    )


def _as_naive_utc(moment: datetime) -> datetime:
    """Normalise a timestamp to naive UTC before it enters DuckDB.

    DuckDB's ``TIMESTAMP`` columns are timezone-naive. Handing one a
    timezone-*aware* datetime makes DuckDB convert it to the host's LOCAL time,
    so the same Layer 0 archive produces different stored values on different
    machines: a manifest recording ``09:00Z`` lands as ``09:00`` on a UTC runner
    and ``03:00`` on a UTC-6 workstation.

    That is not merely a golden-snapshot nuisance. It breaks S03-AC1 ("byte-stable
    checksums on the same Layer 0 input"), and it would break Stage 11's
    reproducibility criterion outright -- "a clean clone on a different machine
    reproduces ``numbers.json``" -- because every citation snapshot date would
    shift by the reader's UTC offset. Two researchers running identical code over
    identical data would publish different dates, with nothing to indicate why.

    Args:
        moment: A timestamp from the run manifest, aware or naive.

    Returns:
        The same instant as a naive datetime in UTC. A naive input is assumed to
        already be UTC and returned unchanged -- the manifest is written by
        prismabib itself, always in UTC.
    """
    if moment.tzinfo is None:
        return moment
    return moment.astimezone(UTC).replace(tzinfo=None)


def _load_search_run(acc: _Accumulator, raw_dir: Path, run_dir: Path) -> None:
    """Load one sealed Scopus search run, after a STANDARD run's raw pages match their digests.

    Raises:
        StoreError: If a raw page of a STANDARD run differs from its paging record.
    """
    view = RunManifest.model_validate_json(
        (run_dir / RUN_MANIFEST_FILENAME).read_text(encoding="utf-8")
    ).view
    if view == "STANDARD":
        verify_raw_pages(run_dir)
    _load_run(acc, raw_dir, run_dir)


def _load_run(acc: _Accumulator, raw_dir: Path, run_dir: Path) -> None:
    """Fold one sealed Layer 0 run directory into ``acc``.

    Args:
        acc: The in-progress load accumulator, mutated in place.
        raw_dir: The project's ``raw/`` directory.
        run_dir: The sealed run directory to load (a member of
            :func:`_sealed_run_dirs`'s return value).
    """
    manifest = RunManifest.model_validate_json(
        (run_dir / RUN_MANIFEST_FILENAME).read_text(encoding="utf-8")
    )
    acc.runs.append(
        (
            manifest.run_id,
            _as_naive_utc(manifest.started_at),
            manifest.query,
            manifest.view,
            manifest.total_results,
            manifest.payload_sha256,
            manifest.criteria_version,
        )
    )
    # Point-in-time snapshot date for every citation this run's entries
    # carry -- the run's own start, never the wall clock at load time. See
    # the module docstring's "Citation snapshots" section.
    retrieved_at = _as_naive_utc(manifest.started_at)

    for payload_file in manifest.payload_files:
        relative_payload_file = f"{manifest.run_id}/{payload_file}"

        for line_index, entry in _iter_page_entries(run_dir / payload_file):
            if entry.get("error") is not None:
                # Scopus's own placeholder for an empty result set
                # (`{"error": "Result set was empty"}`), not a record.
                continue
            acc.entries_seen += 1
            record_id = _record_id_from_entry(entry)
            if record_id is None:
                # No `eid`, so no record id: this entry cannot become a row in
                # `records` and cannot be keyed against one that already
                # exists. It is reported through the same channel as a failed
                # field parse (ADR 0012) -- it is the same outcome for the
                # corpus, a Layer 0 line that produced no record, and the
                # field would otherwise say "nothing skipped" for a load that
                # dropped a record.
                acc.malformed_entries.append(
                    (
                        manifest.run_id,
                        relative_payload_file,
                        line_index,
                        None,
                        _REASON_MISSING_EID,
                    )
                )
                logger.warning(
                    "store.load.entry_missing_eid",
                    run_id=manifest.run_id,
                    payload_file=payload_file,
                    line=line_index,
                )
                continue

            payload_ref = PayloadRef(path=raw_dir / relative_payload_file, line=line_index)
            cited_by_count = _cited_by_count_from_entry(entry)
            try:
                record = _record_from_entry(entry, record_id=record_id, payload_ref=payload_ref)
            # `prismabib.errors.ValidationError`, deliberately *not*
            # `pydantic.ValidationError`, and the difference is the whole line
            # between "skip this entry" and "abort this load".
            #
            # The only two raisers of the former are `_title_from_entry` and
            # `_cover_date_from_entry`: hand-written checks that Scopus sent a
            # field Scopus always sends. That is a defect in the captured
            # bytes, is confined to the one entry, and must not cost the other
            # thousands -- this aborted the whole load until a real capture hit
            # it, 1 record out of 1,945 with no `dc:title`, leaving the other
            # 1,944 unloadable with no way forward because Layer 0 is
            # immutable and re-capturing means a drifted index.
            #
            # A pydantic failure is the other thing. Every value handed to
            # `Record(...)` has already been read, coerced, and defaulted by
            # the `_*_from_entry` helpers above, so pydantic rejecting one
            # means *prismabib* built a record its own model forbids -- a
            # loader or model defect, not a bad entry. That is not confined to
            # one entry and would silently shrink every corpus it touched, so
            # it still aborts the load, loudly and without a partial store.
            # Skip what Layer 0 got wrong; abort on what prismabib got wrong.
            except ValidationError as exc:
                acc.malformed_entries.append(
                    (
                        manifest.run_id,
                        relative_payload_file,
                        line_index,
                        record_id,
                        _REASON_INVALID_FIELD,
                    )
                )
                logger.warning(
                    "store.load.malformed_entry_skipped",
                    run_id=manifest.run_id,
                    payload_file=payload_file,
                    line=line_index,
                    record_id=record_id,
                    reason=_REASON_INVALID_FIELD,
                    detail=str(exc),
                )
                if cited_by_count is not None:
                    # The citation count is present, parseable, and does not
                    # depend on the field that failed. If some other run
                    # loaded this record, discarding its count would turn a
                    # re-capture into a hole in the citation trend -- "5 as of
                    # January, nothing since" -- for a record that is in the
                    # store. Held back rather than written, because with no
                    # foreign keys in the schema a snapshot for a record no
                    # run loaded would be an orphan nothing would catch.
                    acc.pending_citation_snapshots[(record_id, retrieved_at)] = cited_by_count
                continue

            if cited_by_count is not None:
                acc.citation_snapshots[(record_id, retrieved_at)] = cited_by_count

            if record_id in acc.seen_record_ids:
                # Re-capture of a paper already loaded from an earlier run:
                # only the citation snapshot above is new; see the module
                # docstring's "Re-captured records" section.
                #
                # Counted here because here is the only place it is
                # observable. `records.run_id` keeps the *first* run that
                # loaded a record, so once the load finishes nothing in
                # Layer 1 can say how many runs a record appeared in. PRISMA
                # needs that number for its "duplicates removed before
                # screening" box, and deriving it as a remainder
                # (`identified - |S_raw|`) would make the flow diagram's
                # first equation an identity that cannot fail -- absorbing a
                # manifest that disagrees with the corpus, which is the one
                # defect BUILD_PLAN line 993 says the guard exists to catch.
                # Only a search finding a paper it has not already contributed
                # is a PRISMA duplicate. A refresh of the same query re-finding
                # its own results is not: `identified` counts each distinct
                # query once, so subtracting again would break equation 1.
                if (manifest.query, record_id) not in acc.counted_query_records:
                    acc.counted_query_records.add((manifest.query, record_id))
                    acc.cross_run_duplicates[manifest.run_id] = (
                        acc.cross_run_duplicates.get(manifest.run_id, 0) + 1
                    )
                continue
            acc.seen_record_ids.add(record_id)
            record = _fold_entry_by_view(
                acc, manifest.view, record, entry, f"{relative_payload_file}#{line_index}"
            )
            acc.doi_by_record_id[record_id] = record.doi
            acc.counted_query_records.add((manifest.query, record_id))

            venue_id = _venue_id_from_entry(entry, record.venue)
            acc.venues.setdefault(
                venue_id,
                (
                    venue_id,
                    record.venue.name,
                    record.venue.issn,
                    record.venue.eissn,
                    record.venue.venue_type,
                    record.venue.abbreviation,
                ),
            )

            acc.records.append(
                (
                    record_id,
                    manifest.run_id,
                    record.doi,
                    record.title,
                    record.abstract,
                    record.year,
                    record.cover_date,
                    record.doc_type,
                    record.language,
                    venue_id,
                    record.open_access,
                    relative_payload_file,
                    line_index,
                )
            )

            for position, author in enumerate(record.authors, start=1):
                if author.author_id is None:
                    # No stable Scopus author id to key on (e.g. the
                    # dc:creator-only fallback of _authors_from_entry).
                    # BUILD_PLAN modelling note 4 says to use Scopus ids
                    # as-is, never invent one, so this author simply has no
                    # authors/record_authors row.
                    continue
                acc.authors.setdefault(
                    author.author_id, (author.author_id, author.surname, author.given_name)
                )
                acc.record_authors.append((record_id, author.author_id, position))

            for affiliation in record.affiliations:
                if affiliation.afid is None:
                    continue
                acc.affiliations.setdefault(
                    affiliation.afid,
                    (affiliation.afid, affiliation.name, affiliation.city, affiliation.country),
                )
                acc.record_affiliations.append((record_id, affiliation.afid))

            for term in record.author_keywords:
                _accumulate_keyword(acc, record_id=record_id, raw_term=term, kind="author")
            # Unreachable today, and deliberately left that way rather than deleted or
            # excluded from coverage. `_record_from_entry` hardcodes `index_keywords=[]`
            # because the Search API's COMPLETE view does not carry indexed terms (see
            # the module docstring); they arrive only via the Abstract Retrieval API,
            # which `prismabib.capture.enrich` now calls (ADR 0011/0018) but only ever
            # to read subject areas out of, not indexed keywords, so this stays
            # unreachable. The `keywords.kind` column already models `"index"`, so
            # this loop is the correct code waiting on its data source -- a
            # `# pragma: no cover` would hide that it is dormant, and deleting it would
            # leave a future stage to rediscover the requirement.
            for term in record.index_keywords:
                _accumulate_keyword(acc, record_id=record_id, raw_term=term, kind="index")

            # A rare, currently-unobserved search entry carrying its own
            # `subject-area` array (see the module docstring). Superseded outright by
            # any Abstract Retrieval observation of the same record --
            # `_finalise_subject_areas` applies `acc.abstract_subject_areas` over
            # this set once every run has been folded in.
            for area_code in record.subject_areas:
                acc.subject_areas.add((record_id, area_code))


def _load_abstract_run(acc: _Accumulator, run_dir: Path) -> None:
    """Fold one sealed Layer 0 abstract-retrieval run directory into ``acc`` (ADR 0018).

    Args:
        acc: The in-progress load accumulator, mutated in place. Must
            already reflect every search run -- ``acc.seen_record_ids`` is
            how a record this run covers is checked against ``records``.
        run_dir: The sealed abstract run directory to load (a member of
            :func:`_sealed_abstract_run_dirs`'s return value). Unlike
            :func:`_load_run`, no project-relative ``raw_dir`` is needed:
            neither ``abstract_runs`` nor ``record_subject_area_coverage``
            carries a payload provenance column (see ``schema.sql``), so
            there is no ``PayloadRef`` to build here.

    Writes no ``runs`` row: an abstract run identifies no record (ADR 0011 /
    ADR 0018's "``runs`` gains no row"). For every record this run describes
    that *is* in ``acc.seen_record_ids``, appends one
    ``record_subject_area_coverage`` row and, for the two statuses that
    reflect a successful fetch (``"assigned"``/``"none_assigned"``), records
    this run's codes as the current winner in ``acc.abstract_subject_areas``
    -- later calls (for a later-sorted run) simply overwrite that entry, so
    "the later run wins" falls out of traversal order
    (:func:`_sealed_abstract_run_dirs`) with no explicit comparison. A
    record this run describes that is *not* in ``acc.seen_record_ids`` is
    added to ``acc.unmatched_abstract_record_ids`` instead and contributes
    no row at all.
    """
    manifest = AbstractRunManifest.model_validate_json(
        (run_dir / RUN_MANIFEST_FILENAME).read_text(encoding="utf-8")
    )
    acc.abstract_runs.append(
        (
            manifest.run_id,
            _as_naive_utc(manifest.started_at),
            _as_naive_utc(manifest.finished_at),
            manifest.endpoint,
            manifest.view,
            manifest.records_requested,
            manifest.records_fetched,
            manifest.payload_sha256,
            manifest.client_version,
            manifest.criteria_version,
        )
    )

    # record_id -> (status, area codes) this run's payload lines observed.
    # A record id repeated across this run's own payload lines is not
    # expected in a real capture (each record is requested once) but is not
    # assumed; a repeat simply resolves to whichever line this run's own
    # file/line iteration visits last, deterministically.
    observed: dict[str, tuple[str, frozenset[str]]] = {}
    for payload_file in manifest.payload_files:
        for _, entry in _iter_page_entries(run_dir / payload_file):
            coredata = _coredata_from_abstract_payload(entry)
            if coredata is None:
                logger.warning(
                    "store.load.abstract_entry_missing_coredata",
                    run_id=manifest.run_id,
                    payload_file=payload_file,
                )
                continue
            record_id = _record_id_from_entry(coredata)
            if record_id is None:
                logger.warning(
                    "store.load.abstract_entry_missing_eid",
                    run_id=manifest.run_id,
                    payload_file=payload_file,
                )
                continue
            codes = frozenset(_subject_areas_from_abstract_payload(entry))
            observed[record_id] = ("assigned" if codes else "none_assigned", codes)

    # `AbstractUnavailable` entries with reason "not_found"/"not_entitled" have no
    # payload line at all -- there was nothing to fetch, so `observed` above never
    # sees them. "no_subject_areas" is deliberately skipped here: its payload line
    # *is* written (`AbstractUnavailableReason`'s docstring), so it is already
    # `observed` above with status "none_assigned"; consulting `unavailable` for it
    # too would be redundant confirmation, not additional information. The two
    # reasons handled here are exactly `record_subject_area_coverage.status`'s two
    # non-"assigned"/"none_assigned" values (ADR 0018's closed vocabulary), so no
    # translation is needed.
    for unavailable in manifest.unavailable:
        if unavailable.reason == "no_subject_areas":
            continue
        observed[unavailable.record_id] = (unavailable.reason, frozenset())

    _record_subject_observations(acc, manifest.run_id, observed)


_SUBJECT_SUCCESS: Final = ("assigned", "none_assigned")


def _record_subject_observations(
    acc: _Accumulator, run_id: str, observed: Mapping[str, tuple[str, frozenset[str]]]
) -> None:
    """Write one run's coverage rows and make its successful answers the current winners.

    Args:
        acc: The accumulator.
        run_id: The abstract run or RDF cascade run the answers belong to.
        observed: record_id -> (coverage status, ASJC codes), one answer per record.
    """
    for record_id, (status, codes) in observed.items():
        if record_id not in acc.seen_record_ids:
            # Described by this abstract run, but no search run ever loaded it
            # into `records` -- nothing to attach a coverage or subject-area row
            # to. Counted, not silently dropped (BUILD_PLAN §5 risk 8).
            acc.unmatched_abstract_record_ids.add(record_id)
            continue
        acc.record_subject_area_coverage.append((record_id, run_id, status))
        if status in _SUBJECT_SUCCESS:
            # A "not_found"/"not_entitled" run observed no new data about this
            # record's subject areas and must not erase an earlier run's real
            # observation, so only the two successful statuses reach here.
            acc.abstract_subject_areas[record_id] = codes


def _finalise_subject_areas(acc: _Accumulator) -> None:
    """Apply Abstract Retrieval subject-area data over ``subject_areas`` (ADR 0018).

    Args:
        acc: The accumulator, after every sealed run -- search and abstract
            alike -- has been folded in. ``acc.subject_areas`` is replaced
            in place; ``acc.abstract_subject_areas`` is left untouched (it
            is not written anywhere else, but mutating it here would make
            this function's idempotency dependent on call order).

    A record with a winning entry in ``acc.abstract_subject_areas`` (already
    resolved to the latest covering run's codes by :func:`_load_abstract_run`)
    has *every* existing ``subject_areas`` row for it -- whether contributed
    by a rare search entry that happened to carry its own ``subject-area``
    array, or by an earlier abstract run -- replaced by that winning set,
    which may be empty (``"none_assigned"``: Scopus was asked and assigned
    none, which is not the same as no data at all; that distinction survives
    only in ``record_subject_area_coverage`` for such a record, never in
    ``subject_areas`` itself, which has no way to represent "asked, got
    nothing" as opposed to "never asked").
    """
    if not acc.abstract_subject_areas:
        return
    overridden = acc.abstract_subject_areas.keys()
    kept = {
        (record_id, area_code)
        for record_id, area_code in acc.subject_areas
        if record_id not in overridden
    }
    replaced = {
        (record_id, area_code)
        for record_id, codes in acc.abstract_subject_areas.items()
        for area_code in codes
    }
    acc.subject_areas = kept | replaced


_OpenAlexIndex = tuple[dict[str, list[str]], dict[tuple[str, int], list[str]]]


def _openalex_record_index(acc: _Accumulator) -> _OpenAlexIndex:
    """Index loaded records by normalised DOI and by (normalised title, year) (ADR 0028 Decision 4)."""
    by_doi: dict[str, list[str]] = {}
    by_title: dict[tuple[str, int], list[str]] = {}
    for row in acc.records:
        record_id, doi, title, year = row[0], row[2], row[3], row[5]
        if doi:
            by_doi.setdefault(_openalex.normalise_doi(doi), []).append(record_id)
        if title and year is not None:
            by_title.setdefault((normalise_title(title), year), []).append(record_id)
    return by_doi, by_title


def _openalex_body_works(body: Any) -> list[dict[str, Any]] | None:
    """The works in a 200 body: its ``results`` list, or the body itself for a single lookup."""
    if isinstance(body, dict) and isinstance(body.get("results"), list):
        return [w for w in body["results"] if isinstance(w, dict)]
    if isinstance(body, dict) and "id" in body:
        return [body]
    return None


def _openalex_legacy_title_key(title: str) -> str:
    """OpenAlex's title key before the shared normaliser (lowercase, delete ``P*``, keep accents).

    Used only to verify sealed runs captured under that rule; nothing is written with it.
    """
    kept = "".join(c for c in title.lower() if not unicodedata.category(c).startswith("P"))
    return " ".join(kept.split())


def _legacy_title_outcome(
    works: list[dict[str, Any]], title: str, year: int
) -> tuple[str, str | None, list[str]]:
    """The ``(outcome, openalex_id, absent_fields)`` the legacy title rule would have stored."""
    wanted = _openalex_legacy_title_key(title)
    for work in map(_openalex.parse_work, works):
        if (
            work.title
            and work.publication_year == year
            and _openalex_legacy_title_key(work.title) == wanted
        ):
            absent = [n for n, o in _openalex.field_outcomes(work).items() if o.outcome == "absent"]
            return "value", work.openalex_id, absent
    return "not_found", None, []


def _check_openalex_outcome(
    run_id: str,
    request: OpenAlexRequest,
    outcome: OpenAlexOutcome,
    works: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Recompute one manifest outcome from the stored bytes; raise if they disagree (ADR 0031 Decision 4).

    Matching and the absent-field list come from the capture's own
    :func:`~prismabib.sources.openalex.lookup_outcome`, so the writer and the
    loader cannot drift. A title outcome is also accepted if the legacy title
    rule (:func:`_openalex_legacy_title_key`) derives it, so a run sealed before
    the shared normaliser still loads; the new rule is tried first. A ``refused``
    outcome has no body to recompute.

    Returns:
        The matched work's raw dict for a ``value`` outcome, else ``None``. The
        work is the one the manifest names by ``openalex_id``, not a re-derived match.
    """
    if outcome.outcome == "refused":
        return None
    identifier = outcome.identifier
    acceptable: list[tuple[str, str | None, list[str]]] = []
    if isinstance(identifier, OpenAlexTitle):
        found, absent = _openalex.lookup_outcome(
            (_openalex.parse_work(w) for w in works), title=identifier.title, year=identifier.year
        )
        acceptable.append(
            ("value", found.openalex_id, absent) if found else ("not_found", None, [])
        )
        acceptable.append(_legacy_title_outcome(works, identifier.title, identifier.year))
    else:
        found, absent = _openalex.lookup_outcome(
            (_openalex.parse_work(w) for w in works), doi=identifier
        )
        acceptable.append(
            ("value", found.openalex_id, absent) if found else ("not_found", None, [])
        )
    if (outcome.outcome, outcome.openalex_id, outcome.absent_fields) not in acceptable:
        raise StoreError(
            f"OpenAlex run {run_id} request {request.index}: the manifest outcome for "
            f"{identifier!r} disagrees with the stored response bytes."
        )
    if outcome.outcome != "value":
        return None
    return next(w for w in works if w.get("id") == outcome.openalex_id)


def _load_openalex_run(acc: _Accumulator, run_dir: Path, index: _OpenAlexIndex) -> None:
    """Fold one sealed OpenAlex run into ``acc`` (ADR 0031 Decisions 4, 7, 8, 9).

    Writes no ``runs`` row and creates no record: a work attaches only to a
    record a search run already loaded (a DOI equal to the record's, else the
    same normalised title and year). For each attached record whose ``keywords``
    outcome is a ``value``, the run's topic names replace any earlier run's;
    ``absent``, ``not_found`` and ``refused`` outcomes leave earlier values alone.
    The manifest's outcomes are recomputed from the stored bytes and a mismatch
    raises :class:`StoreError`. A blank response file (the capture's form of an
    empty body) means "no works".

    Args:
        acc: The accumulator, already holding every search run's records.
        run_dir: A sealed run from :func:`_sealed_openalex_run_dirs`.
        index: :func:`_openalex_record_index` of ``acc``.
    """
    by_doi, by_title = index
    try:
        manifest = OpenAlexRunManifest.model_validate_json(
            (run_dir / RUN_MANIFEST_FILENAME).read_text(encoding="utf-8")
        )
    except ValueError as exc:  # pydantic's ValidationError is a ValueError
        raise StoreError(f"OpenAlex run {run_dir.name} has an unreadable manifest: {exc}") from exc
    run_id = manifest.run_id

    for request in manifest.requests:
        relative_file = f"{OPENALEX_DIRNAME}/{run_id}/{request.file}"
        works: list[dict[str, Any]] = []
        if request.http_status == 200:
            text = (run_dir / request.file).read_text(encoding="utf-8").strip()
            try:
                parsed = _openalex_body_works(json.loads(text)) if text else []
            except (ValueError, RecursionError):  # a 100000-deep body recurses json out
                parsed = None
            if parsed is None:
                acc.malformed_entries.append(
                    (run_id, relative_file, 0, None, _REASON_MALFORMED_OPENALEX_BODY)
                )
                logger.warning(
                    "store.load.openalex_body_malformed", run_id=run_id, file=request.file
                )
                continue
            works = parsed
        for outcome in request.outcomes:
            work = _check_openalex_outcome(run_id, request, outcome, works)
            if work is None:
                continue
            identifier = outcome.identifier
            if isinstance(identifier, OpenAlexTitle):
                key = (normalise_title(identifier.title), identifier.year)
                targets = by_title.get(key, [])
            else:
                targets = by_doi.get(_openalex.normalise_doi(identifier), [])
            if not targets:
                acc.unmatched_openalex_identifiers.add(str(identifier))
                continue
            ref = f"{relative_file}#{work.get('id')}"
            cands = _openalex_cands(work, ref, outcome.absent_fields)
            names = tuple(t.name for t in _openalex.topics_to_keywords(_openalex.parse_work(work)))
            for record_id in targets:
                # Per field, a newer `absent` leaves an older value alone (Decision 3, "Which
                # sealed run wins").
                acc.openalex_fields.setdefault(record_id, {}).update(cands)
                if "keywords" not in outcome.absent_fields:
                    acc.openalex_topics[record_id] = names


def _finalise_openalex_topics(acc: _Accumulator) -> None:
    """Accumulate the winning topics as ``openalex-topic`` keywords (ADR 0030 Decision 3).

    Runs after every Scopus keyword is accumulated, so an author keyword's
    ``term_raw`` wins over a topic with the same normalised term. Records are
    visited in sorted order and each record's topics sorted by normalised name,
    so a topic-only term's first-seen ``term_raw`` does not depend on OpenAlex's
    array order.
    """
    for record_id in sorted(acc.openalex_topics):
        names = sorted(
            acc.openalex_topics[record_id], key=lambda n: (_normalise_keyword_term(n), n)
        )
        for raw in names:
            _accumulate_keyword(acc, record_id=record_id, raw_term=raw, kind=_openalex.KEYWORD_KIND)


def _sealed_openalex_search_run_dirs(raw_dir: Path) -> list[Path]:
    """List every sealed run under ``raw/openalex-search/``, oldest first (ADR 0042 Decision 4).

    ``manifest.json`` is the seal. A directory without one is unsealed, and a ``progress.json``
    with ``discarded: true`` never has one, so neither is read. Sorted by run id.
    """
    search_dir = raw_dir / OPENALEX_SEARCH_DIRNAME
    if not search_dir.is_dir():
        return []
    return sorted(
        (entry for entry in search_dir.iterdir() if entry.is_dir() and is_sealed(entry)),
        key=lambda path: path.name,
    )


def _search_results(path: Path, name: str, request: OpenAlexSearchRequest) -> list[Any]:
    """The ``results`` array of one stored search response, checked against its manifest entry.

    Raises:
        StoreError: If the file is missing, its bytes do not match the manifest digest, it is not a
            body with a ``results`` list, or the list is not ``request.result_count`` long. A sealed
            run was a 200 with a list on every page and every digest recorded, so each is a defect
            in Layer 0 (a cut or edited page must not rebuild silently).
    """
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise StoreError(f"OpenAlex search response {name} cannot be read: {exc}") from exc
    if sha256(data).hexdigest() != request.sha256:
        raise StoreError(
            f"OpenAlex search response {name} does not match its manifest digest; re-capture "
            "the run (Layer 0 is never edited). If the project's raw/ is under git, check "
            "line-ending conversion such as core.autocrlf, which rewrites the bytes the digest "
            "covers."
        )
    try:
        body = json.loads(data.decode("utf-8").strip())
    except (ValueError, RecursionError) as exc:
        raise StoreError(f"OpenAlex search response {name} cannot be read: {exc}") from exc
    results = body.get("results") if isinstance(body, dict) else None
    if not isinstance(results, list):
        raise StoreError(f"OpenAlex search response {name} has no 'results' list.")
    if len(results) != request.result_count:
        raise StoreError(
            f"OpenAlex search response {name} holds {len(results)} works but its manifest "
            f"result count is {request.result_count}; re-capture the run."
        )
    return results


def _note_search_values(member: _SearchMember, work: SearchWork, ref: str) -> None:
    """Record ``work`` as the newest source of every field it holds a value for."""
    holds = {
        "abstract": work.abstract is not None,
        "authors": bool(work.authors),
        "affiliations": bool(work.affiliations),
        "keywords": any(_normalise_keyword_term(t) for t in work.topics),
    }
    member.latest.update({name: (work, ref) for name, has in holds.items() if has})


def _load_openalex_search_run(acc: _Accumulator, run_dir: Path) -> None:
    """Fold one sealed OpenAlex search run into ``acc`` (ADR 0042 Decision 5).

    Only the earliest sealed run of a ``query_key`` admits members and counts duplicates. A later
    run of the same key (a refresh) updates the field values and adds a citation snapshot for the
    works that are already members, and nothing else. Within the earliest run each occurrence of a
    work is exactly one of: loaded, a duplicate (its OpenAlex id, or its DOI, is already held:
    DOI first, OQ-16) or malformed (no id, no title), so that the manifests' ``total_count`` less
    the measured duplicates and the unloadable works is the number of rows loaded.

    Raises:
        StoreError: On an unreadable manifest, one sealed without ``total_count``, or a response
            file that is missing or is not a search body.
    """
    try:
        manifest = OpenAlexSearchRunManifest.model_validate_json(
            (run_dir / RUN_MANIFEST_FILENAME).read_text(encoding="utf-8")
        )
    except ValueError as exc:
        raise StoreError(
            f"OpenAlex search run {run_dir.name} has an unreadable manifest: {exc}"
        ) from exc
    if manifest.total_count is None:
        raise StoreError(f"OpenAlex search run {run_dir.name} was sealed without a total_count.")
    run_id = manifest.run_id
    acc.openalex_search_runs.append(
        (run_id, manifest.query_key, manifest.query, manifest.total_count, manifest.works_captured)
    )
    earliest = manifest.query_key not in acc.openalex_query_keys
    acc.openalex_query_keys.add(manifest.query_key)

    duplicates = 0
    for request in sorted(manifest.requests, key=lambda r: r.index):
        relative_file = f"{OPENALEX_SEARCH_DIRNAME}/{run_id}/{request.file}"
        retrieved_at = _as_naive_utc(request.retrieved_at)
        page = _search_results(run_dir / request.file, relative_file, request)
        for index, raw in enumerate(page):
            entry = raw if isinstance(raw, dict) else {}
            if earliest:
                acc.openalex_works_seen += 1
            try:
                work = parse_search_work(entry)
            # A hostile or odd shape is one malformed work, not a failed build: a string where
            # an object belongs raises AttributeError, a null where a position belongs TypeError.
            except (ValidationError, AttributeError, TypeError) as exc:
                if earliest:
                    raw_doi = entry.get("doi")
                    doi = _openalex.normalise_doi(raw_doi) if isinstance(raw_doi, str) else None
                    acc.openalex_malformed.append(
                        (run_id, relative_file, index, work_id(entry), doi or None)
                    )
                    logger.warning(
                        "store.load.openalex_search_work_malformed",
                        run_id=run_id,
                        file=request.file,
                        index=index,
                        detail=str(exc),
                    )
                continue
            ref = f"{relative_file}#{work.openalex_id}"
            member = acc.openalex_works.get(work.record_id)
            if not earliest:
                if member is not None:
                    _note_search_values(member, work, ref)
                    if work.cited_by_count is not None:
                        acc.citation_snapshots[(work.record_id, retrieved_at)] = work.cited_by_count
                continue
            if member is not None or (work.doi is not None and work.doi in acc.openalex_dois):
                duplicates += 1
                continue
            member = _SearchMember(work, run_id, relative_file, index, retrieved_at)
            _note_search_values(member, work, ref)
            acc.openalex_works[work.record_id] = member
            if work.doi is not None:
                acc.openalex_dois.add(work.doi)
            if work.cited_by_count is not None:
                acc.citation_snapshots[(work.record_id, retrieved_at)] = work.cited_by_count
    if duplicates:
        acc.cross_run_duplicates[run_id] = duplicates


def _settle_malformed_search_works(acc: _Accumulator) -> None:
    """Classify each malformed search work once every member of every query is known.

    A malformed copy of a work whose OpenAlex id, or DOI, is already a member is a duplicate of it
    (counted in ``run_duplicates`` for its run), not a loss, so ADR 0033's equation 1 closes. Any
    other malformed work is a ``malformed_entries`` row. Settling after all runs makes the result
    independent of which query or page came first; a work with neither id nor DOI never matches.

    ``_unloadable_count`` counts a lost id once, whatever the number of rows, while ``identified``
    counts every occurrence. So the first malformed occurrence of an id that no member holds is the
    loss (``lost``), and each further occurrence of it is a duplicate. A work with no id is counted
    per row by the NULL-id clause, so it needs no such bookkeeping.
    """
    lost: set[str] = set()
    for run_id, relative_file, index, openalex_id, doi in acc.openalex_malformed:
        if (
            (openalex_id is not None and f"openalex:{openalex_id}" in acc.openalex_works)
            or (openalex_id is not None and openalex_id in lost)
            or (doi is not None and doi in acc.openalex_dois)
        ):
            acc.cross_run_duplicates[run_id] = acc.cross_run_duplicates.get(run_id, 0) + 1
            continue
        if openalex_id is not None:
            lost.add(openalex_id)
        acc.malformed_entries.append(
            (
                run_id,
                relative_file,
                index,
                f"openalex:{openalex_id}" if openalex_id else None,
                REASON_MALFORMED_SEARCH_WORK,
            )
        )


def _finalise_openalex_search(acc: _Accumulator) -> None:
    """Turn the admitted search works into rows of ``openalex_records`` and the tables beside it.

    Members are visited in ``record_id`` order, so a first-seen name in ``authors`` or
    ``affiliations`` does not depend on the order of the runs. The keyword rows are written by
    :func:`_finalise_openalex_topics`, from ``acc.openalex_topics``. A work with no mapped subfield
    has no ``subject_areas`` row and the coverage status ``none_assigned`` (OQ-7); a mapped work is
    ``assigned``. The coverage row's ``run_id`` is ``query_run_id``.
    """
    unmapped: dict[str, int] = {}
    for record_id in sorted(acc.openalex_works):
        member = acc.openalex_works[record_id]
        work = member.work
        for code in set(work.unmapped_countries):
            unmapped[code] = unmapped.get(code, 0) + 1
        # Known to the full-text fold (and its publisher attribution), as a Scopus record is.
        acc.seen_record_ids.add(record_id)
        acc.doi_by_record_id[record_id] = work.doi
        cells: list[Any] = []
        for field_name in _FIELDS:
            latest = member.latest.get(field_name)
            if latest is None:
                cells += ["unavailable", 0, "unavailable", None]
                continue
            source = _openalex.KEYWORD_KIND if field_name == "keywords" else "openalex"
            cells += [source, _LEVELS[source], "value", latest[1]]
        abstract = member.latest.get("abstract")
        acc.openalex_rows.append(
            (
                record_id,
                work.openalex_id,
                work.doi,
                work.title,
                abstract[0].abstract if abstract else None,
                work.year,
                work.doc_type,
                None,  # language is never derived (ADR 0032 Decision 2)
                work.venue_type,
                work.venue_name,
                member.payload_file,
                member.payload_line,
                member.run_id,
                *cells,
                member.retrieved_at,
            )
        )
        if (authors := member.latest.get("authors")) is not None:
            for position, (author_id, surname, given) in enumerate(authors[0].authors, start=1):
                acc.authors.setdefault(author_id, (author_id, surname, given))
                acc.record_authors.append((record_id, author_id, position))
        if (affiliations := member.latest.get("affiliations")) is not None:
            for afid, name, country in affiliations[0].affiliations:
                acc.affiliations.setdefault(afid, (afid, name, None, country))
                acc.record_affiliations.append((record_id, afid))
        if (keywords := member.latest.get("keywords")) is not None:
            acc.openalex_topics[record_id] = keywords[0].topics
        if work.subject_code is not None:
            acc.subject_areas.add((record_id, work.subject_code))
        acc.record_subject_area_coverage.append(
            (record_id, member.run_id, "none_assigned" if work.subject_code is None else "assigned")
        )
    # Once per code per build, never per work: a code outside ISO 3166-1 (`UK`, `EU`) is skipped.
    for code in sorted(unmapped):
        logger.warning("openalex_search.unmapped_country_code", code=code, works=unmapped[code])


def _sealed_cascade_run_dirs(raw_dir: Path) -> list[Path]:
    """List every sealed Scopus cascade run under ``raw/scopus-cascade/``, oldest first (ADR 0041).

    A run is sealed by ``manifest.json`` alone. ``progress.json`` marks an interrupted run and is
    never read here: a run with both is not discovered by it, and one with only it is not a run.
    Returns ``[]`` if the directory does not exist.
    """
    cascade_dir = raw_dir / SCOPUS_CASCADE_DIRNAME
    if not cascade_dir.is_dir():
        return []
    candidates = [entry for entry in cascade_dir.iterdir() if entry.is_dir() and is_sealed(entry)]
    return sorted(candidates, key=lambda path: path.name)


def _cascade_institutions(raw: Any) -> tuple[_Institution, ...]:
    """The affiliations of one STANDARD entry or META body as institution rows (no duplicates)."""
    rows: list[_Institution] = []
    seen: set[str] = set()
    for item in _as_list(raw):
        if not isinstance(item, Mapping):
            continue
        afid = _optional_str(item.get("afid") or item.get("@id"))
        if afid is not None:
            if afid in seen:
                continue
            seen.add(afid)
        country = _optional_str(item.get("affiliation-country"))
        rows.append(
            (
                _optional_str(item.get("affilname")) or "",
                _optional_str(item.get("affiliation-city")),
                normalise_country(country)[0] if country else None,
                afid,
            )
        )
    return tuple(rows)


def _require_cascade_opt_in(manifest: CascadeRunManifest) -> None:
    """A run sealed without the opt-in is refused, unless the Search view triggered it (#490)."""
    if not opt_in_accepted(manifest.fallback_opt_in, manifest.trigger):
        raise StoreError(
            f"Cascade run {manifest.run_id} was sealed with fallback_opt_in false; a run of this "
            "kind needs the opt-in (ADR 0041 Decision 6)."
        )


def _verify_cascade_payload(run_dir: Path, manifest: CascadeRunManifest) -> None:
    """Refuse a run whose files do not match its sealed payload digest; once per run (#490).

    Raises:
        StoreError: If the run's payload digest is not the sealed one.
    """
    if payload_sha256(run_dir, manifest.payload_files) != manifest.payload_sha256:
        raise StoreError(
            f"Cascade run {manifest.run_id} does not match its sealed payload digest; "
            "a stored file was altered."
        )


def _verified_cascade_bytes(
    run_dir: Path, manifest: CascadeRunManifest, request: CascadeRequest
) -> bytes:
    """The stored bytes of one response, refused unless they match the sealed digest (#490).

    Raises:
        StoreError: If the file's digest is not the sealed one.
    """
    data = (run_dir / request.file).read_bytes()
    if sha256(data).hexdigest() != request.sha256:
        raise StoreError(
            f"Cascade run {manifest.run_id} file {request.file} does not match its sealed "
            "digest; the stored bytes were altered."
        )
    return data


def _fold_rdf_answer(acc: _Accumulator, relative_file: str, identifier: str, data: bytes) -> None:
    """Attach what one readable RDF answer holds to the record it describes (#490 Decision 17).

    A field the answer leaves empty changes nothing, so a later answer never erases an earlier
    one. An answer for a record no search run loaded is ignored.
    """
    record_id = f"scopus:2-s2.0-{identifier}"
    if record_id not in acc.seen_record_ids:
        return
    cands = _rdf_cands(parse_rdf(data, f"2-s2.0-{identifier}"), f"{relative_file}#{identifier}")
    if "affiliations" in cands:
        acc.cascade_affiliations.setdefault(record_id, {})[3] = cands.pop("affiliations")
    acc.rdf_fields.setdefault(record_id, {}).update(cands)


def _accumulate_rdf_keywords(acc: _Accumulator) -> None:
    """Write the winning RDF author keywords, before topics so a Scopus ``term_raw`` wins."""
    for record_id in sorted(acc.rdf_fields):
        cand = acc.rdf_fields[record_id].get("keywords")
        for raw in cand.value if cand else ():
            _accumulate_keyword(acc, record_id=record_id, raw_term=raw, kind="author")


def _rdf_subject_answer(request: CascadeRequest, data: bytes) -> tuple[str, frozenset[str]] | None:
    """The coverage status and ASJC codes of one RDF answer, or ``None`` when it writes no row.

    A malformed answer is not covered. A 404 retracted by the 404 stop is stored as ``refused``
    with status 404: it was not answered either (#490 Decisions 24, 25 and 27).
    """
    outcome = request.outcomes[0].outcome
    if outcome == "malformed" or (outcome == "refused" and request.http_status == 404):
        return None
    if outcome == "refused":
        return "not_entitled", frozenset()
    if outcome == "not_found":
        return "not_found", frozenset()
    codes = frozenset(
        filter(None, parse_rdf(data, f"2-s2.0-{request.identifiers[0]}").subject_codes)
    )
    return ("assigned" if codes else "none_assigned"), codes


def _note_subject_answer(
    observed: dict[str, tuple[str, frozenset[str]]],
    record_id: str,
    answer: tuple[str, frozenset[str]],
) -> None:
    """Keep one answer per record in a run: a success is never replaced by a refusal."""
    held = observed.get(record_id)
    if held is None or held[0] not in _SUBJECT_SUCCESS or answer[0] in _SUBJECT_SUCCESS:
        observed[record_id] = answer


def _load_rdf_cascade_run(acc: _Accumulator, run_dir: Path, manifest: CascadeRunManifest) -> None:
    """Check one sealed RDF cascade run against its bytes and fold its values (#490 Decision 17).

    A 200 answer that could not be read is a malformed entry, and the build goes on. Each answer
    for a loaded record also writes its subject-area coverage row (#490 Decision 27).

    Raises:
        StoreError: On altered bytes, or outcomes that disagree with the stored bytes.
    """
    observed: dict[str, tuple[str, frozenset[str]]] = {}
    for request in manifest.requests:
        data = _verified_cascade_bytes(run_dir, manifest, request)
        expected = rdf_outcomes(request.identifiers[0], request.http_status, data)
        if not rdf_outcomes_agree(request, expected):
            raise StoreError(
                f"Cascade run {manifest.run_id} request {request.index}: the manifest outcomes "
                "disagree with the stored response bytes."
            )
        if expected[0].outcome == "malformed":
            relative_file = f"{SCOPUS_CASCADE_DIRNAME}/{manifest.run_id}/{request.file}"
            acc.malformed_entries.append(
                (manifest.run_id, relative_file, 0, None, _REASON_MALFORMED_CASCADE_BODY)
            )
            logger.warning(
                "store.load.cascade_body_malformed", run_id=manifest.run_id, file=request.file
            )
        elif expected[0].outcome == "value":
            relative_file = f"{SCOPUS_CASCADE_DIRNAME}/{manifest.run_id}/{request.file}"
            _fold_rdf_answer(acc, relative_file, request.identifiers[0], data)
        record_id = f"scopus:2-s2.0-{request.identifiers[0]}"
        answer = _rdf_subject_answer(request, data)
        if answer is not None and record_id in acc.seen_record_ids:
            _note_subject_answer(observed, record_id, answer)
    # Once per run, after the loop: an altered request file is named by its own digest check first.
    _verify_cascade_payload(run_dir, manifest)
    _record_subject_observations(acc, manifest.run_id, observed)


def _load_cascade_run(acc: _Accumulator, run_dir: Path, index: _OpenAlexIndex) -> None:
    """Fold one sealed Scopus cascade run into ``acc`` (ADR 0041 Decisions 3 and 6).

    Writes no ``runs`` row and creates no record. Every outcome in the manifest is recomputed
    from the stored bytes with the capture's own ``_outcomes`` and a disagreement raises
    :class:`StoreError`. A ``value`` outcome attaches the entry's affiliations to the records
    it names: level 2 by normalised DOI, level 3 by Scopus id. The latest sealed run with a
    ``value`` wins, and a newer ``absent``, ``not_found`` or ``refused`` never replaces it.

    Raises:
        StoreError: On an unreadable manifest, a run sealed without ``fallback_opt_in``, or an
            outcome that disagrees with the stored bytes.
    """
    by_doi, _ = index
    try:
        manifest = CascadeRunManifest.model_validate_json(
            (run_dir / RUN_MANIFEST_FILENAME).read_text(encoding="utf-8")
        )
    except ValueError as exc:
        raise StoreError(f"Cascade run {run_dir.name} has an unreadable manifest: {exc}") from exc
    run_id = manifest.run_id
    _require_cascade_opt_in(manifest)
    if manifest.response_media_type == RDF_MEDIA_TYPE:
        _load_rdf_cascade_run(acc, run_dir, manifest)
        return
    for request in manifest.requests:
        relative_file = f"{SCOPUS_CASCADE_DIRNAME}/{run_id}/{request.file}"
        data = (run_dir / request.file).read_bytes()
        try:
            expected = _outcomes(
                request.view, request.identifiers, request.http_status, data, request.file
            )
        except ValidationError as exc:
            raise StoreError(f"Cascade run {run_id} request {request.index}: {exc}") from exc
        if request.http_status == 200 and not expected:
            acc.malformed_entries.append(
                (run_id, relative_file, 0, None, _REASON_MALFORMED_CASCADE_BODY)
            )
            logger.warning("store.load.cascade_body_malformed", run_id=run_id, file=request.file)
            continue
        if expected != request.outcomes:
            raise StoreError(
                f"Cascade run {run_id} request {request.index}: the manifest outcomes disagree "
                "with the stored response bytes."
            )
        if request.http_status != 200:
            continue  # refused or not_found: no body to read
        body = json.loads(data)  # `_outcomes` parsed it, so this cannot fail
        entries: dict[str, Mapping[str, Any]] = {}
        if request.view == "META":
            record = body["abstracts-retrieval-response"]
            entries[request.identifiers[0]] = record
        else:
            results = body.get("search-results", {})
            for entry in _as_list(results.get("entry")):
                if isinstance(entry, Mapping) and isinstance(entry.get("prism:doi"), str):
                    entries[_openalex.normalise_doi(entry["prism:doi"])] = entry
        for outcome in request.outcomes:
            if outcome.outcome != "value":
                continue
            entry = entries[outcome.identifier]
            if request.view == "META":
                source, level = "scopus-meta", 3
                record_id = f"scopus:2-s2.0-{outcome.identifier}"
                targets = [record_id] if record_id in acc.seen_record_ids else []
                coredata = entry.get("coredata")
                ref_id = (_entry_ref(coredata) if isinstance(coredata, Mapping) else None) or (
                    outcome.identifier
                )
            else:
                source, level = "scopus-standard", 2
                targets = by_doi.get(outcome.identifier, [])
                ref_id = _entry_ref(entry) or f"doi:{outcome.identifier}"
            institutions = _cascade_institutions(entry.get("affiliation"))
            cand = _Cand(
                source,
                f"{relative_file}#{ref_id}",
                sorted({i[2] for i in institutions if i[2]}),
                institutions=institutions,
                id_prefix=f"cascade:{ref_id}",
            )
            for record_id in targets:
                acc.cascade_affiliations.setdefault(record_id, {})[level] = cand


def _openalex_cands(work: dict[str, Any], ref: str, absent: Sequence[str]) -> dict[str, _Cand]:
    """The level-4 candidates of one OpenAlex work, for every field its outcome holds a value for.

    Authors carry the comparison surname and no given name, as the resolution rewrite does
    (ADR 0041 Decision 2). An institution's ``country_code`` is mapped through
    ``ALPHA2_TO_ALPHA3``; an institution with none, or an unmapped one, gets no country.
    """
    parsed = _openalex.parse_work(work)
    people = _openalex.authorships_to_fields(parsed)
    countries: dict[str, str | None] = {}
    for authorship in parsed.authorships:
        for inst in authorship.get("institutions") or ():
            name = inst.get("display_name") if isinstance(inst, Mapping) else None
            if isinstance(name, str) and name and name not in countries:
                code = inst.get("country_code")
                countries[name] = (
                    ALPHA2_TO_ALPHA3.get(code.upper()) if isinstance(code, str) else None
                )
    names = _names_value(people.affiliations)
    prefix = f"openalex:{ref.rsplit('/', 1)[-1]}"
    abstract = _openalex.rebuild_abstract(parsed.abstract_inverted_index)
    candidates: dict[str, _Cand | None] = {
        "abstract": _Cand("openalex", ref, abstract) if abstract else None,
        "authors": _Cand(
            "openalex",
            ref,
            list(people.authors),
            people=tuple(_split_display_name(a) for a in people.authors),
            id_prefix=prefix,
        ),
        "affiliations": _Cand(
            "openalex",
            ref,
            names,
            institutions=tuple((n, None, countries.get(n), None) for n in names),
            id_prefix=prefix,
        ),
        "keywords": _Cand(
            _openalex.KEYWORD_KIND, ref, [t.name for t in _openalex.topics_to_keywords(parsed)]
        ),
    }
    return {f: c for f, c in candidates.items() if c is not None and f not in absent}


def _load_fulltext_run(acc: _Accumulator, run_dir: Path) -> None:
    """Fold one sealed Layer 0 full-text run directory into ``acc`` (ADR 0019 Decision 0).

    Args:
        acc: The in-progress load accumulator, mutated in place. Must already
            reflect every search run -- ``acc.seen_record_ids`` is how a
            record this run covers is checked against ``records``, the same
            discipline :func:`_load_abstract_run` applies.
        run_dir: The sealed full-text run directory to load (a member of
            :func:`~prismabib.fulltext.capture.sealed_fulltext_run_dirs`'s
            return value).

    Writes no ``runs`` row and no dedicated Layer 1 table of its own: a
    full-text run identifies no record, and adding a table for it would
    modify the frozen Stage 3 schema beyond what ADR 0019 authorises (only
    ``fulltext_assets``/``fulltext_sections``). ``StoreStats.fulltext_runs_loaded``
    is the only trace of "how many runs" this loader keeps, and it is
    accumulated here rather than read back from a table, the same treatment
    ``unmatched_abstract_record_ids`` gets and for the same reason.

    For every attempt line in this run's ``attempts.jsonl`` whose ``record_id``
    *is* in ``acc.seen_record_ids``, records one ``fulltext_assets`` row
    (keyed on the table's own primary key, so a later run's observation for
    the same ``(record_id, resolver_name)`` pair overwrites an earlier one --
    see :attr:`_Accumulator.fulltext_assets`). An attempt whose asset was
    written (``asset_file`` non-null) also registers the resolved asset's
    absolute path in ``acc.fulltext_resolved_assets``, the input
    :func:`_finalise_fulltext_sections` extracts ``fulltext_sections`` rows
    from. An attempt line describing a record *not* in ``acc.seen_record_ids``
    contributes no row at all and is counted in
    ``acc.unmatched_fulltext_record_ids`` instead -- skipped, never silently
    dropped (the same BUILD_PLAN §5 risk 8 treatment ADR 0018 applies to an
    abstract run's unmatched records).

    A malformed attempt line (not a JSON object, or missing a usable
    ``record_id``/``resolver_name``) is skipped with a warning: one damaged
    line must not make the rest of a run -- or the rest of the corpus --
    unloadable, the same principle ``malformed_entries`` (ADR 0012) applies to
    a search entry.
    """
    manifest = FullTextRunManifest.model_validate_json(
        (run_dir / RUN_MANIFEST_FILENAME).read_text(encoding="utf-8")
    )
    acc.fulltext_runs_loaded += 1

    attempts_path = run_dir / manifest.attempts_file
    if not attempts_path.is_file():
        logger.warning(
            "store.load.fulltext_attempts_missing", run_id=manifest.run_id, path=str(attempts_path)
        )
        return

    with attempts_path.open("r", encoding="utf-8") as handle:
        for line_index, raw_line in enumerate(handle):
            stripped = raw_line.strip()
            if not stripped:
                continue
            # Guarded, because this function's own docstring promises it: "one
            # damaged line must not make the rest of a run -- or the rest of the
            # corpus -- unloadable", the principle ADR 0012 applies to malformed
            # search entries. An unguarded `json.loads` here turned a single
            # truncated write into a raw JSONDecodeError from `build_store`.
            try:
                row = json.loads(stripped)
            except json.JSONDecodeError:
                logger.warning(
                    "store.load.fulltext_attempt_unparsable",
                    run_id=manifest.run_id,
                    line=line_index,
                )
                continue
            if not isinstance(row, dict):
                logger.warning(
                    "store.load.fulltext_attempt_not_an_object",
                    run_id=manifest.run_id,
                    line=line_index,
                )
                continue

            record_id = row.get("record_id")
            resolver_name = row.get("resolver_name")
            if (
                not isinstance(record_id, str)
                or not record_id
                or not isinstance(resolver_name, str)
            ):
                logger.warning(
                    "store.load.fulltext_attempt_missing_key",
                    run_id=manifest.run_id,
                    line=line_index,
                )
                continue

            if record_id not in acc.seen_record_ids:
                acc.unmatched_fulltext_record_ids.add(record_id)
                continue

            media_type = row.get("media_type")
            asset_file = row.get("asset_file")
            entitled = row.get("entitled")
            raw_retrieved_at = row.get("retrieved_at")
            try:
                retrieved_at = _as_naive_utc(datetime.fromisoformat(str(raw_retrieved_at)))
            except (TypeError, ValueError):
                logger.warning(
                    "store.load.fulltext_attempt_bad_timestamp",
                    run_id=manifest.run_id,
                    line=line_index,
                )
                continue

            # Run-relative, never absolute. `fulltext_assets` is checksummed
            # (`store/checksums.py`), so an absolute path makes the digest a
            # function of where the project happens to sit on disk -- two
            # clones of identical Layer 0 bytes produce different checksums,
            # falsifying S03-AC1 and Stage 11's "a clean clone on a different
            # machine reproduces numbers.json". `malformed_entries.payload_file`
            # already stores `<run_id>/<file>` for exactly this reason; resolve
            # against `project.fulltext_dir / RUNS_DIRNAME` at read time.
            asset_path: str | None = None
            if isinstance(asset_file, str) and asset_file:
                asset_path = f"{run_dir.name}/{asset_file}"

            acc.fulltext_assets[(record_id, resolver_name)] = (
                record_id,
                resolver_name,
                media_type if isinstance(media_type, str) else None,
                asset_path,
                retrieved_at,
                # Derived, never copied through. Layer 0's `entitled=false` is
                # the raw fact "this resolver was refused (403)"; Layer 1's is
                # the interpretation "refused, and it counts against this
                # publisher" (ADR 0021 Decision 1b). Deriving it here is what
                # lets `build --rebuild` correct runs sealed before that ADR --
                # a corpus already holds refusals recorded under the old
                # unconditional rule, and re-resolving to repair a *label*
                # would re-spend a weekly quota.
                _refusal_entitled(
                    resolver_name=resolver_name,
                    doi=acc.doi_by_record_id.get(record_id),
                )
                if entitled is False
                else (entitled if isinstance(entitled, bool) else None),
            )

            if asset_path is not None:
                # The *absolute* path here, deliberately: extraction has to open
                # the file. Only the value written to `fulltext_assets` is
                # run-relative, because that one is checksummed and must not
                # depend on where the project sits on disk.
                acc.fulltext_resolved_assets[record_id] = (
                    media_type if isinstance(media_type, str) else None,
                    run_dir / str(asset_file),
                )


def _extract_fulltext_sections(media_type: str | None, asset_path: Path) -> tuple[Section, ...]:
    """Dispatch section extraction by a resolved asset's media type.

    Args:
        media_type: ``"xml"`` (ScienceDirect) or ``"pdf"`` (open access,
            manual drop); anything else (unreachable through today's
            resolvers, which only ever produce these two) yields no sections
            rather than raising.
        asset_path: The resolved asset's absolute path, under a sealed
            full-text run's ``assets/`` directory.

    Returns:
        The extracted sections, or ``()`` if extraction fails for any reason
        -- a missing or corrupted asset file, a manual drop that turns out
        not to be a real PDF despite passing the magic-byte check at capture
        time, an XML parse error. The ``fulltext_assets`` row for this record
        is still written either way (by :func:`_load_fulltext_run`, which
        calls this only afterward, from :func:`_finalise_fulltext_sections`):
        an unparseable file is a fact about that one file, not a reason to
        fail the whole store build, and BUILD_PLAN's "no OCR, a human reads
        it" applies just as much to a file this extractor cannot open at all.
    """
    try:
        if media_type == "xml":
            return extract_sciencedirect_xml(asset_path.read_bytes())
        if media_type == "pdf":
            return extract_pdf(asset_path)
    except Exception:
        logger.warning(
            "store.load.fulltext_extract_failed",
            media_type=media_type,
            path=str(asset_path),
            exc_info=True,
        )
        return ()
    logger.warning("store.load.fulltext_unknown_media_type", media_type=media_type)
    return ()


def _finalise_fulltext_sections(acc: _Accumulator) -> None:
    """Extract ``fulltext_sections`` rows from every resolved asset (ADR 0019 Decision 0).

    Args:
        acc: The accumulator, after every sealed full-text run has been
            folded in via :func:`_load_fulltext_run`.
            ``acc.fulltext_resolved_assets`` is the input; ``acc.fulltext_sections``
            is populated in place.

    Extraction is redone here, from the sealed ``assets/`` bytes, on every
    ``build_store`` call -- never cached from a previous run's result -- so
    that ``fulltext_sections`` is, per §2.2, a genuine function of Layer 0
    rather than of whichever extraction happened to run at capture time. A
    section's ``position`` (already assigned by
    :mod:`prismabib.fulltext.extract`, document order within one asset) is
    what a reader relies on to reconstruct order; insertion order into this
    list is irrelevant to that.
    """
    for record_id, (media_type, asset_path) in acc.fulltext_resolved_assets.items():
        for section in _extract_fulltext_sections(media_type, asset_path):
            acc.fulltext_sections.append(
                (
                    record_id,
                    section.position,
                    section.section_name,
                    section.text,
                    section.low_confidence,
                )
            )


def _resolve_pending_snapshots(acc: _Accumulator) -> None:
    """Promote a skipped entry's citation snapshot iff its record was loaded.

    A citation count is independent of the field that made its entry
    malformed. When the same record was loaded from another run -- the
    ordinary case for a re-capture, which is the only reason to run a second
    search at all -- the count is a real, dated observation about a record
    that is in the store, and dropping it leaves a chart reading "5 as of
    January, nothing since" for a paper whose February count was captured,
    parsed, and thrown away.

    When no run loaded the record, the count is dropped. ``schema.sql``
    declares no foreign keys anywhere, so a ``citation_snapshots`` row for an
    absent ``record_id`` would be rejected by neither DuckDB nor any query
    that joins -- it would simply vanish from every join and inflate
    ``citation_snapshots_loaded``. That is why these are held back through the
    whole load instead of being written where they are found: whether a
    record was loaded is not knowable until every run has been walked, since
    the malformed capture may sort before the well-formed one.

    Args:
        acc: The accumulator, after every sealed run has been folded in.
            ``acc.pending_citation_snapshots`` is emptied.
    """
    for key, count in acc.pending_citation_snapshots.items():
        record_id, _ = key
        if record_id in acc.seen_record_ids:
            # `setdefault`, not assignment: a well-formed entry's count for
            # the same (record, run) always wins over a malformed one's.
            acc.citation_snapshots.setdefault(key, count)
    acc.pending_citation_snapshots.clear()


def _guard_against_unloadable_capture(acc: _Accumulator) -> None:
    """Refuse to write a store when the skipped share means the capture is broken.

    Skipping a malformed entry is right for *an* entry and wrong for a
    capture. With no floor under it, stripping ``dc:title`` from all 120
    entries of the reference fixture returned normally with
    ``records_loaded=0`` and ``prismabib build --rebuild`` exited ``0``
    printing ``records 0`` and a cheerful next step -- a plausible wrong
    number in a published paper, which is the failure BUILD_PLAN §1.4 exists
    to prevent. There has to be a line between "one bad record" and "this
    capture is broken", and past it the honest outcome is no store at all.

    Two rules, both deliberately conservative:

    * **Nothing loaded.** Every entry considered was skipped. There is no
      judgement call here: a store with zero records built from a Layer 0
      that had entries in it is broken by definition.
    * **A systematic share.** More than
      ``_MAX_SKIPPED_ENTRY_RATIO`` (5%) of the entries were skipped, *and* at
      least ``_MIN_SKIPS_FOR_RATIO_GUARD`` (10) of them were. 5% is two
      orders of magnitude above the only rate ever observed in a real capture
      (1 entry in 1,945, 0.05%), so a normal capture does not approach it,
      while a wrong parser, a truncated download, or a capture of the wrong
      response shape fails on a large fraction rather than a handful. The
      floor of 10 exists because a ratio alone would fire on 1 bad entry in a
      15-entry pilot capture, which is exactly the case skipping was
      introduced to survive; below 10 skips the ratio is not consulted at
      all.

    Neither rule is a substitute for reading ``malformed_entries``. A skip
    count under both thresholds is still reported, logged, and persisted.

    Args:
        acc: The accumulator, after every sealed run has been folded in.

    Raises:
        StoreError: If the skipped share trips either rule.
    """
    # OpenAlex rows are enrichment audit, not Scopus search entries (`entries_seen` counts
    # those only), so they never trip this guard.
    malformed = [
        r
        for r in acc.malformed_entries
        if r[4] not in (_REASON_MALFORMED_OPENALEX_BODY, _REASON_MALFORMED_CASCADE_BODY)
    ]
    skipped = len(malformed)
    seen = acc.entries_seen
    if skipped == 0 or seen == 0:
        return

    nothing_loaded = skipped == seen
    systematic = skipped >= _MIN_SKIPS_FOR_RATIO_GUARD and skipped > _MAX_SKIPPED_ENTRY_RATIO * seen
    if not (nothing_loaded or systematic):
        return

    named = [f"{payload_file}:{line}" for _, payload_file, line, _, _ in malformed]
    shown = ", ".join(named[:_MAX_LOGGED_MALFORMED_ENTRIES])
    if len(named) > _MAX_LOGGED_MALFORMED_ENTRIES:
        shown += f", ... and {len(named) - _MAX_LOGGED_MALFORMED_ENTRIES:,} more"
    raise StoreError(
        f"refusing to build a store from this capture: {skipped:,} of the {seen:,} Layer 0 "
        f"entries could not be turned into a record, leaving {seen - skipped:,}. "
        "That is a broken capture, not a few bad records, so no store has been written -- "
        "a corpus this much smaller than its capture would look complete to every later "
        f"stage. First entries: {shown}. Layer 0 is untouched: inspect those lines, and if "
        "the entries really are what Scopus sent, capture again. "
        f"(The threshold is every entry skipped, or more than "
        f"{_MAX_SKIPPED_ENTRY_RATIO:.0%} of them with at least "
        f"{_MIN_SKIPS_FOR_RATIO_GUARD} skips.)"
    )


def _guard_against_unloadable_openalex_capture(acc: _Accumulator) -> None:
    """The OpenAlex-search counterpart of :func:`_guard_against_unloadable_capture`.

    Same two rules and thresholds. The skips are the ``malformed_openalex_search_work`` rows, which
    :func:`_settle_malformed_search_works` has already narrowed to works that are not a duplicate
    of a loaded one; the denominator is the works examined in the earliest run of each query.
    "Nothing loaded" is judged on the members, not on ``skipped == seen``: a lost work seen in
    several queries is one skip and several examinations.

    Raises:
        StoreError: If the skipped share trips either rule.
    """
    malformed = [r for r in acc.malformed_entries if r[4] == REASON_MALFORMED_SEARCH_WORK]
    skipped = len(malformed)
    seen = acc.openalex_works_seen
    if skipped == 0 or seen == 0:
        return
    nothing_loaded = not acc.openalex_works
    systematic = skipped >= _MIN_SKIPS_FOR_RATIO_GUARD and skipped > _MAX_SKIPPED_ENTRY_RATIO * seen
    if not (nothing_loaded or systematic):
        return
    named = [f"{payload_file}:{line}" for _, payload_file, line, _, _ in malformed]
    shown = ", ".join(named[:_MAX_LOGGED_MALFORMED_ENTRIES])
    if len(named) > _MAX_LOGGED_MALFORMED_ENTRIES:
        shown += f", ... and {len(named) - _MAX_LOGGED_MALFORMED_ENTRIES:,} more"
    raise StoreError(
        f"refusing to build a store from this capture: {skipped:,} of the {seen:,} OpenAlex works "
        "could not be turned into a record, leaving "
        f"{len(acc.openalex_works):,} loaded. That is a broken capture, not a few bad works, so "
        "no store has been written -- a corpus this much smaller than its capture would look "
        f"complete to every later stage. First works: {shown}. Layer 0 is untouched: inspect "
        "those lines (they are listed in `malformed_entries`), and if the works really are what "
        "OpenAlex sent, capture again. "
        f"(The threshold is no work loaded, or more than {_MAX_SKIPPED_ENTRY_RATIO:.0%} of them "
        f"skipped with at least {_MIN_SKIPS_FOR_RATIO_GUARD} skips.)"
    )


@dataclass
class _Conflict:
    """One ``provenance_conflicts`` row in the making (ADR 0041 Decision 2)."""

    scopus: _Cand
    openalex: _Cand
    status: Literal["open", "resolved"] = "open"
    resolved_side: str | None = None
    event_id: str | None = None

    def row(self, record_id: str, field: str) -> tuple[Any, ...]:
        return (
            record_id,
            field,
            self.scopus.level,
            self.scopus.source,
            self.scopus.ref,
            _canon(self.scopus.value),
            self.openalex.ref,
            _canon(self.openalex.value),
            self.status,
            self.resolved_side,
            self.event_id,
        )


_Chosen = dict[tuple[str, str], _Cand]


def _scopus_cand(
    field_name: str,
    level1: dict[str, _Cand],
    cascade: dict[int, _Cand],
    rdf: dict[str, _Cand],
) -> _Cand | None:
    """The Scopus candidate of one field: level 1, else the search (2) or RDF (3) one."""
    if field_name == "affiliations":
        return level1.get(field_name) or cascade.get(2) or cascade.get(3)
    return level1.get(field_name) or rdf.get(field_name)


def _merge_fields(acc: _Accumulator) -> tuple[_Chosen, dict[tuple[str, str], _Conflict]]:
    """Choose each record's candidate per field and list the conflicts (ADR 0041 Decision 2).

    The first Scopus level (1, 2, 3) with a value supplies the field and is never replaced by
    OpenAlex here. OpenAlex fills a field no Scopus level supplied. Keywords take level 1, else
    3, else 4, and never conflict. Nothing here reads the clock or the order of a directory.
    """
    chosen: _Chosen = {}
    conflicts: dict[tuple[str, str], _Conflict] = {}
    for row in acc.records:
        record_id = row[0]
        level1 = acc.level1.get(record_id, {})
        cascade = acc.cascade_affiliations.get(record_id, {})
        rdf = acc.rdf_fields.get(record_id, {})
        openalex = acc.openalex_fields.get(record_id, {})
        for field_name in _FIELDS:
            other = openalex.get(field_name)
            scopus = _scopus_cand(field_name, level1, cascade, rdf)
            pick = scopus or other
            if (
                field_name in _CONFLICT_FIELDS
                and scopus is not None
                and other is not None
                and _differs(field_name, scopus, other)
            ):
                conflicts[(record_id, field_name)] = _Conflict(scopus, other)
            if pick is not None:
                chosen[(record_id, field_name)] = pick
    return chosen, conflicts


def _rows_exist(field_name: str, cand: _Cand) -> bool:
    """Whether the rows of a kept value exist before ``_materialise`` runs.

    Level-1 rows were written when the search run was read; keyword rows come from the RDF and
    topic passes.
    """
    return cand.source == "scopus-complete" or field_name == "keywords"


def _author_id(cand: _Cand, position: int) -> str:
    """The Scopus author id at ``position`` (1-based), else ``<id_prefix>:<position>``."""
    scopus_id = cand.ids[position - 1] if position <= len(cand.ids) else None
    return scopus_id or f"{cand.id_prefix}:{position}"


def _materialise(acc: _Accumulator, chosen: _Chosen) -> None:
    """Write the 16 provenance cells of every record, and the rows a non-level-1 value implies.

    Level-1 rows (``authors``, ``record_authors``, ...) were written while the search run was
    read. Where the kept value comes from elsewhere, the level-1 rows of that field are dropped
    and the kept value's rows are written, so ``records`` and the tables beside it agree.
    """
    drop_authors: set[str] = set()
    drop_affiliations: set[str] = set()
    new_people: list[tuple[str, _Cand]] = []
    new_institutions: list[tuple[str, _Cand]] = []
    rows: list[tuple[Any, ...]] = []
    for row in acc.records:
        record_id = row[0]
        cells = list(row)
        for field_name in _FIELDS:
            cand = chosen.get((record_id, field_name))
            if cand is None:
                cells += ["unavailable", 0, "unavailable", None]
                continue
            cells += [cand.source, cand.level, "value", cand.ref]
            if _rows_exist(field_name, cand):
                continue
            if field_name == "abstract":
                cells[4] = cand.value
            elif field_name == "authors":
                drop_authors.add(record_id)
                new_people.append((record_id, cand))
            else:
                drop_affiliations.add(record_id)
                new_institutions.append((record_id, cand))
        rows.append(tuple(cells))
    acc.records = rows

    if drop_authors:
        acc.record_authors = [r for r in acc.record_authors if r[0] not in drop_authors]
    if drop_affiliations:
        acc.record_affiliations = [
            r for r in acc.record_affiliations if r[0] not in drop_affiliations
        ]
    for record_id, cand in new_people:
        for position, (surname, given) in enumerate(cand.people, start=1):
            author_id = _author_id(cand, position)
            acc.authors.setdefault(author_id, (author_id, surname, given))
            acc.record_authors.append((record_id, author_id, position))
    for record_id, cand in new_institutions:
        written: set[str] = set()
        for position, (name, city, country, afid) in enumerate(cand.institutions, start=1):
            afid = afid or f"{cand.id_prefix}:{position}"
            if afid in written:
                continue
            written.add(afid)
            acc.affiliations.setdefault(afid, (afid, name, city, country))
            acc.record_affiliations.append((record_id, afid))
    if drop_authors:  # a replaced level-1 author may now be referenced by no record
        used = {r[1] for r in acc.record_authors}
        acc.authors = {k: v for k, v in acc.authors.items() if k in used}
    if drop_affiliations:
        used = {r[1] for r in acc.record_affiliations}
        acc.affiliations = {k: v for k, v in acc.affiliations.items() if k in used}


def _typed_candidate(
    field_name: str,
    value: str,
    *,
    event_id: str,
    ref: str,
    id_prefix: str,
    keep_given_name: bool,
) -> _Cand:
    """A reviewer-typed value as a level-5 candidate (ADR 0041 Decisions 2 and 4).

    Line endings are stored as ``\\n``. Authors are one ``Surname, Given`` per line (the surname
    is the text before the first comma, else the last token). Affiliations are one ``Name`` or
    ``Name; City; Country`` per line; ``Country`` goes through ``normalise_country`` and is NULL
    when it does not match.

    Raises:
        StoreError: For an affiliation line with more than three parts.
    """
    text = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if field_name == "abstract":
        return _Cand("manual", ref, text)
    lines = [line.strip() for line in text.split("\n") if line.strip()]
    if field_name == "authors":
        people = []
        for line in lines:
            given = (
                line.split(",", 1)[1].strip() or None if keep_given_name and "," in line else None
            )
            people.append((_surname_of(line), given))
        return _Cand("manual", ref, lines, people=tuple(people), id_prefix=id_prefix)
    institutions: list[_Institution] = []
    for line in lines:
        parts = [part.strip() for part in line.split(";")]
        if len(parts) > 3:
            raise StoreError(
                f"event {event_id}: the affiliation line {line!r} has more than three parts; "
                "an institution name may not contain ';' (ADR 0041 Decision 4)."
            )
        city = parts[1] if len(parts) > 1 else ""
        country = parts[2] if len(parts) > 2 else ""
        code, matched = normalise_country(country) if country else ("", False)
        institutions.append((parts[0], city or None, code if matched else None, None))
    return _Cand(
        "manual",
        ref,
        [i[0] for i in institutions],
        institutions=tuple(institutions),
        id_prefix=id_prefix,
    )


def _single_active(
    events: Sequence[Any], kind: type[Any], reverse: type[Any], noun: str, key: Any
) -> list[Any]:
    """The events of ``kind`` that no ``reverse`` names, at most one per ``key(event)``.

    Raises:
        LogError: If a reversal names something that is not an event of ``kind``.
        StoreError: If two active events share a key; the message names both, and reversing
            one unblocks the build (ADR 0041 Decisions 2 and 4).
    """
    named = {e.event_id: e for e in events if isinstance(e, kind)}
    removed: set[str] = set()
    for event in events:
        if isinstance(event, reverse):
            if event.reverses not in named:
                raise LogError(
                    f"reverse {event.event_id!r} names {event.reverses!r}, which is not a {noun} "
                    "event in the log"
                )
            removed.add(event.reverses)
    active: dict[Any, Any] = {}
    for event_id, event in named.items():  # file order
        if event_id in removed:
            continue
        if key(event) in active:
            raise StoreError(
                f"two active {noun} events for {key(event)}: {active[key(event)].event_id} and "
                f"{event_id}. Reverse one of them to unblock the build."
            )
        active[key(event)] = event
    return list(active.values())


#: Column of each field's ``<field>_source`` in an ``openalex_records`` row (``schema.sql`` order):
#: the 13 identity columns come first, then four provenance columns per field.
_OPENALEX_FIELD_COLUMN: Final = {name: 13 + 4 * i for i, name in enumerate(_FIELDS)}
_OPENALEX_ABSTRACT_COLUMN: Final = 4


def _fold_manual_openalex(
    acc: _Accumulator, entry: ManualEntry, report: dict[str, int | str], index: dict[str, int]
) -> None:
    """Apply one active manual entry to an ``openalex_records`` row (ADR 0042 Decision 9).

    Same rules as for a Scopus record: a field the row already supplies makes the entry
    ``manual_superseded``; otherwise the value, its provenance cells and the ``authors`` /
    ``affiliations`` rows (``manual:<event_id>:<n>`` ids) are written.
    """
    at = index[entry.record_id]
    source_column = _OPENALEX_FIELD_COLUMN[entry.field]
    cells = list(acc.openalex_rows[at])
    if cells[source_column + 2] == "value":
        report["manual_superseded"] = int(report["manual_superseded"]) + 1
        return
    ref = f"decisions/{MANUAL_ENTRIES_FILENAME}#{entry.event_id}"
    cand = _typed_candidate(
        entry.field,
        entry.value,
        event_id=entry.event_id,
        ref=ref,
        id_prefix=f"manual:{entry.event_id}",
        keep_given_name=True,
    )
    cells[source_column : source_column + 4] = ["manual", _LEVELS["manual"], "value", ref]
    if entry.field == "abstract":
        cells[_OPENALEX_ABSTRACT_COLUMN] = cand.value
    elif entry.field == "authors":
        for position, (surname, given) in enumerate(cand.people, start=1):
            author_id = f"{cand.id_prefix}:{position}"
            acc.authors.setdefault(author_id, (author_id, surname, given))
            acc.record_authors.append((entry.record_id, author_id, position))
    else:
        # `_typed_candidate` gives a typed institution no afid, so each id is `manual:<event>:<n>`
        # with a distinct n: no id repeats, and no de-duplication is needed.
        for position, (name, city, country, _afid) in enumerate(cand.institutions, start=1):
            afid = f"{cand.id_prefix}:{position}"
            acc.affiliations.setdefault(afid, (afid, name, city, country))
            acc.record_affiliations.append((entry.record_id, afid))
    acc.openalex_rows[at] = tuple(cells)


def _fold_manual(
    project: Project, acc: _Accumulator, chosen: _Chosen, report: dict[str, int | str]
) -> None:
    """Apply the active manual entries to the fields levels 1 to 4 left unavailable (Decision 4)."""
    events = load_manual_events(project.manual_entries_path)
    openalex_index = {row[0]: at for at, row in enumerate(acc.openalex_rows)}
    registered_index = {row[0]: at for at, row in enumerate(acc.registered_rows)}
    for entry in _single_active(
        events, ManualEntry, ManualReverse, "manual entry", lambda e: (e.record_id, e.field)
    ):
        key = (entry.record_id, entry.field)
        if entry.record_id in openalex_index:
            _fold_manual_openalex(acc, entry, report, openalex_index)
        elif entry.record_id in registered_index:
            # ADR 0051. A reversed or superseded registration has no row, so its entries fall
            # through to `manual_orphaned` below, like orphaned decisions (ADR 0033).
            _fold_manual_registered(acc, entry, report, registered_index)
        elif entry.record_id not in acc.seen_record_ids:
            report["manual_orphaned"] = int(report["manual_orphaned"]) + 1
        elif key in chosen:
            report["manual_superseded"] = int(report["manual_superseded"]) + 1
        else:
            chosen[key] = _typed_candidate(
                entry.field,
                entry.value,
                event_id=entry.event_id,
                ref=f"decisions/{MANUAL_ENTRIES_FILENAME}#{entry.event_id}",
                id_prefix=f"manual:{entry.event_id}",
                keep_given_name=True,
            )


def _fold_resolutions(
    project: Project,
    chosen: _Chosen,
    conflicts: dict[tuple[str, str], _Conflict],
    report: dict[str, int | str],
) -> None:
    """Apply the active conflict resolutions whose digests still match (ADR 0041 Decision 2).

    A resolution for a key with no conflict row is orphaned; one whose named side's digest no
    longer matches the stored value is stale. Neither is applied, neither fails the build, and
    both are counted. A ``scopus`` resolution only marks the row resolved.
    """
    events = load_conflict_events(project.conflict_resolutions_path)
    for resolution in _single_active(
        events,
        ConflictResolution,
        ConflictReverse,
        "conflict resolution",
        lambda e: (e.record_id, e.field),
    ):
        key = (resolution.record_id, resolution.field)
        conflict = conflicts.get(key)
        if conflict is None:
            report["conflict_resolution_orphaned"] = int(report["conflict_resolution_orphaned"]) + 1
            continue
        scopus_ok = resolution.scopus_digest == _digest(_canon(conflict.scopus.value))
        openalex_ok = resolution.openalex_digest == _digest(_canon(conflict.openalex.value))
        side = resolution.chosen_side
        if not {"scopus": scopus_ok, "openalex": openalex_ok, "manual": scopus_ok and openalex_ok}[
            side
        ]:
            report["conflict_resolution_stale"] = int(report["conflict_resolution_stale"]) + 1
            continue
        conflict.status, conflict.resolved_side, conflict.event_id = (
            "resolved",
            side,
            resolution.event_id,
        )
        id_prefix = f"resolved:{resolution.event_id}"
        if side == "openalex":
            # The rewrite is surname-only, given NULL (ADR 0041 Decision 2).
            surnames = tuple((surname, None) for surname, _ in conflict.openalex.people)
            chosen[key] = replace(conflict.openalex, id_prefix=id_prefix, people=surnames)
        elif side == "manual":
            chosen[key] = _typed_candidate(
                resolution.field,
                resolution.value or "",
                event_id=resolution.event_id,
                ref=f"decisions/{CONFLICT_RESOLUTIONS_FILENAME}#{resolution.event_id}",
                id_prefix=id_prefix,
                keep_given_name=False,
            )


def _apply_provenance(project: Project, acc: _Accumulator) -> dict[str, int | str]:
    """Derive the provenance columns and the conflicts table from Layer 0 and the Layer 2 logs.

    Returns:
        The provenance part of the build report (ADR 0041 Decisions 2 and 4, Risk 3).
    """
    report: dict[str, int | str] = {
        "manual_superseded": 0,
        "manual_orphaned": 0,
        "conflict_resolution_orphaned": 0,
        "conflict_resolution_stale": 0,
        "unidata_version": unicodedata.unidata_version,
    }
    chosen, conflicts = _merge_fields(acc)
    # Levels 1 to 4 are merged first; then the manual entries fill what is still unavailable, then
    # the conflict resolutions settle the rows (ADR 0041 Decisions 2 and 4).
    _fold_manual(project, acc, chosen, report)
    _fold_resolutions(project, chosen, conflicts, report)
    _materialise(acc, chosen)
    acc.conflicts = [c.row(*key) for key, c in sorted(conflicts.items())]
    return report


def _paper_index(
    rows: Sequence[tuple[Any, ...]],
) -> tuple[dict[str, list[str]], dict[tuple[str, int], list[str]]]:
    """Record ids by normalised DOI and by (normalised title, year), for the supersede check."""
    by_doi: dict[str, list[str]] = {}
    by_title: dict[tuple[str, int], list[str]] = {}
    for row in rows:
        record_id, doi, title, year = row[0], row[2], row[3], row[5]
        if doi:
            by_doi.setdefault(_openalex.normalise_doi(doi), []).append(record_id)
        if title and year is not None:
            by_title.setdefault((normalise_title(title), year), []).append(record_id)
    return by_doi, by_title


def _scopus_superseder(
    event: RegisterEvent,
    derived: DerivedRegistration,
    by_doi: Mapping[str, list[str]],
    by_title: Mapping[tuple[str, int], list[str]],
) -> tuple[str, Literal["doi", "title_year"]] | None:
    """The Scopus record that supersedes a registration, and the rule it matched on.

    A DOI-less registration (ADR 0050) is matched by normalised title and year only. A
    citation-search registration of a paper that a Scopus record held but the automated set
    removed by subject area names that record (``scopus_excluded_duplicate``); it is not
    superseded by it, only by another record that holds the paper.
    """
    allowed = {event.scopus_excluded_duplicate} - {None}
    by_doi_hit = [r for r in by_doi.get(derived.doi or "", []) if r not in allowed]
    by_title_hit = [
        r
        for r in by_title.get((normalise_title(derived.title), derived.year), [])
        if r not in allowed
    ]
    if by_doi_hit:
        return min(by_doi_hit), "doi"
    if by_title_hit:
        return min(by_title_hit), "title_year"
    return None


#: Column of ``abstract_source`` in a ``registered_records`` row (``schema.sql`` order); the
#: ``authors`` and ``affiliations`` columns follow, four per field (ADR 0051).
_REGISTERED_PROVENANCE_COLUMN: Final = 25
_REGISTERED_FIELD_COLUMN: Final = {
    name: _REGISTERED_PROVENANCE_COLUMN + 4 * i
    for i, name in enumerate(("abstract", "authors", "affiliations"))
}
_REGISTERED_ABSTRACT_COLUMN: Final = 4
_REGISTERED_JSON_COLUMN: Final = {"authors": 16, "affiliations": 17}


def _registered_provenance(
    event: RegisterEvent, derived: DerivedRegistration, values: RegisteredValues
) -> tuple[Any, ...]:
    """The 12 provenance cells of a registered row, from its own body (ADR 0041 D3, ADR 0051)."""
    ref = f"{event.source_payload_ref.file}#" + (
        derived.openalex_id or derived.semantic_scholar_id or ""
    )
    cells: list[Any] = []
    for present, source in (
        (derived.abstract is not None, event.source),
        (values.authors_json is not None, event.source),
        (values.affiliations_json is not None, "openalex"),
    ):
        cells += [source, 4, "value", ref] if present else ["unavailable", 0, "unavailable", None]
    return tuple(cells)


def _fold_manual_registered(
    acc: _Accumulator, entry: ManualEntry, report: dict[str, int | str], index: dict[str, int]
) -> None:
    """Apply one active manual entry to a ``registered_records`` row (ADR 0051).

    Same rules as for an OpenAlex record: a field the row's own body supplies makes the entry
    ``manual_superseded``; otherwise the value goes into the row (``abstract``, or the JSON
    array of author or institution names) with ``manual`` provenance at level 5.
    """
    at = index[entry.record_id]
    source_column = _REGISTERED_FIELD_COLUMN[entry.field]
    cells = list(acc.registered_rows[at])
    if cells[source_column + 2] == "value":
        report["manual_superseded"] = int(report["manual_superseded"]) + 1
        return
    ref = f"decisions/{MANUAL_ENTRIES_FILENAME}#{entry.event_id}"
    cand = _typed_candidate(
        entry.field,
        entry.value,
        event_id=entry.event_id,
        ref=ref,
        id_prefix=f"manual:{entry.event_id}",
        keep_given_name=True,
    )
    cells[source_column : source_column + 4] = ["manual", _LEVELS["manual"], "value", ref]
    if entry.field == "abstract":
        cells[_REGISTERED_ABSTRACT_COLUMN] = cand.value
    else:
        cells[_REGISTERED_JSON_COLUMN[entry.field]] = json.dumps(
            list(cand.value), ensure_ascii=False, separators=(",", ":")
        )
    acc.registered_rows[at] = tuple(cells)


def _fold_registrations(
    project: Project, acc: _Accumulator
) -> list[tuple[str, str, Literal["doi", "title_year"]]]:
    """Fold ``registrations.jsonl`` into ``acc.registered_rows`` (ADR 0029 section 6, ADR 0032).

    Runs after every Scopus record is accumulated. Each active registration's columns are
    derived from the OpenAlex body it references (the loader backstop: a body that is missing,
    predates the select amendment, or cannot be classified fails the build). A registration
    whose DOI, or normalised title and year, a loaded Scopus record now holds is superseded:
    a ``supersede`` is collected (written later by :func:`_append_supersedes`, once the store
    is complete) and the registration is not loaded. This function never writes the log, and
    the log file is not created for a project that has none.

    Returns:
        ``(register event_id, scopus record_id, match rule)`` for each pending supersede.

    Raises:
        StoreError: If an active registration cannot be derived.
        LogError: If the log fails its own checks, or names an unknown map version.
    """
    for row in acc.records:
        if row[0].startswith(RECORD_ID_PREFIX):  # V9: the prefix names registered records only
            raise StoreError(
                f"Scopus record id {row[0]!r} begins {RECORD_ID_PREFIX!r}, which is reserved "
                "for registered records (ADR 0029 V9)"
            )
    events = load_registration_events(project.registrations_path)
    if not events:
        return []
    by_doi, by_title = _paper_index(acc.records)
    oa_by_doi, oa_by_title = _paper_index(acc.openalex_rows)
    pending: list[tuple[str, str, Literal["doi", "title_year"]]] = []
    for event in active_registrations(events):
        try:
            derived = derive_registration(project.raw_dir, event)
            values = derive_registered_values(project.raw_dir, event)
        except (RegistrationRefusal, ClassificationRefusal) as exc:
            raise StoreError(
                f"registration {event.record_id} cannot be loaded: {exc}. Reversing the "
                "registration (reverse_registration) unblocks the build."
            ) from exc
        scopus_hit = _scopus_superseder(event, derived, by_doi, by_title)
        if scopus_hit is not None:
            pending.append((event.event_id, *scopus_hit))
            continue
        oa_doi_hit = oa_by_doi.get(derived.doi or "")
        oa_hit = oa_doi_hit or oa_by_title.get((normalise_title(derived.title), derived.year))
        if oa_hit:  # held in both tables: named in the build report and superseded (Decision 9)
            rule: Literal["doi", "title_year"] = "doi" if oa_doi_hit else "title_year"
            acc.registration_overlaps.append((event.event_id, min(oa_hit), rule))
            pending.append((event.event_id, min(oa_hit), rule))
            continue
        acc.registered_rows.append(
            (
                event.record_id,
                event.event_id,
                derived.doi,
                derived.title,
                derived.abstract,
                derived.year,
                derived.doc_type,
                None,  # language is never derived (ADR 0032 Decision 2)
                derived.venue_type,
                derived.venue_name,
                derived.openalex_id,
                event.source_payload_ref.file,
                event.source_payload_ref.line,
                event.match_rule,
                event.reviewer,
                _as_naive_utc(event.ts),
                values.authors_json,
                values.affiliations_json,
                values.keywords_json,
                event.route,
                event.direction,
                event.seed_record_id,
                event.round,
                event.source,
                derived.semantic_scholar_id,
                *_registered_provenance(event, derived, values),
            )
        )
        if derived.subject_code is not None:  # None only on the citation-search route
            acc.subject_areas.add((event.record_id, derived.subject_code))
    acc.registered_rows.sort()
    return pending


def _append_supersedes(
    project: Project, pending: Sequence[tuple[str, str, Literal["doi", "title_year"]]]
) -> list[str]:
    """Append the ``supersede`` events :func:`_fold_registrations` collected.

    A registration reversed since the fold read the log is skipped: it is already removed,
    and the build must not fail for it.

    Returns:
        The ``event_id`` of every ``supersede`` event written.
    """
    written: list[str] = []
    for target, scopus_record_id, rule in pending:
        try:
            event = supersede_registration(
                project, reverses=target, scopus_record_id=scopus_record_id, match_rule=rule
            )
        except RegistrationRefusal:
            continue
        written.append(event.event_id)
    return written


def _insert_rows(
    connection: duckdb.DuckDBPyConnection, table: str, rows: Sequence[tuple[Any, ...]]
) -> None:
    """Bulk-insert ``rows`` into ``table``, tolerating an empty batch.

    Deliberately NOT ``executemany``. DuckDB is an analytical engine and its
    ``executemany`` carries a large *per-call* cost that is nearly independent of
    row count: measured on this project's fixture, inserting a single row into
    ``runs`` took 0.37 s and 452 rows into ``record_keywords`` took 1.4 s. Across
    the eleven tables that put ``build_store`` at 5.3 s for 120 records against
    BUILD_PLAN line 925's 5 s budget -- and it would have scaled linearly into
    minutes on a real 1,771-record corpus.

    Handing DuckDB a pandas frame instead lets it ingest the batch in one
    columnar operation: the same 452 rows drop from 1.417 s to 0.011 s (~125x).
    pandas is already a §2.4 dependency and is used here purely as the transfer
    format; no new dependency, and no behavioural difference -- the resulting
    rows are identical.

    Args:
        connection: An open, writable DuckDB connection.
        table: The target table name.
        rows: Row tuples, in ``schema.sql`` column order for ``table``. An empty
            batch is a no-op rather than an error -- routinely the case for
            ``subject_areas`` given the current data source (see the module
            docstring).
    """
    if not rows:
        return

    # `dtype=object` keeps pandas' type inference out of the byte-stable write path
    # entirely. Without it a nullable integer column is inferred as float64 and a NULL
    # becomes NaN, so `total_results` would round-trip through a float on its way into
    # DuckDB -- an inference step whose behaviour can change between pandas versions,
    # sitting directly under S03-AC1's byte-stability claim. DuckDB casts each value to
    # the column's declared type on insert, so the schema stays the single source of
    # truth for types. It is also measurably faster on large batches.
    frame = pd.DataFrame(
        list(rows), columns=[f"c{index}" for index in range(len(rows[0]))], dtype=object
    )
    # A registered view is scoped and explicit; DuckDB's replacement scan would
    # otherwise resolve `frame` out of the caller's local namespace, which is
    # action-at-a-distance that breaks the moment this is refactored.
    connection.register("_prismabib_bulk", frame)
    try:
        connection.execute(f'INSERT INTO "{table}" SELECT * FROM _prismabib_bulk')
    finally:
        connection.unregister("_prismabib_bulk")


def _write_accumulator(connection: duckdb.DuckDBPyConnection, acc: _Accumulator) -> None:
    """Bulk-write every table of ``acc`` into ``connection``.

    Args:
        connection: An open, writable DuckDB connection whose schema has
            already been (re)created (see :func:`_reset_schema`).
        acc: A fully-folded accumulator (every sealed run processed).
    """
    _insert_rows(connection, "runs", acc.runs)
    _insert_rows(connection, "records", acc.records)
    _insert_rows(connection, "venues", list(acc.venues.values()))
    # After `records` and `venues`, before the checksums are ever computed (ADR 0032
    # Consequences); sorted by record_id in `_fold_registrations`.
    _insert_rows(connection, "registered_records", acc.registered_rows)
    _insert_rows(connection, "authors", list(acc.authors.values()))
    _insert_rows(connection, "record_authors", acc.record_authors)
    _insert_rows(connection, "affiliations", list(acc.affiliations.values()))
    _insert_rows(connection, "record_affiliations", acc.record_affiliations)
    _insert_rows(connection, "keywords", list(acc.keywords.values()))
    _insert_rows(connection, "record_keywords", sorted(acc.record_keywords))
    _insert_rows(connection, "subject_areas", sorted(acc.subject_areas))
    _insert_rows(
        connection,
        "citation_snapshots",
        [
            (record_id, retrieved_at, count)
            for (record_id, retrieved_at), count in acc.citation_snapshots.items()
        ],
    )
    _insert_rows(connection, "malformed_entries", acc.malformed_entries)
    _insert_rows(connection, "provenance_conflicts", acc.conflicts)
    _insert_rows(
        connection,
        "run_duplicates",
        # sorted: dict order is insertion order, and a checksummed table
        # must not depend on which run happened to be walked first.
        [(run_id, count) for run_id, count in sorted(acc.cross_run_duplicates.items())],
    )
    _insert_rows(connection, "abstract_runs", acc.abstract_runs)
    _insert_rows(
        connection,
        "record_subject_area_coverage",
        # sorted for the same reason as `run_duplicates` above: `observed`
        # inside `_load_abstract_run` is a dict, and a checksummed table must
        # not depend on that iteration order.
        sorted(acc.record_subject_area_coverage),
    )
    # `.values()`, not sorted: like `venues`/`authors`/`affiliations`/`keywords`
    # above, `checksums.table_checksum` re-sorts by primary key when hashing, so
    # insertion order here has no bearing on S03-AC1's byte-stable checksums.
    _insert_rows(connection, "fulltext_assets", list(acc.fulltext_assets.values()))
    _insert_rows(connection, "fulltext_sections", acc.fulltext_sections)
    _insert_rows(connection, "openalex_search_runs", sorted(acc.openalex_search_runs))
    _insert_rows(connection, "openalex_records", acc.openalex_rows)  # sorted by record_id


def _reset_schema(connection: duckdb.DuckDBPyConnection) -> None:
    """Drop every Layer 1 table (if present) and recreate them from ``schema.sql``.

    Args:
        connection: An open, writable DuckDB connection.

    Executing the checked-in ``schema.sql`` file verbatim -- rather than a
    hand-rolled set of ``CREATE TABLE`` calls -- is what keeps it and the
    live catalogue from drifting apart
    (`test_schema__sql_file__matches_live_duckdb_introspection`).
    """
    connection.execute("DROP VIEW IF EXISTS records_all")
    for table in reversed(TABLE_NAMES):
        connection.execute(f'DROP TABLE IF EXISTS "{table}"')
    connection.execute(_SCHEMA_PATH.read_text(encoding="utf-8"))


def _count(connection: duckdb.DuckDBPyConnection, table: str) -> int:
    """Return ``SELECT COUNT(*) FROM table``.

    Args:
        connection: An open DuckDB connection.
        table: The table to count.

    Returns:
        The row count.
    """
    row = connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()
    return int(row[0]) if row is not None else 0


def _stats_from_connection(
    connection: duckdb.DuckDBPyConnection,
    *,
    rebuilt: bool,
    unmatched_abstract_record_ids: tuple[str, ...] = (),
    fulltext_runs_loaded: int = 0,
    unmatched_fulltext_record_ids: tuple[str, ...] = (),
    provenance_report: dict[str, int | str] | None = None,
) -> StoreStats:
    """Compute a :class:`StoreStats` snapshot from a store's current content.

    Every field except ``unmatched_abstract_record_ids``, ``malformed_entries_skipped``
    included, comes from a query against ``connection`` and from nothing else. That is
    what makes the ``rebuild=False`` reuse path -- the path ``prismabib build`` takes by
    default -- report the same skips as the rebuild that created the store, instead of
    an empty tuple that reads as "nothing was skipped" (ADR 0012).

    Args:
        connection: An open DuckDB connection onto a Layer 1 store whose
            schema has already been created.
        rebuilt: The value to report as ``StoreStats.rebuilt``.
        unmatched_abstract_record_ids: Forwarded straight through to the
            returned :class:`StoreStats` (see that field's own docstring for
            why it cannot be read back from ``connection`` the way every
            other field here is). Defaults to ``()``, which is what the
            ``rebuild=False`` reuse path in :func:`build_store` passes --
            deliberately, not by omission.
        fulltext_runs_loaded: Forwarded straight through to
            :class:`StoreStats` for the same reason as
            ``unmatched_abstract_record_ids`` -- no table backs "how many
            runs". Defaults to ``0``.
        unmatched_fulltext_record_ids: Forwarded straight through, for the
            same reason. Defaults to ``()``.

    Returns:
        Fresh counts read directly from ``connection`` -- see
        :class:`StoreStats` for each field's exact counting convention.
    """
    duplicate_row = connection.execute(
        "SELECT COUNT(*), COALESCE(SUM(n), 0) FROM ("
        "  SELECT COUNT(*) AS n FROM ("
        "    SELECT doi FROM records UNION ALL SELECT doi FROM openalex_records"
        "  ) WHERE doi IS NOT NULL GROUP BY doi HAVING COUNT(*) > 1"
        ") AS duplicate_dois"
    ).fetchone()
    duplicate_doi_groups = int(duplicate_row[0]) if duplicate_row is not None else 0
    duplicate_records = int(duplicate_row[1]) if duplicate_row is not None else 0

    unmapped_rows = connection.execute(
        "SELECT DISTINCT country_iso3 FROM affiliations WHERE country_iso3 IS NOT NULL"
    ).fetchall()
    unmapped = sorted(value for (value,) in unmapped_rows if not normalise_country(value)[1])

    # Sorted in SQL rather than by insertion order: this is read back on a
    # path that never saw the load, so there is no insertion order to inherit,
    # and an ORDER BY makes the two paths agree by construction.
    malformed_rows = connection.execute(
        "SELECT payload_file, payload_line FROM malformed_entries "
        "ORDER BY payload_file, payload_line"
    ).fetchall()

    return StoreStats(
        rebuilt=rebuilt,
        runs_loaded=_count(connection, "runs"),
        records_loaded=_count(connection, "records"),
        duplicate_doi_groups=duplicate_doi_groups,
        duplicate_records=duplicate_records,
        authors_loaded=_count(connection, "authors"),
        affiliations_loaded=_count(connection, "affiliations"),
        venues_loaded=_count(connection, "venues"),
        keywords_loaded=_count(connection, "keywords"),
        record_keyword_links_loaded=_count(connection, "record_keywords"),
        record_keyword_links_by_kind={
            kind: int(n)
            for kind, n in connection.execute(
                "SELECT kind, COUNT(*) FROM record_keywords GROUP BY kind ORDER BY kind"
            ).fetchall()
        },
        subject_area_links_loaded=_count(connection, "subject_areas"),
        citation_snapshots_loaded=_count(connection, "citation_snapshots"),
        malformed_entries_skipped=tuple(
            f"{payload_file}:{payload_line}" for payload_file, payload_line in malformed_rows
        ),
        unmapped_country_values=tuple(unmapped),
        abstract_runs_loaded=_count(connection, "abstract_runs"),
        record_subject_area_coverage_loaded=_count(connection, "record_subject_area_coverage"),
        unmatched_abstract_record_ids=unmatched_abstract_record_ids,
        fulltext_runs_loaded=fulltext_runs_loaded,
        fulltext_assets_loaded=_count(connection, "fulltext_assets"),
        fulltext_sections_loaded=_count(connection, "fulltext_sections"),
        openalex_records_loaded=_count(connection, "openalex_records"),
        openalex_search_runs_loaded=_count(connection, "openalex_search_runs"),
        unmatched_fulltext_record_ids=unmatched_fulltext_record_ids,
        provenance_report=provenance_report or {},
    )


def _store_has_provenance(db_path: Path) -> bool | None:
    """Whether the store at ``db_path`` has the ADR 0041 provenance columns.

    ``None`` if there is no store, or if it cannot be read (locked, corrupt): that is logged as
    its own warning and is not reported as "no provenance".
    """
    if not db_path.is_file():
        return None
    try:
        connection = duckdb.connect(str(db_path), read_only=True)
        try:
            row = connection.execute(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_name = 'records' AND column_name = 'abstract_source'"
            ).fetchone()
        finally:
            connection.close()
    except duckdb.Error as exc:
        logger.warning(
            "store.load.previous_store_unreadable", db_path=str(db_path), detail=str(exc)
        )
        return None
    return bool(row and row[0])


def _install_store(built: Path, db_path: Path, source_mode: str) -> None:
    """Move a finished build over the existing store, or say why it cannot.

    The build is written beside the store and only swapped in once complete, so
    an old store survives any failure before this point. Windows will not
    replace a file while *any* handle is open on it (the likeliest holder is the
    caller's own still-open ``Corpus`` or a notebook kernel), and the bare
    ``PermissionError`` names no culprit.

    The store and its stamp are two files, so the swap has a fixed order (ADR 0042
    Decision 1): remove the old stamp, replace the store, write the new stamp. If the
    replace fails, the old stamp is written back. A crash between the replace and the
    stamp write leaves a store with no stamp, which a project in any mode but the
    legacy one refuses; a stamp is never present without its store.

    Args:
        built: The finished, closed build.
        db_path: The store path to replace.
        source_mode: The mode the new store was built under, written to its stamp.

    Raises:
        StoreError: If the existing store cannot be replaced, naming the cause.
    """
    # A leftover WAL of the old store would be replayed onto the new file.
    with suppress(OSError):
        db_path.with_name(db_path.name + ".wal").unlink(missing_ok=True)
    old_stamp = stamp_path(db_path)
    try:
        kept = old_stamp.read_bytes() if old_stamp.is_file() else None
        old_stamp.unlink(missing_ok=True)
    except OSError as exc:
        raise StoreError(
            f"cannot rebuild {db_path}: its stamp {old_stamp} could not be removed ({exc}). "
            "Close whatever holds it and run the rebuild again. The existing store has not "
            "been changed."
        ) from exc
    try:
        os.replace(built, db_path)
    except OSError as exc:
        if kept is not None:
            old_stamp.write_bytes(kept)
        raise StoreError(
            f"cannot rebuild {db_path}: the existing store could not be replaced ({exc}). "
            "A rebuild swaps in a freshly built database, and on Windows the file cannot be "
            "replaced while any connection to it is open. Close every Corpus and DuckDB "
            "connection to this project -- including one held by another notebook kernel "
            "or another prismabib process -- and run the rebuild again. The existing store "
            "has not been changed."
        ) from exc
    write_stamp(db_path, source_mode)


def _remove_build_files(build_path: Path) -> None:
    """Delete a build file and its DuckDB write-ahead log, if present."""
    for path in (build_path, build_path.with_name(build_path.name + ".wal")):
        with suppress(OSError):
            path.unlink(missing_ok=True)


def _refuse_empty_store_over_populated_raw(project: Project, stats: StoreStats) -> None:
    """Refuse to reuse a store with no records when Layer 0 holds some.

    A store like that is the residue of a build that died after creating the file;
    reusing it would report a clean load of nothing.

    Raises:
        StoreError: If ``stats`` has no records and a sealed run reports results.
    """
    if checked_mode(project) == "openalex":
        # One identification source: Scopus runs are present but unused (ADR 0042 Decision 3).
        if stats.openalex_records_loaded:
            return
        for search_dir in _sealed_openalex_search_run_dirs(project.raw_dir):
            search = OpenAlexSearchRunManifest.model_validate_json(
                (search_dir / RUN_MANIFEST_FILENAME).read_text(encoding="utf-8")
            )
            if (search.total_count or 0) > 0:
                raise StoreError(
                    f"{project.db_path} holds no records but {search_dir.name} in "
                    f"raw/{OPENALEX_SEARCH_DIRNAME}/ reports {search.total_count:,} works. Either "
                    "the build died early or none of those works is loadable (see the "
                    "malformed_entries table). Run `prismabib build <slug> --rebuild`: it "
                    "rebuilds the store in the first case, and in the second it refuses "
                    "(naming the unloadable works), because a capture with nothing loadable is "
                    "broken: capture again."
                )
        return
    if stats.records_loaded:
        return
    for run_dir in _sealed_run_dirs(project.raw_dir):
        manifest = RunManifest.model_validate_json(
            (run_dir / RUN_MANIFEST_FILENAME).read_text(encoding="utf-8")
        )
        if manifest.total_results > 0:
            raise StoreError(
                f"{project.db_path} holds no records but {run_dir.name} in raw/ reports "
                f"{manifest.total_results:,} results, so it is not a complete build. "
                "Re-capture that run or inspect its page files in raw/; a rebuild reproduces "
                "this store until raw/ is fixed, so call build_store(project, rebuild=True) "
                "only after that."
            )


#: The build's declared safe points, in order. Each is reported to ``on_progress`` and then
#: checked against the cancel signal, so a cancel stops the build there with the previous
#: store untouched. None lies after the store is installed: from then on the build is not
#: cancellable, because stopping would leave the store and Layer 2 disagreeing.
BUILD_SAFE_POINTS: Final[tuple[str, ...]] = (
    "start",
    "search_runs",
    "abstract_runs",
    "openalex_runs",
    "cascade_runs",
    "fulltext_runs",
    "registrations",
    "write",
)


def build_store(project: Project, *, rebuild: bool = False) -> StoreStats:
    """(Re)build ``project``'s Layer 1 store; see :func:`build_store_cancellable`.

    Args:
        project: The project to build the store for.
        rebuild: As in :func:`build_store_cancellable`.

    Returns:
        The summary counts for the store as it now stands.
    """
    return build_store_cancellable(project, rebuild=rebuild)


def build_store_cancellable(
    project: Project,
    *,
    rebuild: bool = False,
    cancel: threading.Event | None = None,
    on_progress: ProgressCallback | None = None,
) -> StoreStats:
    """(Re)build ``project``'s Layer 1 DuckDB store from Layer 0 (BUILD_PLAN line 891).

    This is the one function BUILD_PLAN §2.2 requires Layer 1 to be
    reconstructible by: it always derives every row from
    ``project.raw_dir``'s sealed run directories and the checked-in
    ``schema.sql``, never from anything already in ``project.db_path``.

    Args:
        project: The project to build the store for.
        rebuild: When ``False`` (the default) and ``project.db_path``
            already exists, this call does no work beyond reading back
            current counts -- an idempotent no-op reuse of the existing
            store (S03-AC4: calling this twice never duplicates a row,
            since the second call does not load anything a second time).
            When ``True``, or when no store exists yet, the store is fully
            rebuilt from Layer 0 into a temporary file beside ``project.db_path``
            and moved over it only once complete, so a failed or interrupted
            rebuild leaves any existing store untouched -- the
            only path that guarantees byte-stable table checksums against
            the current Layer 0 content (S03-AC1) and that "deleting
            corpus.duckdb and rebuilding loses nothing" (S03-AC3).

    A Layer 0 entry that cannot be turned into a record does not abort the
    load. It is skipped, written to ``malformed_entries``, reported in
    ``StoreStats.malformed_entries_skipped``, logged individually, and warned
    about once at the end -- but only up to a point: past
    :func:`_guard_against_unloadable_capture`'s threshold the capture is
    broken rather than blemished, and this raises instead of returning a
    corpus that is quietly short.

    Returns:
        Summary counts for the store as it now stands; see
        :class:`StoreStats`. On the ``rebuild=False`` reuse path, every field
        -- ``duplicate_doi_groups``, ``duplicate_records``,
        ``unmapped_country_values`` and ``malformed_entries_skipped``
        included -- is recomputed fresh from the existing table content via
        the same queries as a full build (they are cheap, stateless queries,
        not a cached value that could go stale). Only the *loading itself* is
        skipped, never the reporting.

    Also accepts ``cancel``, a signal checked at each of :data:`BUILD_SAFE_POINTS`: when
    set, the build stops with :class:`~prismabib.errors.OperationCancelled`, removes its
    temporary file and leaves the previous store, if any, untouched. ``on_progress`` is
    called with a :class:`~prismabib.progress.ProgressEvent` at each safe point and after
    each cascade run, so a caller sees the cascade's progress.

    Raises:
        OperationCancelled: If ``cancel`` was set at a safe point.
        StoreError: If ``project.db_path`` exists, ``rebuild`` is
            ``False``, and it does not look like a Layer 1 store this
            function created (e.g. wrong schema); if an existing store
            has no records although a sealed run in ``raw/`` reports results
            (``rebuild=False`` only; see
            :func:`_refuse_empty_store_over_populated_raw`); if a finished
            rebuild cannot replace the existing store (see
            :func:`_install_store`); if so many Layer 0 entries could
            not be turned into records that the capture itself is unusable
            (see :func:`_guard_against_unloadable_capture`, which leaves the
            existing store, or none, rather than a half-loaded one); or if DuckDB
            refuses to open the file for any other reason.
    """
    db_path = project.db_path

    def safe_point(phase: str, done: int = 0, total: int | None = None) -> None:
        checkpoint(cancel, on_progress, phase, done, total)

    if not rebuild and db_path.is_file():
        connection = connect(project, read_only=True)
        try:
            stats = _stats_from_connection(connection, rebuilt=False)
        except duckdb.Error as exc:
            raise StoreError(
                f"{db_path} exists but does not look like a Layer 1 store built "
                f"by build_store ({exc}). Call build_store(project, rebuild=True) "
                "to recreate it."
            ) from exc
        finally:
            connection.close()
        _refuse_empty_store_over_populated_raw(project, stats)
        return stats

    # Built beside the store and swapped in only when complete: any failure
    # (including KeyboardInterrupt) discards the build and leaves the old store as it was.
    source_mode = checked_mode(project)
    had_provenance = _store_has_provenance(db_path)
    build_path = db_path.with_name(db_path.name + ".tmp")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    _remove_build_files(build_path)
    installed = False
    try:
        safe_point("start")
        try:
            connection = duckdb.connect(str(build_path))
        except duckdb.Error as exc:
            raise StoreError(f"Could not open the Layer 1 store at {build_path}: {exc}") from exc
        try:
            _reset_schema(connection)
            accumulator = _Accumulator()
            # One identification source per project (ADR 0042 Decision 3, `build`): the other
            # kind of search run is reported as present and not loaded.
            scopus_runs = _sealed_run_dirs(project.raw_dir)
            search_runs = _sealed_openalex_search_run_dirs(project.raw_dir)
            safe_point("search_runs", 0, len(scopus_runs) + len(search_runs))
            if source_mode == "openalex":
                unused, unused_kind = scopus_runs, "scopus_search"
                for search_run_dir in search_runs:
                    _load_openalex_search_run(accumulator, search_run_dir)
                _settle_malformed_search_works(accumulator)
                _guard_against_unloadable_openalex_capture(accumulator)
                _finalise_openalex_search(accumulator)
            else:
                unused, unused_kind = search_runs, "openalex_search"
                for run_dir in scopus_runs:
                    _load_search_run(accumulator, project.raw_dir, run_dir)
            if unused:
                logger.warning(
                    "store.load.search_runs_present_but_unused",
                    kind=unused_kind,
                    source_mode=source_mode,
                    run_ids=[d.name for d in unused],
                )
            _resolve_pending_snapshots(accumulator)
            _guard_against_unloadable_capture(accumulator)
            # Abstract runs are folded in only after every search run: their
            # records must already be in `accumulator.seen_record_ids` for
            # `_load_abstract_run` to tell "in this corpus" from "unmatched"
            # apart, and their subject-area data must be able to supersede
            # anything `_load_run` accumulated (ADR 0018). Never subject to
            # the malformed-entry ratio guard above -- that guard exists for
            # a broken *search* capture, and an abstract run identifies no
            # record for it to have an opinion about.
            safe_point("abstract_runs")
            for abstract_run_dir in _sealed_abstract_run_dirs(project.raw_dir):
                _load_abstract_run(accumulator, abstract_run_dir)
            # OpenAlex runs (ADR 0031), after the search runs for the same
            # reason as abstract runs; topics are accumulated last so Scopus
            # keywords keep their `term_raw` (ADR 0030 Decision 3).
            openalex_index = _openalex_record_index(accumulator)
            safe_point("openalex_runs")
            for openalex_run_dir in _sealed_openalex_run_dirs(project.raw_dir):
                _load_openalex_run(accumulator, openalex_run_dir, openalex_index)
            # Scopus cascade runs (ADR 0041 Decision 6): affiliations for levels 2 and 3, and the
            # authors and author keywords of RDF runs. Before the topics, so that an RDF keyword
            # keeps its `term_raw` over a topic with the same normalised term.
            cascade_run_dirs = _sealed_cascade_run_dirs(project.raw_dir)
            safe_point("cascade_runs", 0, len(cascade_run_dirs))
            for done, cascade_run_dir in enumerate(cascade_run_dirs, start=1):
                _load_cascade_run(accumulator, cascade_run_dir, openalex_index)
                safe_point("cascade_runs", done, len(cascade_run_dirs))
            # After the cascade runs: an RDF run answers subject areas too (#490 Decision 27).
            _finalise_subject_areas(accumulator)
            _accumulate_rdf_keywords(accumulator)
            _finalise_openalex_topics(accumulator)
            if accumulator.unmatched_openalex_identifiers:
                logger.warning(
                    "store.load.unmatched_openalex_identifiers",
                    count=len(accumulator.unmatched_openalex_identifiers),
                )
            # Full-text runs, same reasoning as abstract runs above: they live
            # under `project.fulltext_dir`, an entirely separate tree from
            # `raw/` (ADR 0019 Decision 0 -- licensed content never sits near
            # the Layer 0 archive), but the fold-in order still matters:
            # `accumulator.seen_record_ids` must already be populated for
            # `_load_fulltext_run` to tell "in this corpus" from "unmatched"
            # apart, and section extraction (`_finalise_fulltext_sections`)
            # needs every run's resolved assets collected first.
            safe_point("fulltext_runs")
            for fulltext_run_dir in sealed_fulltext_run_dirs(project.fulltext_dir):
                _load_fulltext_run(accumulator, fulltext_run_dir)
            _finalise_fulltext_sections(accumulator)
            # Registrations (ADR 0029/0032): after every Scopus record is known, so a
            # registration a Scopus record now holds is superseded rather than loaded.
            safe_point("registrations")
            pending_supersedes = _fold_registrations(project, accumulator)
            provenance_report = _apply_provenance(project, accumulator)
            provenance_report["registered_openalex_overlap"] = len(
                accumulator.registration_overlaps
            )
            if had_provenance is not None:
                provenance_report["previous_store_had_provenance"] = int(had_provenance)
            safe_point("write")  # the last: past it the store is written and installed
            _write_accumulator(connection, accumulator)
            stats = _stats_from_connection(
                connection,
                rebuilt=True,
                unmatched_abstract_record_ids=tuple(
                    sorted(accumulator.unmatched_abstract_record_ids)
                ),
                fulltext_runs_loaded=accumulator.fulltext_runs_loaded,
                unmatched_fulltext_record_ids=tuple(
                    sorted(accumulator.unmatched_fulltext_record_ids)
                ),
                provenance_report=provenance_report,
            )
        finally:
            connection.close()
        _install_store(build_path, db_path, source_mode)
        installed = True
        # Layer 2 is touched only once the store is installed, so a failed build leaves
        # registrations.jsonl byte-identical.
        superseded = _append_supersedes(project, pending_supersedes)
        if superseded:
            logger.warning(
                "store.load.registrations_superseded",
                count=len(superseded),
                event_ids=superseded,
            )
    except BaseException:
        # Nothing but the build file is discarded; a store that exists is one the next plain
        # `prismabib build` reuses as a clean load, so a half-written one must never be
        # left under the real name.
        _remove_build_files(build_path)
        if installed:  # Layer 2 write failed after the swap: the store no longer matches it.
            with suppress(OSError):
                db_path.unlink(missing_ok=True)
        raise

    if stats.provenance_report.get("registered_openalex_overlap"):
        overlaps = accumulator.registration_overlaps
        logger.warning(
            "store.load.registered_and_openalex_record_overlap",
            count=len(overlaps),
            pairs=[
                {"register_event_id": e, "openalex_record_id": r, "match_rule": rule}
                for e, r, rule in overlaps[:_MAX_LOGGED_MALFORMED_ENTRIES]
            ],
            truncated=len(overlaps) > _MAX_LOGGED_MALFORMED_ENTRIES,
        )
    unapplied = {
        key: int(stats.provenance_report.get(key, 0))
        for key in (
            "manual_superseded",
            "manual_orphaned",
            "conflict_resolution_orphaned",
            "conflict_resolution_stale",
        )
    }
    if any(unapplied.values()):  # never silent: an event the build did not apply is named
        logger.warning("store.load.provenance_folds_not_applied", **unapplied)
    if had_provenance is False:
        logger.warning("store.load.previous_store_had_no_provenance", db_path=str(db_path))
    if stats.malformed_entries_skipped:
        skipped = stats.malformed_entries_skipped
        logger.warning(
            "store.load.malformed_entries_skipped",
            count=len(skipped),
            entries=skipped[:_MAX_LOGGED_MALFORMED_ENTRIES],
            truncated=len(skipped) > _MAX_LOGGED_MALFORMED_ENTRIES,
        )
    if stats.unmapped_country_values:
        logger.warning("store.load.unmapped_countries", values=stats.unmapped_country_values)
    if stats.unmatched_abstract_record_ids:
        unmatched = stats.unmatched_abstract_record_ids
        logger.warning(
            "store.load.unmatched_abstract_records",
            count=len(unmatched),
            record_ids=unmatched[:_MAX_LOGGED_MALFORMED_ENTRIES],
            truncated=len(unmatched) > _MAX_LOGGED_MALFORMED_ENTRIES,
        )
    if stats.unmatched_fulltext_record_ids:
        unmatched_fulltext = stats.unmatched_fulltext_record_ids
        logger.warning(
            "store.load.unmatched_fulltext_records",
            count=len(unmatched_fulltext),
            record_ids=unmatched_fulltext[:_MAX_LOGGED_MALFORMED_ENTRIES],
            truncated=len(unmatched_fulltext) > _MAX_LOGGED_MALFORMED_ENTRIES,
        )
    # `malformed_entries_skipped`/`unmatched_abstract_record_ids`/
    # `unmatched_fulltext_record_ids` are replaced by their lengths here on
    # purpose: the real capture that motivated the first had 1 skip, but a bad
    # one has thousands, and a single log event carrying every reference is
    # unreadable and expensive. The references are in `malformed_entries`
    # (queryable) or the warnings above, respectively.
    logger.info(
        "store.build_store.complete",
        **stats.model_dump(
            exclude={
                "malformed_entries_skipped",
                "unmatched_abstract_record_ids",
                "unmatched_fulltext_record_ids",
            }
        ),
        malformed_entries_skipped_count=len(stats.malformed_entries_skipped),
        unmatched_abstract_record_ids_count=len(stats.unmatched_abstract_record_ids),
        unmatched_fulltext_record_ids_count=len(stats.unmatched_fulltext_record_ids),
    )
    return stats


#: The non-``RAW`` stages whose membership is a pure function of Layer 1 and
#: ``criteria.yaml``, with no dependence on the Layer 2 decision log
#: (BUILD_PLAN line 950). Answered without loading ``decisions.jsonl`` at all.
_LAYER1_ONLY_STAGES: Final[frozenset[PrismaStage]] = frozenset(
    {PrismaStage.AUTOMATED, PrismaStage.LANGUAGE}
)


class Corpus:
    """Read-facing handle onto a Layer 1 store (BUILD_PLAN line 893-897).

    Every analysis module is meant to read the store through this class
    rather than issuing raw SQL against
    :func:`prismabib.store.db.connect` directly, so the PRISMA-stage
    semantics of :meth:`records`/:meth:`keywords` have exactly one
    implementation. :meth:`venues`, :meth:`affiliations` and :meth:`authors`
    (ADR 0022 Decision 9, Stage 7) extend that same one-implementation
    guarantee to the three other tables Stage 7's ``bibliometrics/`` package
    needs: same delegation to :meth:`_prisma_stage_record_ids`, same total
    ordering, same return of a :class:`polars.DataFrame`.
    """

    def __init__(self, connection: duckdb.DuckDBPyConnection) -> None:
        """Wrap an already-open DuckDB connection.

        Args:
            connection: A connection onto a Layer 1 store, typically from
                :func:`prismabib.store.db.connect` or :meth:`Corpus.open`.
        """
        self._connection = connection
        # Set by `open()`, never by this constructor: a bare
        # `Corpus(connection)` has no `Project` to resolve `criteria.yaml`
        # or the decision log against, so `records`/`keywords` for a
        # non-RAW stage must raise rather than silently having nothing to
        # delegate to. See `_prisma_stage_record_ids`.
        self._project: Project | None = None

    @classmethod
    def open(cls, project: Project, *, read_only: bool = True) -> Corpus:
        """Open ``project``'s Layer 1 store as a :class:`Corpus`.

        Args:
            project: The project whose store to open.
            read_only: Forwarded to :func:`prismabib.store.db.connect`.

        Returns:
            A new :class:`Corpus` handle, bound to ``project`` so
            :meth:`records`/:meth:`keywords` can answer a non-``RAW``
            stage.

        Raises:
            StoreError: If the store cannot be opened; see
                :func:`prismabib.store.db.connect`.
        """
        instance = cls(connect(project, read_only=read_only))
        instance._project = project
        return instance

    @property
    def keyword_kind(self) -> str:
        """The keyword kind the analyses read when the caller names none (ADR 0042 Decision 6).

        ``openalex-topic`` for a project in mode ``openalex``; ``author`` otherwise, and for a
        :class:`Corpus` built from a bare connection, which has no project to ask.
        """
        return "author" if self._project is None else _project_keyword_kind(self._project)

    def _prisma_stage_record_ids(self, stage: PrismaStage) -> frozenset[str]:
        """Delegate a non-``RAW`` :class:`~prismabib.stage.PrismaStage` to the Stage 4 engine.

        Args:
            stage: Any :class:`~prismabib.stage.PrismaStage` other than
                :attr:`~prismabib.stage.PrismaStage.RAW`.

        Returns:
            The record ids belonging to that PRISMA-flow set, per
            :mod:`prismabib.prisma.engine`.

        Raises:
            StoreError: If this :class:`Corpus` was constructed directly
                from a connection (:meth:`Corpus.__init__`) rather than via
                :meth:`Corpus.open`, so no :class:`~prismabib.project.Project`
                is available to resolve ``criteria.yaml`` or the decision
                log against.
            ConfigError: Forwarded from :mod:`prismabib.prisma.engine` if
                ``project.criteria.yaml`` fails to parse.
            LogError: Forwarded from :mod:`prismabib.prisma.engine` if the
                decision log fails to load. Raised only for the screened
                stages (``TITLE_ABSTRACT``/``FULLTEXT``/``INCLUDED``).
                ``AUTOMATED`` and ``LANGUAGE`` are pure functions of Layer 1
                and ``criteria.yaml`` (BUILD_PLAN line 950), so they are
                answered without reading the log at all and cannot fail on
                one that is corrupt or absent.
        """
        if self._project is None:
            raise StoreError(
                f"Corpus.records/keywords(stage={stage!r}) needs a project-bound "
                "Corpus -- open it with Corpus.open(project, ...) rather than "
                "constructing Corpus(connection) directly, so the Stage 4 PRISMA "
                "engine has a Project to resolve criteria.yaml and the decision "
                "log against."
            )
        # Function-local, not module-level: see the module docstring's
        # "PrismaStage delegates to the Stage 4 PRISMA engine" section for
        # why `store/` must not import `prisma/` at import time.
        #
        # `_capture_snapshot`, not the seven public `engine` functions, for
        # two reasons.
        #
        # It accepts an already-open connection, and this Corpus already
        # holds one. Each public function opens its own read-only connection
        # instead, and DuckDB refuses a second connection to the same file
        # from one process when the two disagree about configuration -- so
        # `Corpus.open(project, read_only=False)` (a frozen signature,
        # therefore a reachable public path) followed by `.records()` for
        # any non-RAW stage died on "Can't open a connection to same
        # database file with a different configuration than existing
        # connections".
        #
        # And it reads Layer 1, `criteria.yaml` and the decision log exactly
        # once, so the record ids returned here and the rows selected for
        # them describe one instant rather than several.
        from prismabib.prisma.engine import _capture_layer1, _capture_snapshot

        # `AUTOMATED` and `LANGUAGE` are pure functions of Layer 1 and
        # `criteria.yaml` (BUILD_PLAN line 950: computed, never logged), so
        # they are answered from a Layer 1 view that never touches Layer 2.
        # Reading the decision log for them would be worse than wasteful: it
        # would make `Corpus.records(stage=LANGUAGE)` fail with `LogError` on
        # a corrupt log whose contents cannot affect the answer, and -- since
        # `DecisionLog` opens `decisions.jsonl` with `O_CREAT` -- would
        # create a screening log for a project that has never screened.
        if stage in _LAYER1_ONLY_STAGES:
            layer1 = _capture_layer1(self._project, connection=self._connection)
            return layer1.automated if stage is PrismaStage.AUTOMATED else layer1.language

        snapshot = _capture_snapshot(self._project, connection=self._connection)
        # Every screened member of PrismaStage, so a stage added to the enum
        # without a set here fails the exhaustiveness check below rather
        # than silently returning the wrong flow set.
        stage_to_ids: dict[PrismaStage, frozenset[str]] = {
            PrismaStage.TITLE_ABSTRACT: snapshot.manual_abstract,
            PrismaStage.FULLTEXT: snapshot.manual_fulltext,
            # C == M_full (BUILD_PLAN line 948); PrismaStage.INCLUDED and
            # PrismaStage.FULLTEXT therefore name the same set by design.
            PrismaStage.INCLUDED: snapshot.manual_fulltext,
        }
        try:
            return stage_to_ids[stage]
        except KeyError:  # pragma: no cover - RAW never reaches here
            raise StoreError(
                f"Corpus._prisma_stage_record_ids received stage {stage!r}, which has "
                "no PRISMA-flow set. RAW is answered from Layer 1 directly by the "
                "caller and must never reach this method."
            ) from None

    def _query(self, sql: str, params: Sequence[Any] = ()) -> pl.DataFrame:
        """Run ``sql`` and materialise the result as a polars DataFrame.

        Args:
            sql: The query to run.
            params: Positional ``?`` parameters, if any.

        Returns:
            A :class:`polars.DataFrame` with one column per result column,
            in query order. Built from plain Python rows
            (``DuckDBPyConnection.fetchall()``) rather than DuckDB's own
            Arrow/pandas export, which would pull in ``pyarrow`` -- a
            dependency this stage may not add.
        """
        relation = self._connection.execute(sql, list(params))
        columns = [column[0] for column in relation.description] if relation.description else []
        rows = relation.fetchall()
        # `infer_schema_length=None` scans every row instead of polars' default first
        # 100. With the default, a column whose first 100 values are NULL is typed
        # Null, and row 101 raises `ComputeError: could not append value`. That is
        # ordinary data, not a pathological case: `records.doi` is nullable and a
        # corpus can easily open with 100 DOI-less conference papers. The 120-record
        # fixture cannot surface it, and it would first appear on a real corpus as a
        # crash inside the frozen `Corpus` contract.
        return pl.DataFrame(rows, schema=columns, orient="row", infer_schema_length=None)

    def _runs(self) -> pl.DataFrame:
        """Every row of ``runs``, unfiltered by PRISMA stage.

        Private, and deliberately not a fourth public accessor. ``runs`` is
        a Layer 0 provenance catalogue with no per-record membership, so
        there is nothing for :meth:`_prisma_stage_record_ids` to answer and
        a ``stage`` parameter would be meaningless on it -- which is exactly
        why ADR 0022 Decision 9's "``Corpus`` is three methods wider" stays
        true of the *public* contract.

        It lives here rather than in :mod:`prismabib.bibliometrics.base`
        (its only caller) so that the connection this class owns is not
        reached into from another package.

        Returns:
            ``run_id``, ``started_at``, ``criteria_version``; unordered,
            since every caller aggregates (max, distinct, filter) rather
            than reading row order.
        """
        return self._query("SELECT run_id, started_at, criteria_version FROM runs")

    def records(self, stage: PrismaStage = PrismaStage.INCLUDED) -> pl.DataFrame:
        """Return the ``records`` table for one named PRISMA set.

        Args:
            stage: Which PRISMA-flow record set to return.
                :attr:`~prismabib.stage.PrismaStage.RAW` (``S_raw``, every
                captured record) is answered directly from Layer 1; every
                other member is delegated to
                :meth:`_prisma_stage_record_ids` (the Stage 4 PRISMA
                engine) -- see the module docstring.

        Returns:
            Every column of ``records``, one row per record, ordered by
            ``record_id``.

        Raises:
            StoreError: If ``stage`` is not
                :attr:`~prismabib.stage.PrismaStage.RAW` and this
                :class:`Corpus` was not opened via :meth:`Corpus.open`; see
                :meth:`_prisma_stage_record_ids`.
            ConfigError: See :meth:`_prisma_stage_record_ids`.
            LogError: See :meth:`_prisma_stage_record_ids`.
        """
        if stage is PrismaStage.RAW:
            return self._query("SELECT * FROM records_all ORDER BY record_id")
        record_ids = self._prisma_stage_record_ids(stage)
        return self._query(
            "SELECT * FROM records_all WHERE record_id = ANY(?) ORDER BY record_id",
            [sorted(record_ids)],
        )

    def keywords(
        self, kind: str = "author", stage: PrismaStage = PrismaStage.INCLUDED
    ) -> pl.DataFrame:
        """Return keyword occurrences of one kind, for one named PRISMA set.

        Args:
            kind: One of :data:`RECORD_KEYWORD_KINDS` (``"author"``,
                ``"index"``, ``"openalex-topic"``; the ``record_keywords``
                CHECK, ADR 0030). Not validated here -- an unrecognised
                ``kind`` simply matches no rows. The default stays
                ``"author"``: no default reads topics.
            stage: See :meth:`records`; the same delegation applies.

        Returns:
            One row per (record, keyword) occurrence of ``kind``:
            ``record_id``, ``keyword_id``, ``term_raw``, ``term_norm``,
            ``kind``; ordered by ``record_id``, then ``term_norm``.

        Raises:
            StoreError: See :meth:`records`.
            ConfigError: See :meth:`_prisma_stage_record_ids`.
            LogError: See :meth:`_prisma_stage_record_ids`.
        """
        if stage is PrismaStage.RAW:
            return self._query(
                "SELECT rk.record_id, k.keyword_id, k.term_raw, k.term_norm, rk.kind "
                "FROM record_keywords rk JOIN keywords k ON k.keyword_id = rk.keyword_id "
                "WHERE rk.kind = ? ORDER BY rk.record_id, k.term_norm",
                [kind],
            )
        record_ids = self._prisma_stage_record_ids(stage)
        return self._query(
            "SELECT rk.record_id, k.keyword_id, k.term_raw, k.term_norm, rk.kind "
            "FROM record_keywords rk JOIN keywords k ON k.keyword_id = rk.keyword_id "
            "WHERE rk.kind = ? AND rk.record_id = ANY(?) ORDER BY rk.record_id, k.term_norm",
            [kind, sorted(record_ids)],
        )

    def citations(self, at: datetime | None = None) -> pl.DataFrame:
        """Return one citation-count row per record, as of a point in time.

        Args:
            at: The point in time to query "as of". When ``None`` (the
                default), the *latest* snapshot on record is used for every
                record, regardless of how long ago it was retrieved --
                this is the documented default behaviour BUILD_PLAN pins
                (`test_citations__query_without_date__uses_latest_snapshot`).
                When given, the most recent snapshot with
                ``retrieved_at <= at`` is used for each record; a record
                with no snapshot at or before ``at`` is simply absent from
                the result (its citation count "as of" that date is
                unknown, not zero).

        Returns:
            Columns ``record_id``, ``retrieved_at``, ``cited_by_count``,
            one row per record that has a qualifying snapshot, ordered by
            ``record_id``. Every citation figure this returns carries the
            ``retrieved_at`` it was true as of (BUILD_PLAN modelling note
            1) -- callers must not report ``cited_by_count`` without it.
        """
        ranked = (
            "SELECT record_id, retrieved_at, cited_by_count, "
            "ROW_NUMBER() OVER (PARTITION BY record_id ORDER BY retrieved_at DESC) AS rn "
            "FROM citation_snapshots"
        )
        if at is None:
            sql = f"SELECT record_id, retrieved_at, cited_by_count FROM ({ranked}) WHERE rn = 1 ORDER BY record_id"
            return self._query(sql)
        sql = (
            f"SELECT record_id, retrieved_at, cited_by_count FROM ({ranked} WHERE retrieved_at <= ?) "
            "WHERE rn = 1 ORDER BY record_id"
        )
        # Normalise the QUERY bound the same way the stored values were normalised on
        # write. Guarding only the write path is not enough: DuckDB converts an aware
        # datetime to host-local time here too, so the identical call against the
        # identical store returned 120 rows under UTC and 0 under UTC-6. Passing
        # `manifest.started_at` -- the most natural argument there is, and itself
        # timezone-aware -- lands exactly on the boundary, so the comparison flips
        # from "everything" to "nothing" purely on the reader's location.
        return self._query(sql, [_as_naive_utc(at)])

    def venues(self, stage: PrismaStage = PrismaStage.INCLUDED) -> pl.DataFrame:
        """Return one venue row per record, for one named PRISMA set.

        Added by ADR 0022 Decision 9 for Stage 7's ``bibliometrics/venues.py``,
        which needs the raw venue name and type alongside every record it
        counts -- the delegation to :meth:`_prisma_stage_record_ids` follows
        :meth:`records`/:meth:`keywords` exactly, so "the corpus" cannot
        drift between a venue count and a record count.

        Args:
            stage: See :meth:`records`; the same delegation applies.

        Returns:
            One row per record with a matching ``venues`` row, plus one per
            registered or OpenAlex-origin record (ADR 0032, owner decision A: its ``venue_id``,
            ``issn``, ``eissn`` and ``abbreviation`` are NULL; ``name`` and
            ``venue_type`` are its own) --
            ``record_id``, ``venue_id``, ``name``, ``issn``, ``eissn``,
            ``venue_type``, ``abbreviation`` -- ordered by ``record_id``. A
            Scopus record whose ``venue_id`` matches no ``venues`` row (unobserved
            in practice; every loaded entry carries a Scopus ``source-id``)
            is simply absent, matching ``report/tables.py::top_venues_table``'s
            existing ``JOIN`` (not ``LEFT JOIN``).

        Raises:
            StoreError: See :meth:`records`.
            ConfigError: See :meth:`_prisma_stage_record_ids`.
            LogError: See :meth:`_prisma_stage_record_ids`.
        """
        select = (
            # COALESCE: an OpenAlex search work may have no source (NULL), which the venue
            # statistics count as unnamed rather than crash on.
            "SELECT r.record_id, r.venue_id, COALESCE(r.venue_name, '') AS name, v.issn, v.eissn, "
            "r.venue_type, v.abbreviation FROM records_all r "
            "LEFT JOIN venues v ON r.venue_id = v.venue_id"
        )
        # A Scopus row with no matching venues row stays absent (the old inner join);
        # a registration or an OpenAlex search work never has one and is kept (ADR 0032
        # Decision 1, ADR 0042 Decision 6).
        keep = "(r.origin IN ('registered', 'openalex') OR v.venue_id IS NOT NULL)"
        if stage is PrismaStage.RAW:
            return self._query(f"{select} WHERE {keep} ORDER BY r.record_id")
        record_ids = self._prisma_stage_record_ids(stage)
        return self._query(
            f"{select} WHERE {keep} AND r.record_id = ANY(?) ORDER BY r.record_id",
            [sorted(record_ids)],
        )

    def affiliations(self, stage: PrismaStage = PrismaStage.INCLUDED) -> pl.DataFrame:
        """Return one affiliation row per (record, affiliation), for one named PRISMA set.

        Added by ADR 0022 Decision 9 for ``bibliometrics/geography.py``, which
        needs every affiliation a record carries (a record can carry several,
        which is exactly what ``full``/``fractional`` country-counting counts
        over). Fans out through ``record_affiliations`` the same way
        :meth:`keywords` fans out through ``record_keywords``.

        Args:
            stage: See :meth:`records`; the same delegation applies.

        Returns:
            ``record_id``, ``afid``, ``name``, ``city``, ``country_iso3``,
            one row per (record, affiliation), ordered by ``record_id``
            then ``afid`` -- a total order, since ``afid`` is the
            ``affiliations`` primary key. A record with no
            ``record_affiliations`` row (no affiliation data at all) is
            simply absent; :mod:`prismabib.bibliometrics.geography` is what
            buckets that as ``"UNK"``, not this accessor -- the same
            division of labour as :meth:`citations` returning "unknown as
            of" as absence rather than as a sentinel row.

        Raises:
            StoreError: See :meth:`records`.
            ConfigError: See :meth:`_prisma_stage_record_ids`.
            LogError: See :meth:`_prisma_stage_record_ids`.
        """
        select = (
            "SELECT ra.record_id, a.afid, a.name, a.city, a.country_iso3 "
            "FROM record_affiliations ra JOIN affiliations a ON a.afid = ra.afid"
        )
        if stage is PrismaStage.RAW:
            return self._query(f"{select} ORDER BY ra.record_id, a.afid")
        record_ids = self._prisma_stage_record_ids(stage)
        return self._query(
            f"{select} WHERE ra.record_id = ANY(?) ORDER BY ra.record_id, a.afid",
            [sorted(record_ids)],
        )

    def authors(self, stage: PrismaStage = PrismaStage.INCLUDED) -> pl.DataFrame:
        """Return one author row per (record, author), for one named PRISMA set.

        Added by ADR 0022 Decision 9 for ``bibliometrics/network.py``'s
        co-authorship graph. Fans out through ``record_authors`` the same
        way :meth:`keywords` fans out through ``record_keywords``.

        Args:
            stage: See :meth:`records`; the same delegation applies.

        Returns:
            ``record_id``, ``author_id``, ``surname``, ``given_name``,
            ``position``, one row per (record, author), ordered by
            ``record_id``, then ``position`` (a paper's byline order), then
            ``author_id`` as a final tie-break so the ordering is total even
            if two authors on one record were ever loaded at the same
            position. An author with no stable Scopus ``author_id`` (the
            ``dc:creator``-only fallback documented at
            ``store/load.py::_authors_from_entry``) has no
            ``record_authors`` row at all and is simply absent here, exactly
            as it is absent from ``authors``/``record_authors`` today.

        Raises:
            StoreError: See :meth:`records`.
            ConfigError: See :meth:`_prisma_stage_record_ids`.
            LogError: See :meth:`_prisma_stage_record_ids`.
        """
        select = (
            "SELECT ra.record_id, ra.author_id, a.surname, a.given_name, ra.position "
            "FROM record_authors ra JOIN authors a ON a.author_id = ra.author_id"
        )
        order = "ORDER BY ra.record_id, ra.position, ra.author_id"
        if stage is PrismaStage.RAW:
            return self._query(f"{select} {order}")
        record_ids = self._prisma_stage_record_ids(stage)
        return self._query(f"{select} WHERE ra.record_id = ANY(?) {order}", [sorted(record_ids)])


__all__ = [
    "BUILD_SAFE_POINTS",
    "Corpus",
    "StoreStats",
    "build_store",
    "build_store_cancellable",
]
