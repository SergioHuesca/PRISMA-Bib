"""Shared test-only helpers for Stage 3's ``store/`` suite (BUILD_PLAN §Stage 3).

Kept out of ``tests/builders.py`` deliberately: ``SyntheticCorpus`` builds
:class:`~prismabib.models.Record` objects (Stage 1's domain layer), while
everything here builds *Layer 0 on-disk fixtures* -- raw ``page-NNNN.jsonl``
files and ``manifest.json`` -- which is a different concern (BUILD_PLAN §2.2
shape) that only Stage 3's loader tests need.

Nothing here imports from ``tests.builders`` or vice versa; the two modules
compose (a test could feed a ``SyntheticCorpus``-built ``Record``'s fields
into :func:`make_entry`) without depending on each other.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

import duckdb

import prismabib
from prismabib.capture.layout import ABSTRACTS_DIRNAME
from prismabib.capture.manifest import AbstractRunManifest, AbstractUnavailable, RunManifest
from prismabib.project import Project
from prismabib.sources.scopus import ScopusClient

#: The frozen reference fixture project (BUILD_PLAN §3.7.5, line 536).
#: Read-only: callers that need to run ``build_store`` against it must go
#: through :func:`copy_reference_project`, never point ``build_store`` at
#: this path directly -- that would write ``store/corpus.duckdb`` into a
#: checked-in, version-controlled directory.
REFERENCE_PROJECT_DIR = Path(__file__).parent / "fixtures" / "projects" / "reference"

#: The real, checked-in Layer 1 schema DDL -- not a private
#: ``prismabib.store.load`` symbol, so this helper does not depend on that
#: module's internal naming.
SCHEMA_SQL_PATH = Path(prismabib.__file__).parent / "store" / "schema.sql"


def reference_run_dir() -> Path:
    """Return the reference fixture's single sealed Layer 0 run directory.

    Returns:
        The one directory under ``REFERENCE_PROJECT_DIR / "raw"`` (found by
        listing rather than hard-coding the run id, so a future regeneration
        of the fixture under a different run id does not break every caller).
    """
    (run_dir,) = sorted(path for path in (REFERENCE_PROJECT_DIR / "raw").iterdir() if path.is_dir())
    return run_dir


def read_reference_entry(payload_file: str, line: int) -> dict[str, Any]:
    """Read one raw Scopus entry from the reference fixture, by page and line.

    Args:
        payload_file: A page filename under :func:`reference_run_dir`, e.g.
            ``"page-0000.jsonl"``.
        line: The 0-based line index within that file (BUILD_PLAN's Stage 3
            README location table, ``tests/fixtures/projects/reference/README.md``).

    Returns:
        The parsed entry at that line.
    """
    path = reference_run_dir() / payload_file
    with path.open("r", encoding="utf-8") as handle:
        raw_line = next(text for index, text in enumerate(handle) if index == line)
    return dict(json.loads(raw_line))


def copy_reference_project(tmp_path: Path) -> Project:
    """Build a fresh, writable :class:`Project` whose ``raw/`` is the reference fixture.

    Args:
        tmp_path: A pytest ``tmp_path`` (or equivalent) to build the project
            under.

    Returns:
        A :class:`Project` with a full §2.3 skeleton (``Project.init``) whose
        ``raw/`` directory contents are copied from
        :data:`REFERENCE_PROJECT_DIR`'s ``raw/`` -- never the checked-in
        fixture directory itself, so a test calling ``build_store`` against
        the result never writes ``store/corpus.duckdb`` under version
        control.
    """
    project = Project.init("reference", title="Reference fixture (test copy)", root=tmp_path)
    shutil.copytree(REFERENCE_PROJECT_DIR / "raw", project.raw_dir, dirs_exist_ok=True)
    return project


def create_schema(connection: duckdb.DuckDBPyConnection) -> None:
    """Execute the real, checked-in ``schema.sql`` against ``connection``.

    Args:
        connection: An open, writable DuckDB connection with no Layer 1
            tables yet (typically a fresh ``duckdb.connect(":memory:")``).
    """
    connection.execute(SCHEMA_SQL_PATH.read_text(encoding="utf-8"))


_REGISTERED_FIELDS = ("abstract", "authors", "affiliations")
_PROVENANCE_SUFFIXES = ("source", "level", "outcome", "payload_ref")
#: The columns after ``registered_ts`` that the defaults leave to the schema (ADR 0041, ADR 0050).
_REGISTERED_OPTIONAL = (
    "authors_json", "affiliations_json", "keywords_json", "route", "direction", "seed_record_id",
    "round", "source", "semantic_scholar_id",
)  # fmt: skip


def insert_registered_record(
    connection: duckdb.DuckDBPyConnection, record_id: str = "registered:ev-1", **overrides: Any
) -> dict[str, Any]:
    """Insert one row into ``registered_records`` (ADR 0032); test scaffolding only.

    The real fold from ``registrations.jsonl`` belongs to a later batch; until it
    exists, this is how a test gives a reader a registration to read. The defaults
    are a valid, passing registration (an English-agnostic journal article).

    Args:
        connection: A writable DuckDB connection onto a built store.
        record_id: The row's ``record_id`` (``registered:<event_id>``).
        **overrides: Any ``registered_records`` column to override.

    Returns:
        The full row as inserted, keyed by column.
    """
    row: dict[str, Any] = {
        "record_id": record_id,
        "event_id": record_id.removeprefix("registered:"),
        "doi": "10.5555/registered.1",
        "title": "A Registered Work",
        "abstract": "An OpenAlex abstract.",
        "year": 2021,
        "doc_type": "article",
        "language": None,
        "venue_type": "journal",
        "venue_name": "Journal of Registered Things",
        "openalex_id": "https://openalex.org/W1",
        "payload_file": "run-0001/response-0001.jsonl",
        "payload_line": 0,
        "match_rule": "doi",
        "reviewer": "kp",
        # A literal, not a datetime: the column is a naive TIMESTAMP, and DuckDB casts an aware
        # datetime through the session time zone, which would make the row machine-dependent.
        "registered_ts": "2026-10-22 12:00:00",
    }
    provenance = [f"{f}_{s}" for f in _REGISTERED_FIELDS for s in _PROVENANCE_SUFFIXES]
    unknown = set(overrides) - set(row) - set(provenance) - set(_REGISTERED_OPTIONAL)
    if unknown:
        raise KeyError(f"not a registered_records column: {sorted(unknown)}")
    row.update(overrides)
    # ADR 0051: the provenance cells the loader derives from the row's own body, unless given.
    ref = f"{row['payload_file']}#{row['openalex_id'] or row.get('semantic_scholar_id') or ''}"
    held = {
        "abstract": (row["abstract"] is not None, row.get("source", "openalex")),
        "authors": (row.get("authors_json") is not None, row.get("source", "openalex")),
        "affiliations": (row.get("affiliations_json") is not None, "openalex"),
    }
    for field_name, (present, source) in held.items():
        cells = (source, 4, "value", ref) if present else ("unavailable", 0, "unavailable", None)
        for suffix, cell in zip(_PROVENANCE_SUFFIXES, cells, strict=True):
            row.setdefault(f"{field_name}_{suffix}", cell)
    columns = ", ".join(row)
    connection.execute(
        f"INSERT INTO registered_records ({columns}) VALUES ({', '.join('?' for _ in row)})",
        list(row.values()),
    )
    return row


def write_sealed_run(
    raw_dir: Path,
    run_id: str,
    entries: list[dict[str, Any]],
    *,
    started_at: datetime,
    query: str = 'TITLE-ABS-KEY("test query")',
    total_results: int | None = None,
    criteria_version: str = "1.0.0",
    view: str = "COMPLETE",
) -> Path:
    """Write one sealed Layer 0 run directory by hand, new true-JSONL format.

    A minimal, from-scratch stand-in for
    :func:`prismabib.capture.writer.capture_search` -- everything Stage 3's
    loader needs (``page-0000.jsonl`` as true JSON Lines, plus
    ``manifest.json``), nothing it does not (no ``page-NNNN.meta.json``, no
    ``cursor.json``: the loader never reads either).

    Args:
        raw_dir: The project's ``raw/`` directory (``project.raw_dir``).
        run_id: The run's directory name. Must sort correctly relative to
            any other run written into the same ``raw_dir`` if traversal
            order matters to the calling test (BUILD_PLAN's "sorted run_id,
            oldest first" ordering -- see ``store/load.py``'s module
            docstring).
        entries: The Scopus entries for this run's one page, one per line,
            in the order written (BUILD_PLAN §2.2: true JSON Lines).
        started_at: The run's ``RunManifest.started_at`` -- also the
            ``retrieved_at`` every entry's citation snapshot is stamped
            with (see ``store/load.py``'s "Citation snapshots" section).
        query: The recorded query string; content is irrelevant to the
            loader beyond being stored verbatim in ``runs.query``.
        total_results: ``RunManifest.total_results``; defaults to
            ``len(entries)`` when omitted.
        criteria_version: ``RunManifest.criteria_version``.

    Returns:
        The written run directory.
    """
    run_dir = raw_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    payload_file = "page-0000.jsonl"
    lines = [json.dumps(entry, sort_keys=True, separators=(",", ":")) for entry in entries]
    text = "".join(f"{line}\n" for line in lines)
    (run_dir / payload_file).write_text(text, encoding="utf-8", newline="\n")

    payload_sha256 = hashlib.sha256((run_dir / payload_file).read_bytes()).hexdigest()
    manifest = RunManifest(
        run_id=run_id,
        started_at=started_at,
        finished_at=started_at,
        endpoint="https://api.elsevier.com/content/search/scopus",
        query=query,
        view=view,  # type: ignore[arg-type]
        total_results=total_results if total_results is not None else len(entries),
        pages_fetched=1,
        payload_files=[payload_file],
        payload_sha256=payload_sha256,
        client_version="0.1.0",
        criteria_version=criteria_version,
    )
    if view == "STANDARD":
        _write_paging_record(run_dir, query, manifest.total_results)
    (run_dir / "manifest.json").write_text(
        manifest.model_dump_json(indent=2), encoding="utf-8", newline="\n"
    )
    return run_dir


def _write_paging_record(run_dir: Path, query: str, total: int) -> None:
    """The minimal paging record a sealed STANDARD run carries: no raw page, one part, no pass."""
    body: dict[str, Any] = {
        "version": 1,
        "query": query,
        "view": "STANDARD",
        "total": total,
        "beyond_measured_size": False,
        "outcome": "sealed",
        "reason": None,
        "parts": [],
        "passes": [],
        "repeated_entries": 0,
        "refused": [],
        "entries_without_eid": [],
        "raw_files": [],
    }
    canonical = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    record = {**body, "digest": hashlib.sha256(canonical.encode()).hexdigest()}
    (run_dir / "paging-record.json").write_text(json.dumps(record), encoding="utf-8", newline="\n")


def make_entry(
    *,
    eid: str,
    title: str = "A Synthetic Study",
    cover_date: str = "2020-01-01",
    doi: str | None = None,
    dc_identifier: str | None = None,
    authkeywords: str | None = None,
    language: str | None = "English",
    citedby_count: int = 0,
    description: str | None = "A synthetic abstract.",
    affiliation: Any = None,
    author: Any = None,
    subtype_description: str = "Article",
    source_id: str = "1000001",
    publication_name: str = "Journal of Synthetic Testing",
) -> dict[str, Any]:
    """Build one minimal, hand-authored Scopus Search API entry.

    Every field ``store/load.py`` treats as required (``eid``, ``dc:title``,
    ``prism:coverDate``) is always present; everything else is present only
    when the caller supplies it, matching Scopus's own "absent, not null"
    convention for optional fields (see ``store/load.py``'s module
    docstring on ``authkeywords``/``dc:description``).

    Args:
        eid: The Scopus EID, e.g. ``"2-s2.0-800000000001"``.
        title: ``dc:title``.
        cover_date: ``prism:coverDate``, ISO ``YYYY-MM-DD``.
        doi: ``prism:doi``, omitted entirely when ``None``.
        dc_identifier: ``dc:identifier``; defaults to
            ``f"SCOPUS_ID:{eid.rsplit('-', 1)[-1]}"`` when omitted, matching
            the reference fixture's own convention.
        authkeywords: The raw ``"term | term | ..."`` string, omitted
            entirely when ``None`` (never an empty string -- BUILD_PLAN's
            "no phantom keyword" case needs the key itself absent).
        language: ``language``, omitted entirely when ``None``.
        citedby_count: ``citedby-count`` (int; entry stores it as a string,
            matching the real wire format).
        description: ``dc:description``, omitted entirely when ``None``.
        affiliation: ``affiliation``, omitted entirely when ``None``.
        author: ``author``, omitted entirely when ``None``.
        subtype_description: ``subtypeDescription``.
        source_id: ``source-id``.
        publication_name: ``prism:publicationName``.

    Returns:
        The entry dict.
    """
    entry: dict[str, Any] = {
        "eid": eid,
        "dc:identifier": dc_identifier or f"SCOPUS_ID:{eid.rsplit('-', 1)[-1]}",
        "dc:title": title,
        "prism:coverDate": cover_date,
        "subtypeDescription": subtype_description,
        "source-id": source_id,
        "prism:publicationName": publication_name,
        "prism:aggregationType": "Journal",
        "citedby-count": str(citedby_count),
        "openaccess": "0",
    }
    if doi is not None:
        entry["prism:doi"] = doi
    if authkeywords is not None:
        entry["authkeywords"] = authkeywords
    if language is not None:
        entry["language"] = language
    if description is not None:
        entry["dc:description"] = description
    if affiliation is not None:
        entry["affiliation"] = affiliation
    if author is not None:
        entry["author"] = author
    return entry


def make_abstract_entry(
    *,
    eid: str,
    dc_identifier: str | None = None,
    subject_areas: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Build one minimal, hand-authored Abstract Retrieval payload line (ADR 0018).

    Args:
        eid: The Scopus EID, e.g. ``"2-s2.0-800000000001"`` -- read out via
            ``store/load.py``'s ``coredata.eid`` -> ``scopus:<eid>``
            convention, the same one :func:`make_entry` uses for a search
            entry's top-level ``eid``.
        dc_identifier: ``coredata["dc:identifier"]``; defaults to
            ``f"SCOPUS_ID:{eid.rsplit('-', 1)[-1]}"``, matching
            :func:`make_entry`'s own convention.
        subject_areas: Each dict one Scopus subject-area entry, e.g.
            ``{"@code": "2202", "@abbrev": "ENGI", "$": "Aerospace Engineering"}``.
            ``None`` or ``[]`` omits the ``subject-areas`` key entirely,
            matching real Scopus behaviour for a record with none (see
            ``tests/fixtures/cassettes/abstract-full-no-subject-areas.json``).
            A single-item list is written as a lone mapping, not a one-item
            list -- Scopus's own scalar-vs-list inconsistency
            (``abstract-full-single-subject-area.json`` vs.
            ``abstract-full-multi-subject-area.json``), which
            ``store/load.py``'s loader must (and does) normalise.

    Returns:
        One verbatim ``{"abstracts-retrieval-response": {...}}`` payload
        line.
    """
    coredata: dict[str, Any] = {
        "eid": eid,
        "dc:identifier": dc_identifier or f"SCOPUS_ID:{eid.rsplit('-', 1)[-1]}",
    }
    retrieval: dict[str, Any] = {"coredata": coredata}
    if subject_areas:
        entries: Any = subject_areas[0] if len(subject_areas) == 1 else subject_areas
        retrieval["subject-areas"] = {"subject-area": entries}
    return {"abstracts-retrieval-response": retrieval}


def write_sealed_abstract_run(
    raw_dir: Path,
    run_id: str,
    entries: list[dict[str, Any]],
    *,
    started_at: datetime,
    finished_at: datetime | None = None,
    source_run_ids: list[str] | None = None,
    unavailable: list[AbstractUnavailable] | None = None,
    records_requested: int | None = None,
    client_version: str = "0.1.0",
    criteria_version: str = "1.0.0",
) -> Path:
    """Write one sealed Layer 0 abstract-retrieval run directory by hand (ADR 0018).

    A minimal, from-scratch stand-in for
    :func:`prismabib.capture.enrich.capture_abstracts` -- everything the
    Layer 1 abstract-run loader needs (one ``abstracts-0000.jsonl`` of
    verbatim, canonically-encoded Abstract Retrieval responses plus
    ``manifest.json``), nothing it does not (no ``progress.json``: the
    loader never reads it, and a real run deletes it on seal anyway).

    Args:
        raw_dir: The project's ``raw/`` directory (``project.raw_dir``).
        run_id: The run's directory name under ``raw/abstracts/``. Must sort
            correctly relative to any other abstract run written into the
            same ``raw_dir`` if traversal order matters to the calling test
            (ADR 0018's "the later run wins" rule for ``subject_areas``).
        entries: The verbatim ``{"abstracts-retrieval-response": {...}}``
            payload objects (see :func:`make_abstract_entry`), one per line,
            in the order written. All go into a single
            ``abstracts-0000.jsonl`` -- multi-file batching is
            ``capture_abstracts``'s own concern (``BATCH_SIZE``), not the
            loader's, which reads ``manifest.payload_files`` in order
            regardless of how many there are.
        started_at: The run's ``AbstractRunManifest.started_at``.
        finished_at: ``AbstractRunManifest.finished_at``; defaults to
            ``started_at``.
        source_run_ids: ``AbstractRunManifest.source_run_ids``; defaults to
            ``[]``.
        unavailable: ``AbstractRunManifest.unavailable`` -- records this run
            could not fetch (``"not_found"``/``"not_entitled"``) or fetched
            with no subject areas (``"no_subject_areas"``, redundant with a
            payload line the loader already reads as ``"none_assigned"``);
            defaults to ``[]``.
        records_requested: ``AbstractRunManifest.records_requested``;
            defaults to ``len(entries) + len(unavailable)``.
        client_version: ``AbstractRunManifest.client_version``.
        criteria_version: ``AbstractRunManifest.criteria_version``.

    Returns:
        The written run directory (``raw/abstracts/<run_id>/``).
    """
    run_dir = raw_dir / ABSTRACTS_DIRNAME / run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    payload_file = "abstracts-0000.jsonl"
    lines = [json.dumps(entry, sort_keys=True, separators=(",", ":")) for entry in entries]
    text = "".join(f"{line}\n" for line in lines)
    (run_dir / payload_file).write_text(text, encoding="utf-8", newline="\n")

    resolved_unavailable = unavailable if unavailable is not None else []
    payload_sha256 = hashlib.sha256((run_dir / payload_file).read_bytes()).hexdigest()
    manifest = AbstractRunManifest(
        run_id=run_id,
        started_at=started_at,
        finished_at=finished_at if finished_at is not None else started_at,
        endpoint=ScopusClient.ABSTRACT_ENDPOINT_TEMPLATE,
        view="FULL",
        source_run_ids=sorted(source_run_ids) if source_run_ids is not None else [],
        records_requested=(
            records_requested
            if records_requested is not None
            else len(entries) + len(resolved_unavailable)
        ),
        records_fetched=len(entries),
        unavailable=resolved_unavailable,
        payload_files=[payload_file],
        payload_sha256=payload_sha256,
        client_version=client_version,
        criteria_version=criteria_version,
    )
    (run_dir / "manifest.json").write_text(
        manifest.model_dump_json(indent=2), encoding="utf-8", newline="\n"
    )
    return run_dir


def make_openalex_work(
    *,
    openalex_id: str,
    doi: str | None,
    title: str,
    year: int,
    topics: list[str] | None = None,
    abstract_words: list[str] | None = None,
    authors: list[str] | None = None,
    institutions: list[tuple[str, str | None]] | None = None,
) -> dict[str, Any]:
    """Build one synthetic OpenAlex work payload (no licensed data; ADR 0031 ``select`` fields).

    Args:
        openalex_id: The work's ``id``.
        doi: Bare DOI; written as the ``https://doi.org/`` URL OpenAlex returns.
        title: ``title``.
        year: ``publication_year``.
        topics: Topic ``display_name``s, in the order given (score is fixed).
        abstract_words: Words placed in ``abstract_inverted_index`` by position.
        authors: Author ``display_name``s, one authorship each, in the order given.
        institutions: ``(display_name, country_code)`` pairs, all on the first authorship.
    """
    authorships: list[dict[str, Any]] = [
        {"author": {"display_name": name}, "institutions": []} for name in authors or []
    ]
    if institutions:
        if not authorships:
            authorships.append({"author": {}, "institutions": []})
        authorships[0]["institutions"] = [
            {"display_name": name, "country_code": code} for name, code in institutions
        ]
    return {
        "id": openalex_id,
        "doi": f"https://doi.org/{doi}" if doi else None,
        "title": title,
        "publication_year": year,
        "abstract_inverted_index": (
            {word: [i] for i, word in enumerate(abstract_words)} if abstract_words else None
        ),
        "authorships": authorships,
        "topics": [{"display_name": name, "score": 0.9} for name in topics or []],
    }


def scopus_affiliation(
    name: str, city: str, country: str, *, afid: str | None = None
) -> dict[str, str]:
    """One Scopus ``affiliation`` object as a STANDARD or META view reports it (synthetic)."""
    item = {"affilname": name, "affiliation-city": city, "affiliation-country": country}
    if afid is not None:
        item["afid"] = afid
    return item


def write_sealed_cascade_run(
    raw_dir: Path,
    run_id: str,
    requests: list[dict[str, Any]],
    *,
    fallback_opt_in: bool = True,
    bad_outcomes: bool = False,
) -> Path:
    """Write one sealed ``raw/scopus-cascade/<run_id>/`` run by hand (ADR 0041 Decision 6).

    Outcomes come from PR 2's own ``_outcomes`` so a test only describes the responses. Bodies
    are synthetic; no licensed Scopus payload is used.

    Args:
        raw_dir: The project's ``raw/`` directory.
        run_id: Directory name; must sort after any earlier cascade run.
        requests: One dict per HTTP response: ``view`` (``STANDARD`` or ``META``),
            ``identifiers`` (normalised DOIs, or bare Scopus ids), ``http_status`` (default 200),
            and ``body`` (written as the JSON value) or ``raw_bytes`` (written as is).
        fallback_opt_in: The manifest's ``fallback_opt_in``.
        bad_outcomes: Flip every outcome so the manifest disagrees with the bytes.
    """
    from prismabib.capture.cascade import _outcomes
    from prismabib.capture.manifest import CascadeRunManifest

    run_dir = raw_dir / "scopus-cascade" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    moment = "2026-11-02T00:00:00Z"
    manifest_requests: list[dict[str, Any]] = []
    files: list[str] = []
    for index, spec in enumerate(requests):
        name = f"response-{index:04d}.jsonl"
        status = spec.get("http_status", 200)
        data = spec["raw_bytes"] if "raw_bytes" in spec else json.dumps(spec["body"]).encode()
        (run_dir / name).write_bytes(data + b"\n")
        outcomes = [
            o.model_dump() for o in _outcomes(spec["view"], spec["identifiers"], status, data, name)
        ]
        if bad_outcomes:
            for o in outcomes:
                o["outcome"] = "absent" if o["outcome"] == "value" else "value"
        files.append(name)
        manifest_requests.append(
            {
                "index": index,
                "file": name,
                "sha256": hashlib.sha256((run_dir / name).read_bytes()).hexdigest(),
                "encoding": "verbatim",
                "view": spec["view"],
                "identifiers": spec["identifiers"],
                "http_status": status,
                "retrieved_at": moment,
                "outcomes": outcomes,
            }
        )
    manifest = CascadeRunManifest.model_validate(
        {
            "run_id": run_id,
            "started_at": moment,
            "finished_at": moment,
            "endpoint": "https://api.elsevier.com/content",
            "client_version": "0.1.0",
            "criteria_version": "1.0.0",
            "fallback_opt_in": fallback_opt_in,
            "api_key_used": False,
            "budget_requests": 10,
            "requests_made": len(requests),
            "stop_reason": "complete",
            "requests": manifest_requests,
            "payload_files": files,
            "payload_sha256": hashlib.sha256(
                b"".join((run_dir / name).read_bytes() for name in files)
            ).hexdigest(),
        }
    )
    (run_dir / "manifest.json").write_text(
        manifest.model_dump_json(indent=2), encoding="utf-8", newline="\n"
    )
    return run_dir


def write_sealed_rdf_run(
    raw_dir: Path,
    run_id: str,
    answers: list[tuple[str, int, bytes]],
    *,
    fallback_opt_in: bool = False,
    trigger: str = "search_view",
) -> Path:
    """Write one sealed RDF cascade run by hand (#490 Decision 20).

    Args:
        raw_dir: The project's ``raw/`` directory.
        run_id: Directory name.
        answers: ``(bare Scopus id, HTTP status, body)`` per response. A 200 body is stored as
            ``response-NNNN.rdf`` byte for byte; any other is stored as a JSONL line.
        fallback_opt_in: The manifest's flag (false for a run the Search view triggered).
        trigger: The manifest's trigger.
    """
    from prismabib.capture.cascade import _stored_form, rdf_outcomes
    from prismabib.capture.manifest import CascadeRunManifest

    run_dir = raw_dir / "scopus-cascade" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    moment = "2026-11-02T00:00:00Z"
    requests: list[dict[str, Any]] = []
    for index, (ident, status, body) in enumerate(answers):
        suffix, stored, encoding, raw_sha = _stored_form("application/rdf+xml", status, body)
        name = f"response-{index:04d}{suffix}"
        (run_dir / name).write_bytes(stored)
        requests.append(
            {
                "index": index,
                "file": name,
                "sha256": hashlib.sha256(stored).hexdigest(),
                "encoding": encoding,
                "raw_sha256": raw_sha,
                "view": "META",
                "identifiers": [ident],
                "http_status": status,
                "retrieved_at": moment,
                "outcomes": [o.model_dump() for o in rdf_outcomes(ident, status, body)],
            }
        )
    files = [r["file"] for r in requests]
    manifest = CascadeRunManifest.model_validate(
        {
            "run_id": run_id,
            "started_at": moment,
            "finished_at": moment,
            "endpoint": "https://api.elsevier.com/content",
            "client_version": "0.1.0",
            "criteria_version": "1.0.0",
            "fallback_opt_in": fallback_opt_in,
            "trigger": trigger,
            "response_media_type": "application/rdf+xml",
            "api_key_used": False,
            "requests_made": len(answers),
            "stop_reason": "complete",
            "requests": requests,
            "payload_files": files,
            "payload_sha256": hashlib.sha256(
                b"".join((run_dir / name).read_bytes() for name in files)
            ).hexdigest(),
        }
    )
    (run_dir / "manifest.json").write_text(
        manifest.model_dump_json(indent=2), encoding="utf-8", newline="\n"
    )
    return run_dir


def write_sealed_openalex_run(
    raw_dir: Path,
    run_id: str,
    requests: list[dict[str, Any]],
    *,
    bad_outcomes: bool = False,
    api_view: str = "id,doi,title",
) -> Path:
    """Write one sealed ``raw/openalex/<run_id>/`` run by hand (ADR 0031 Decisions 1-4).

    Outcomes are computed from the given works with the capture's own
    ``openalex.lookup_outcome``, so a test only describes the responses. The
    manifest is validated through ``OpenAlexRunManifest`` before it is written.

    Args:
        raw_dir: The project's ``raw/`` directory.
        run_id: Directory name; must sort after any earlier run.
        requests: One dict per HTTP response: ``lookup`` (``doi_batch`` etc.),
            ``identifiers`` (DOIs, or ``{"title", "year"}`` dicts),
            ``http_status`` (default 200), and either ``works`` (the
            ``results`` list), ``body`` (written as the JSON value) or
            ``raw_bytes`` (written as is; its outcomes are ``not_found``).
        bad_outcomes: Flip every ``value`` outcome's ``absent_fields`` so the
            manifest disagrees with the bytes.
        api_view: The ``select`` string recorded for every request.
    """
    from prismabib.capture.manifest import OpenAlexRunManifest
    from prismabib.sources import openalex

    run_dir = raw_dir / "openalex" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    moment = "2025-01-02T00:00:00Z"
    manifest_requests: list[dict[str, Any]] = []
    files: list[str] = []
    for index, spec in enumerate(requests):
        name = f"response-{index:04d}.jsonl"
        works: list[dict[str, Any]] = spec.get("works", [])
        status = spec.get("http_status", 200)
        if "raw_bytes" in spec:
            (run_dir / name).write_bytes(spec["raw_bytes"])
        else:
            body = spec.get("body", {"results": works})
            (run_dir / name).write_text(json.dumps(body) + "\n", encoding="utf-8", newline="\n")
        parsed = [openalex.parse_work(w) for w in works]
        outcomes: list[dict[str, Any]] = []
        for identifier in spec["identifiers"]:
            if status == 200 and "raw_bytes" not in spec:
                if isinstance(identifier, dict):
                    found, absent = openalex.lookup_outcome(
                        parsed, title=identifier["title"], year=identifier["year"]
                    )
                else:
                    found, absent = openalex.lookup_outcome(parsed, doi=identifier)
            else:
                found, absent = None, []
            if bad_outcomes and found is not None:
                absent = [] if absent else ["abstract"]
            outcomes.append(
                {
                    "identifier": identifier,
                    "outcome": "value" if found else "not_found",
                    "http_status": status,
                    "openalex_id": found.openalex_id if found else None,
                    "absent_fields": absent,
                }
            )
        files.append(name)
        manifest_requests.append(
            {
                "index": index,
                "file": name,
                "sha256": hashlib.sha256((run_dir / name).read_bytes()).hexdigest(),
                "encoding": "verbatim",
                "lookup": spec["lookup"],
                "identifiers": spec["identifiers"],
                "params": {},
                "api_view": api_view,
                "entitlement_context": {"api_key_used": False, "fallback_opt_in": False},
                "http_status": status,
                "retrieved_at": moment,
                "result_count": len(works),
                "outcomes": outcomes,
            }
        )
    manifest = OpenAlexRunManifest.model_validate(
        {
            "run_id": run_id,
            "started_at": moment,
            "finished_at": moment,
            "endpoint": "https://api.openalex.org/works",
            "fallback_opt_in": False,
            "api_key_used": False,
            "requests": manifest_requests,
            "payload_files": files,
            "payload_sha256": hashlib.sha256(
                b"".join((run_dir / name).read_bytes() for name in files)
            ).hexdigest(),
            "client_version": "0.1.0",
            "criteria_version": "1.0.0",
        }
    )
    (run_dir / "manifest.json").write_text(
        manifest.model_dump_json(indent=2), encoding="utf-8", newline="\n"
    )
    return run_dir


__all__ = [
    "REFERENCE_PROJECT_DIR",
    "SCHEMA_SQL_PATH",
    "copy_reference_project",
    "create_schema",
    "make_abstract_entry",
    "make_entry",
    "make_openalex_work",
    "read_reference_entry",
    "reference_run_dir",
    "scopus_affiliation",
    "write_sealed_abstract_run",
    "write_sealed_cascade_run",
    "write_sealed_openalex_run",
    "write_sealed_run",
]
