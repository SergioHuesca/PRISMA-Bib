"""``prismabib register-batch``: register a deduplicated citation-search candidate file (ADR 0050).

One command takes the candidate file that citation searching produced (already deduplicated in
the review's run folder) and, row by row, pastes the candidate, looks it up in OpenAlex (sealed
under ``raw/openalex/``), falls back to Semantic Scholar for a paper OpenAlex did not resolve
(sealed under ``raw/semanticscholar/``), and registers it on the ``citation_search`` route through
:func:`~prismabib.capture.registrations.register_candidate`. Each registration is one event,
appended through ``append_if`` exactly as a single registration is, so every rule of the writer
applies to every row.

Rows the batch cannot register are never retried silently: they go to ``<file>.refused.csv``
with the reason. That includes a row whose year is outside the criteria's temporal window or
whose language is not listed (refused before any lookup), a row neither source resolves, a
duplicate, a refusal of the writer, a DOI that conflicts with an earlier paste, a failed Semantic
Scholar lookup, and a near match, which the reviewer corrects in the file before running it again.

ADR 0051: a row OpenAlex resolves to a work whose ``type`` is missing or unmapped goes through
the type fallback. Its work is asked again with the current select when its body predates
``locations`` and ``type_crossref``; Semantic Scholar is asked for its DOI and arXiv id in the
same lookup as the fallback rows, and the response holding its paper is passed to the writer as
the type payload. A row whose type no step can give is refused with every attempt named.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import httpx

from prismabib.capture.candidates import (
    CandidateEvent,
    CandidateLog,
    CandidateRow,
    CandidateView,
    candidate_id,
    near_matches,
    normalise_doi,
)
from prismabib.capture.layout import (
    OPENALEX_DIRNAME,
    RUN_MANIFEST_FILENAME,
    SEMANTIC_SCHOLAR_DIRNAME,
    is_sealed,
)
from prismabib.capture.manifest import OpenAlexRunManifest
from prismabib.capture.openalex import capture_openalex
from prismabib.capture.openalex import held as openalex_held
from prismabib.capture.registrations import (
    DIRECTIONS,
    MAX_ROUND,
    CitationContext,
    RegisterEvent,
    matching_s2_papers,
    matching_works,
    read_response,
    register_candidate,
    s2_paper_for_work,
    type_fallback_needed,
    work_arxiv_id,
)
from prismabib.capture.semantic_scholar import (
    capture_semantic_scholar,
    read_s2_response,
    sealed_manifests,
)
from prismabib.config import Settings
from prismabib.errors import (
    AuthError,
    EntitlementError,
    PrismabibError,
    UpstreamError,
    ValidationError,
)
from prismabib.project import Project
from prismabib.sources.openalex import FALLBACK_SELECT_FIELDS, normalise_title, parse_work

#: The columns a candidate file must have; ``doi`` and ``language`` are optional.
REQUIRED_COLUMNS: Final[tuple[str, ...]] = ("title", "year", "seed_record_id", "direction", "round")
OPTIONAL_COLUMNS: Final[tuple[str, ...]] = ("doi", "language")
REFUSED_SUFFIX: Final = ".refused.csv"
REASON_COLUMN: Final = "reason"


@dataclass(frozen=True)
class BatchRow:
    """One parsed row of the candidate file (``line`` counts the header as line 1)."""

    line: int
    raw: dict[str, str]
    title: str
    year: int | None
    doi: str | None
    seed_record_id: str
    direction: str
    round: int | None
    language: str | None


@dataclass
class BatchResult:
    """What a batch did: the events written and the rows refused, with their reasons."""

    registered: list[RegisterEvent] = field(default_factory=list)
    refused: list[tuple[BatchRow, str]] = field(default_factory=list)
    openalex_dois: int = 0
    openalex_titles: int = 0
    semantic_scholar_requests: int = 0
    refused_path: Path | None = None


def read_candidate_file(path: Path) -> tuple[list[str], list[BatchRow]]:
    """Parse the candidate CSV; a missing required column refuses the whole file.

    Raises:
        ValidationError: If the file cannot be read or lacks a required column.
    """
    try:
        text = path.read_bytes().decode("utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValidationError(f"cannot read the candidate file {path}: {exc}") from exc
    reader = csv.DictReader(io.StringIO(text))
    header = [h.strip() for h in (reader.fieldnames or [])]
    missing = [c for c in REQUIRED_COLUMNS if c not in header]
    if missing:
        raise ValidationError(
            f"{path} lacks the column(s) {', '.join(missing)}; a candidate file needs "
            f"{', '.join(REQUIRED_COLUMNS)} (and optionally {', '.join(OPTIONAL_COLUMNS)})"
        )
    rows: list[BatchRow] = []
    for number, record in enumerate(reader, start=2):
        raw = {k.strip(): (v or "").strip() for k, v in record.items() if k is not None}
        year = raw.get("year", "")
        rnd = raw.get("round", "")
        rows.append(
            BatchRow(
                line=number,
                raw=raw,
                title=raw.get("title", ""),
                year=int(year) if year.isdigit() else None,
                doi=normalise_doi(raw.get("doi") or None),
                seed_record_id=raw.get("seed_record_id", ""),
                direction=raw.get("direction", "").lower(),
                round=int(rnd) if rnd.isdigit() else None,
                language=raw.get("language") or None,
            )
        )
    return header, rows


def _row_problem(row: BatchRow, project: Project) -> str | None:
    """Why a row is refused before any lookup, or ``None``."""
    if not row.title:
        return "no title (a candidate is keyed by title and year)"
    if row.year is None:
        return f"year {row.raw.get('year', '')!r} is not a year"
    if row.direction not in DIRECTIONS:
        return f"direction {row.raw.get('direction', '')!r} is not backward or forward"
    if row.round is None or not 1 <= row.round <= MAX_ROUND:
        return f"round {row.raw.get('round', '')!r} is not 1 to {MAX_ROUND}"
    if not row.seed_record_id:
        return "no seed_record_id"
    criteria = project.criteria
    window = criteria.temporal
    if not window.year_start <= row.year <= window.year_end:
        return (
            f"year {row.year} is outside the temporal window "
            f"{window.year_start}-{window.year_end} of criteria.yaml"
        )
    languages = [language.strip().casefold() for language in criteria.languages]
    if languages and row.language and row.language.strip().casefold() not in languages:
        return f"language {row.language!r} is not listed in criteria.yaml"
    return None


def _openalex_responses(
    raw_dir: Path, selects: dict[str, set[str]] | None = None
) -> list[tuple[str, list[dict[str, Any]]]]:
    """Every readable sealed OpenAlex response, newest run first.

    ``selects``, when given, receives each response's select fields by file.
    """
    root = raw_dir / OPENALEX_DIRNAME
    found: list[tuple[str, list[dict[str, Any]]]] = []
    if not root.is_dir():
        return found
    for run_dir in sorted((p for p in root.iterdir() if p.is_dir()), reverse=True):
        if not is_sealed(run_dir):
            continue
        try:
            manifest = OpenAlexRunManifest.model_validate_json(
                (run_dir / RUN_MANIFEST_FILENAME).read_text(encoding="utf-8")
            )
        except ValueError:
            continue
        for request in sorted(manifest.requests, key=lambda r: r.file):
            file = f"{OPENALEX_DIRNAME}/{run_dir.name}/{request.file}"
            try:
                found.append((file, read_response(raw_dir, file).works))
            except PrismabibError:
                continue
            if selects is not None:
                selects[file] = set(request.api_view.split(","))
    return found


def _s2_responses(raw_dir: Path) -> list[tuple[str, list[dict[str, Any]]]]:
    """Every readable sealed Semantic Scholar response, newest run first."""
    found: list[tuple[str, list[dict[str, Any]]]] = []
    for manifest in reversed(sealed_manifests(raw_dir / SEMANTIC_SCHOLAR_DIRNAME)):
        for request in manifest.requests:
            file = f"{SEMANTIC_SCHOLAR_DIRNAME}/{manifest.run_id}/{request.file}"
            try:
                found.append((file, read_s2_response(raw_dir, file).papers))
            except PrismabibError:
                continue
    return found


def _rule(candidate: CandidateView) -> str:
    return "doi" if candidate.doi is not None else "title_year"


def _find(
    candidate: CandidateView,
    responses: Sequence[tuple[str, list[dict[str, Any]]]],
    match: Callable[[CandidateView, str, Sequence[dict[str, Any]]], list[dict[str, Any]]],
) -> str | None:
    """The newest response in which exactly one work satisfies the candidate's rule."""
    rule = _rule(candidate)
    return next(
        (file for file, works in responses if len(match(candidate, rule, works)) == 1), None
    )


