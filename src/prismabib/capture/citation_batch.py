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
from prismabib.sources.openalex import normalise_title, parse_work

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


def _openalex_responses(raw_dir: Path) -> list[tuple[str, list[dict[str, Any]]]]:
    """Every readable sealed OpenAlex response, newest run first."""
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
    capture_openalex(
        project,
        caller="cascade",
        dois=[v.doi for v in map(view, pending) if v.doi is not None],
        titles=[(v.event.title, v.event.year) for v in map(view, pending) if v.doi is None],
        settings=resolved,
        transport=openalex_transport,
    )
    openalex = _openalex_responses(project.raw_dir)
    found: dict[int, str] = {}
    for row in pending:
        file = _find(view(row), openalex, matching_works)
        if file is not None:
            found[row.line] = file

    fallback = [row for row in pending if row.line not in found]
    if fallback:
        s2_kwargs: dict[str, Any] = {"settings": resolved, "transport": s2_transport}
        if sleep is not None:
            s2_kwargs["sleep"] = sleep
        try:
            manifest = capture_semantic_scholar(
                project,
                dois=[v.doi for v in map(view, fallback) if v.doi is not None],
                titles=[
                    (v.event.title, v.event.year) for v in map(view, fallback) if v.doi is None
                ],
                **s2_kwargs,
            )
        except (UpstreamError, AuthError, EntitlementError) as exc:
            # The OpenAlex-resolved rows still register; these go to the refused file.
            failed = f"Semantic Scholar lookup failed: {exc}"
            result.refused += [(row, failed) for row in fallback]
            pending = [row for row in pending if row.line in found]
        else:
            result.semantic_scholar_requests = len(manifest.requests) if manifest else 0
            s2 = _s2_responses(project.raw_dir)
            for row in fallback:
                file = _find(view(row), s2, matching_s2_papers)
                if file is not None:
                    found[row.line] = file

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