def _near(candidate: CandidateView, responses: Sequence[tuple[str, list[dict[str, Any]]]]) -> bool:
    """Whether some OpenAlex work is only a near match (the row is refused for correction)."""
    for _file, works in responses:
        for work in works:
            parsed = parse_work(work)
            if near_matches(candidate.event, [(parsed.title or "", parsed.publication_year)]):
                return True
    return False


def plan_batch(
    project: Project, rows: Sequence[BatchRow]
) -> tuple[int, int, list[tuple[BatchRow, str]]]:
    """The OpenAlex DOIs and titles a batch would ask for, and the rows it would refuse first."""
    already = openalex_held(project.raw_dir / OPENALEX_DIRNAME)
    refused: list[tuple[BatchRow, str]] = []
    dois: set[str] = set()
    titles: set[tuple[str, int]] = set()
    for row in rows:
        problem = _row_problem(row, project)
        if problem is not None:
            refused.append((row, problem))
            continue
        assert row.year is not None  # checked by _row_problem
        if row.doi is not None:
            if row.doi not in already:
                dois.add(row.doi)
        elif (normalise_title(row.title), row.year) not in already:
            titles.add((normalise_title(row.title), row.year))
    return len(dois), len(titles), refused


def _paste(
    log: CandidateLog,
    rows: Sequence[BatchRow],
    reviewer: str,
    pasted_at: datetime,
    refused: list[tuple[BatchRow, str]],
) -> list[BatchRow]:
    """Paste every row; a row whose DOI conflicts with the stored one is refused, not looked up."""
    kept: list[BatchRow] = []
    for row in rows:
        assert row.year is not None  # checked by _row_problem
        outcome = log.add(
            CandidateEvent.from_row(
                CandidateRow(title=row.title, year=row.year, doi=row.doi),
                reviewer=reviewer,
                pasted_at=pasted_at,
            )
        )
        if outcome == "conflict":
            refused.append(
                (row, "DOI conflict: the candidate was pasted before with a different DOI")
            )
        else:
            kept.append(row)
    return kept


def register_batch(
    project: Project,
    path: Path,
    *,
    reviewer: str,
    dry_run: bool = False,
    settings: Settings | None = None,
    openalex_transport: httpx.BaseTransport | None = None,
    s2_transport: httpx.BaseTransport | None = None,
    sleep: Callable[[float], None] | None = None,
    now: Callable[[], datetime] | None = None,
    new_id: Callable[[], str] | None = None,
) -> BatchResult:
    """Register every row of a citation-search candidate file (ADR 0050 Decision 7).

    Args:
        project: The project.
        path: The candidate CSV (columns ``title``, ``year``, ``seed_record_id``, ``direction``,
            ``round``; optionally ``doi`` and ``language``).
        reviewer: The named reviewer every candidate and registration is written under.
        dry_run: Count what would be sent to OpenAlex and refuse nothing on disk; no request is
            made and nothing is written.
        settings: Environment settings (the keys); defaults to ``Settings()``.
        openalex_transport: An ``httpx`` transport for the OpenAlex lookup, for tests.
        s2_transport: An ``httpx`` transport for the Semantic Scholar lookup, for tests.
        sleep: The pause between Semantic Scholar requests; injected in tests.
        now: Clock for the candidate and register events, injected in tests.
        new_id: Event id source, injected in tests.

    Returns:
        The events written, the rows refused with their reasons, and the request counts. Unless
        ``dry_run``, the refused rows are written to ``<path>.refused.csv``.

    Raises:
        ValidationError: For a blank reviewer or an unreadable file.
    """
    if not reviewer.strip():
        raise ValidationError("--reviewer must not be blank")
    header, rows = read_candidate_file(path)
    n_dois, n_titles, refused = plan_batch(project, rows)
    result = BatchResult(openalex_dois=n_dois, openalex_titles=n_titles, refused=list(refused))
    if dry_run:
        return result
    clock = now or (lambda: datetime.now(UTC))
    refused_lines = {row.line for row, _ in refused}
    pending = [row for row in rows if row.line not in refused_lines]

    log = CandidateLog(project.root / "decisions" / "candidates.jsonl")
    pending = _paste(log, pending, reviewer, clock(), result.refused)
    views = {v.event.candidate_id: v for v in log.view()}

    def view(row: BatchRow) -> CandidateView:
        assert row.year is not None
        return views[candidate_id(row.title, row.year)]

    resolved = settings if settings is not None else Settings()
    openalex, found, still_stale = _resolve_openalex(
        project, pending, view, resolved, openalex_transport
    )
    if still_stale:
        stale_reason = (
            "the stored OpenAlex response predates the locations and type_crossref fields, and "
            "asking OpenAlex again did not return exactly one matching work"
        )
        result.refused += [(row, stale_reason) for row in pending if row.line in still_stale]
        pending = [row for row in pending if row.line not in still_stale]
    typed = _type_fallback_works(openalex, found, pending, view)

    fallback = [row for row in pending if row.line not in found]
    type_payloads: dict[int, str] = {}
    if fallback or typed:
        s2_kwargs: dict[str, Any] = {"settings": resolved, "transport": s2_transport}
        if sleep is not None:
            s2_kwargs["sleep"] = sleep
        type_dois = [d for d in (parse_work(w).doi for w in typed.values()) if d]
        try:
            manifest = capture_semantic_scholar(
                project,
                dois=[*(v.doi for v in map(view, fallback) if v.doi is not None), *type_dois],
                titles=[
                    (v.event.title, v.event.year) for v in map(view, fallback) if v.doi is None
                ],
                arxiv_ids=[a for a in map(work_arxiv_id, typed.values()) if a],
                **s2_kwargs,
            )
        except (UpstreamError, AuthError, EntitlementError) as exc:
            # The rows that need nothing from Semantic Scholar still register; these go to the
            # refused file.
            failed = f"Semantic Scholar lookup failed: {exc}"
            # A typed row with no DOI and no arXiv id asked nothing: steps (b) and (c) still apply.
            asked = {
                line
                for line, work in typed.items()
                if parse_work(work).doi or work_arxiv_id(work) is not None
            }
            waiting = {row.line for row in fallback} | asked
            result.refused += [(row, failed) for row in pending if row.line in waiting]
            pending = [row for row in pending if row.line not in waiting]
        else:
            result.semantic_scholar_requests = len(manifest.requests) if manifest else 0
            s2 = _s2_responses(project.raw_dir)
            for row in fallback:
                file = _find(view(row), s2, matching_s2_papers)
                if file is not None:
                    found[row.line] = file
            for line, work in typed.items():
                payload = _type_payload(work, s2)
                if payload is not None:
                    type_payloads[line] = payload

    extra: dict[str, Any] = {}
    if now is not None:
        extra["now"] = now
    if new_id is not None:
        extra["new_id"] = new_id
    for row in pending:
        candidate = view(row)
        file = found.get(row.line)
        if file is None:
            reason = (
                "near match only: check the title, year and DOI of this row against the "
                "source, correct them and run the batch again with the corrected row"
                if _near(candidate, openalex)
                else "unresolved: neither OpenAlex nor Semantic Scholar holds exactly one match"
            )
            result.refused.append((row, reason))
            continue
        try:
            event = register_candidate(
                project,
                log,
                candidate_id=candidate.event.candidate_id,
                reviewer=reviewer,
                payload_file=file,
                match_rule="doi" if candidate.doi is not None else "title_year",
                citation=CitationContext(
                    direction=row.direction,
                    seed_record_id=row.seed_record_id,
                    round=row.round or 0,
                ),
                type_payload_file=type_payloads.get(row.line),
                **extra,
            )
        except PrismabibError as exc:
            result.refused.append((row, str(exc)))
            continue
        result.registered.append(event)

    result.refused.sort(key=lambda item: item[0].line)
    result.refused_path = path.with_name(path.name + REFUSED_SUFFIX)
    _write_refused(result.refused_path, header, result.refused)
    return result


def _resolve_openalex(
    project: Project,
    pending: Sequence[BatchRow],
    view: Callable[[BatchRow], CandidateView],
    settings: Settings,
    transport: httpx.BaseTransport | None,
) -> tuple[list[tuple[str, list[dict[str, Any]]]], dict[int, str], set[int]]:
    """Look the rows up in OpenAlex: the responses (newest first), each resolved row's file, and
    the rows that are still stale.

    A row resolved to a work whose classification reads ``locations`` or ``type_crossref``
    (ADR 0051) from a body captured without them is asked again with the current select. A row
    the new answer does not resolve to exactly one work is still stale, and is refused rather
    than registered from the old body.
    """

    def capture(rows: Sequence[BatchRow], *, refresh: bool) -> None:
        views = [view(row) for row in rows]
        capture_openalex(
            project,
            caller="cascade",
            dois=[v.doi for v in views if v.doi is not None],
            titles=[(v.event.title, v.event.year) for v in views if v.doi is None],
            refresh=refresh,
            settings=settings,
            transport=transport,
        )

    def resolve() -> tuple[list[tuple[str, list[dict[str, Any]]]], dict[int, str], set[int]]:
        selects: dict[str, set[str]] = {}
        responses = _openalex_responses(project.raw_dir, selects)
        files: dict[int, str] = {}
        stale: set[int] = set()
        for row in pending:
            file = _find(view(row), responses, matching_works)
            if file is None:
                continue
            files[row.line] = file
            work = _work_in(view(row), responses, file)
            if _reads_locations(work) and not selects[file] >= FALLBACK_SELECT_FIELDS:
                stale.add(row.line)
        return responses, files, stale

    capture(pending, refresh=False)
    responses, files, stale = resolve()
    still_stale: set[int] = set()
    if stale:
        capture([row for row in pending if row.line in stale], refresh=True)
        responses, files, still_stale = resolve()
    return responses, files, still_stale


def _reads_locations(work: dict[str, Any]) -> bool:
    """Whether classifying the work under map version 3 reads ``locations`` or
    ``type_crossref``: its type needs the fallback, or its primary location has no source."""
    location = work.get("primary_location")
    source = location.get("source") if isinstance(location, dict) else None
    return type_fallback_needed(work) or not (isinstance(source, dict) and source)


def _work_in(
    candidate: CandidateView, responses: Sequence[tuple[str, list[dict[str, Any]]]], file: str
) -> dict[str, Any]:
    """The one work in ``file`` that satisfies the candidate's rule."""
    works = next(works for name, works in responses if name == file)
    return matching_works(candidate, _rule(candidate), works)[0]


def _type_fallback_works(
    responses: Sequence[tuple[str, list[dict[str, Any]]]],
    found: dict[int, str],
    pending: Sequence[BatchRow],
    view: Callable[[BatchRow], CandidateView],
) -> dict[int, dict[str, Any]]:
    """The OpenAlex-resolved rows whose work needs the type fallback, by line (ADR 0051)."""
    typed: dict[int, dict[str, Any]] = {}
    for row in pending:
        file = found.get(row.line)
        if file is None:
            continue
        work = _work_in(view(row), responses, file)
        if type_fallback_needed(work):
            typed[row.line] = work
    return typed


def _type_payload(
    work: dict[str, Any], responses: Sequence[tuple[str, list[dict[str, Any]]]]
) -> str | None:
    """The newest Semantic Scholar response holding the paper with the work's DOI or arXiv id."""
    doi = parse_work(work).doi or None
    arxiv = work_arxiv_id(work)
    return next(
        (file for file, papers in responses if s2_paper_for_work(doi, arxiv, papers) is not None),
        None,
    )


def s2_targets(project: Project) -> tuple[list[str], list[tuple[str, int]]]:
    """The candidates ``prismabib s2capture`` asks Semantic Scholar for (ADR 0050 Implementation 12).

    Every pasted candidate that no sealed OpenAlex response resolves (no response holds exactly
    one work under its rule) and that has no active registration: DOIs, then titles and years.
    """
    from prismabib.capture.registrations import active_registrations, load_registration_events

    log = CandidateLog(project.root / "decisions" / "candidates.jsonl")
    if not log.path.is_file():
        return [], []
    registered = {
        e.candidate_id
        for e in active_registrations(load_registration_events(project.registrations_path))
    }
    openalex = _openalex_responses(project.raw_dir)
    dois: list[str] = []
    titles: list[tuple[str, int]] = []
    for candidate in log.view():
        if candidate.event.candidate_id in registered:
            continue
        if _find(candidate, openalex, matching_works) is not None:
            continue
        if candidate.doi is not None:
            dois.append(candidate.doi)
        else:
            titles.append((candidate.event.title, candidate.event.year))
    return dois, titles


def _write_refused(
    path: Path, header: Sequence[str], refused: Sequence[tuple[BatchRow, str]]
) -> None:
    """The refused rows, in file order, with the original columns and a ``reason`` column."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow([*header, REASON_COLUMN])
    for row, reason in refused:
        writer.writerow([*(row.raw.get(column, "") for column in header), reason])
    path.write_text(buffer.getvalue(), encoding="utf-8")


__all__ = [
    "OPTIONAL_COLUMNS",
    "REFUSED_SUFFIX",
    "REQUIRED_COLUMNS",
    "BatchResult",
    "BatchRow",
    "plan_batch",
    "read_candidate_file",
    "register_batch",
    "s2_targets",
]
