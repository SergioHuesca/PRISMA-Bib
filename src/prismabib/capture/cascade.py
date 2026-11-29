"""The Scopus level 2 and 3 cascade Layer 0 run (ADR 0041 Decision 6).

:func:`capture_scopus_cascade` asks :class:`~prismabib.sources.scopus.ScopusClient` for
``view=STANDARD`` Search by DOI (level 2, batched) and ``view=META`` Abstract Retrieval by
Scopus id (level 3, one per request) and writes
``raw/scopus-cascade/<run_id>/response-NNNN.jsonl``, one file per stored HTTP response,
plus ``progress.json`` while the run is open and ``manifest.json`` (the seal) at the end.

The bytes are caught as in :mod:`prismabib.capture.openalex`: an ``httpx`` response hook
persists each final response (200, 401, 403, and a META 404) before the client parses it.
A 429 or 5xx the client retries is not stored.

**Opt-in, budget, quota.** Every request in this run kind needs ``fallback_opt_in=True``;
without it the call raises before any request or directory, and :func:`_seal` refuses a
run that lacks it. ``budget_requests`` caps the HTTP responses received (checked before
each request, so a retry can overshoot by a few); a weekly-quota 429 stops the run. Both
seal with ``stop_reason`` ``budget`` or ``quota``; unattempted identifiers have no outcome.

**The RDF run** (:func:`capture_rdf_cascade`, a STANDARD project, #490). One Abstract
Retrieval ``META`` request per record, answered as RDF/XML, needs no opt-in (an optional cap); the
run's ``trigger`` is ``search_view``. Each 200 body is stored byte for byte as
``response-NNNN.rdf`` (``encoding`` ``raw``, ``sha256`` of the file); a 401, 403 or 404 body
is stored as in the other kind. A refused or malformed answer aborts the call and leaves the
run unsealed. The next call resumes the newest unsealed RDF run (``resumable_rdf_run``); a cap
(``request_cap``, this call's responses only) or weekly-quota stop seals it, and the manifest
holds the requests of every call that wrote to the run and the cap of the sealing call.

**The key.** A body containing the API key or institution token is never written
(:class:`~prismabib.capture.openalex.ApiKeyInBodyError`); the manifest holds a boolean.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any, Final, Literal
from urllib.parse import quote_plus

import httpx
import structlog
from pydantic import BaseModel

from prismabib import __version__ as _CLIENT_VERSION
from prismabib.capture.layout import (
    RUN_MANIFEST_FILENAME,
    SCOPUS_CASCADE_DIRNAME,
    atomic_write_bytes,
    guard_writable,
    is_sealed,
    new_run_id,
)
from prismabib.capture.manifest import (
    CascadeIdentifierOutcome,
    CascadeRequest,
    CascadeRunManifest,
    opt_in_accepted,
)
from prismabib.capture.openalex import ApiKeyInBodyError, _encode_line
from prismabib.capture.writer import payload_sha256
from prismabib.config import Settings, require_scopus_key
from prismabib.errors import QuotaExceededError, ValidationError
from prismabib.project import Project
from prismabib.source_mode import require_capability
from prismabib.sources.openalex import normalise_doi
from prismabib.sources.ratelimit import RateLimiter
from prismabib.sources.scopus import _EID_RE, RDF_MEDIA_TYPE, ScopusClient, _as_list
from prismabib.sources.scopus_rdf import FIELDS, RdfMalformedError, parse_rdf

logger = structlog.get_logger(__name__)

PROGRESS_FILENAME: Final = "progress.json"
ENDPOINT: Final = "https://api.elsevier.com/content"
_STORED_STATUSES: Final = frozenset({200, 401, 403, 404})
_JSON_MEDIA_TYPE: Final = "application/json"
_Outcome = Literal["value", "absent", "not_found", "refused", "malformed"]
_Trigger = Literal["opt_in", "search_view"]


class _Progress(BaseModel):
    """The ``progress.json`` sidecar; deleted on seal, never hashed."""

    fallback_opt_in: bool
    budget_requests: int = 0
    trigger: _Trigger = "opt_in"
    media_type: str = _JSON_MEDIA_TYPE
    cap: int | None = None
    started_at: datetime
    requests: list[CascadeRequest] = []
    #: Every HTTP response received, stored or not (the budget counts these).
    responses_seen: int = 0
    stop_reason: Literal["complete", "budget", "quota"] = "complete"


def _save(run_dir: Path, progress: _Progress) -> None:
    guard_writable(run_dir)
    atomic_write_bytes(
        run_dir / PROGRESS_FILENAME, progress.model_dump_json(indent=2).encode("utf-8") + b"\n"
    )


def _entry_ref(entry: Mapping[str, Any]) -> str | None:
    """The ``payload_ref`` id of a STANDARD entry: bare Scopus id, else ``doi:<doi>``."""
    ident = entry.get("dc:identifier")
    if isinstance(ident, str) and ident.startswith("SCOPUS_ID:"):
        return ident.removeprefix("SCOPUS_ID:")
    doi = entry.get("prism:doi")
    return f"doi:{normalise_doi(doi)}" if isinstance(doi, str) else None


def _count(affiliation: Any) -> int:
    return sum(isinstance(a, Mapping) for a in _as_list(affiliation))


def _outcome(
    identifier: str, status: int, outcome: _Outcome, n: int = 0, absent: list[str] | None = None
) -> CascadeIdentifierOutcome:
    return CascadeIdentifierOutcome(
        identifier=identifier,
        outcome=outcome,
        http_status=status,
        affiliations=n,
        absent_fields=absent or [],
    )


def rdf_outcomes(identifier: str, status: int, body: bytes) -> list[CascadeIdentifierOutcome]:
    """The outcome of one stored RDF response for the bare Scopus id ``identifier``.

    ``absent`` only when all four fields are empty, else ``value`` with the empty ones listed
    (#490 Decision 21); a body that cannot be read is ``malformed`` (Decision 25).
    """
    if status in (401, 403):
        return [_outcome(identifier, status, "refused")]
    if status == 404:
        return [_outcome(identifier, status, "not_found")]
    try:
        record = parse_rdf(body, f"2-s2.0-{identifier}")
    except RdfMalformedError:
        return [_outcome(identifier, status, "malformed")]
    absent = list(record.absent_fields)
    outcome: _Outcome = "absent" if len(absent) == len(FIELDS) else "value"
    return [_outcome(identifier, status, outcome, len(record.affiliations), absent)]


def _stored_form(
    media_type: str, status: int, body: bytes
) -> tuple[str, bytes, Literal["verbatim", "compact", "raw"], str | None]:
    """File suffix, stored bytes, encoding and raw digest of one response (#490 Decision 20)."""
    if media_type == RDF_MEDIA_TYPE and status == 200:
        return ".rdf", body, "raw", None
    line, encoding, raw_sha256 = _encode_line(body)
    return ".jsonl", line, encoding, raw_sha256


def _outcomes(
    view: str, identifiers: list[str], status: int, body: bytes, run_name: str
) -> list[CascadeIdentifierOutcome]:
    """Per-identifier outcomes of one stored response (ADR 0041 Decision 6).

    Raises:
        ValidationError: If two entries of one STANDARD response carry the same id.
    """
    if status in (401, 403):
        return [_outcome(i, status, "refused") for i in identifiers]
    if status == 404:
        return [_outcome(i, status, "not_found") for i in identifiers]
    try:
        parsed = json.loads(body)
    except ValueError:
        return []  # malformed: the client raises next; Layer 1 records it (ADR 0012)
    if not isinstance(parsed, dict):
        return []
    if view == "META":
        record = parsed.get("abstracts-retrieval-response")
        if not isinstance(record, Mapping):
            return []
        n = _count(record.get("affiliation"))
        return [_outcome(i, status, "value" if n else "absent", n) for i in identifiers]
    results = parsed.get("search-results")
    entries = (
        [e for e in _as_list(results.get("entry")) if isinstance(e, Mapping)]
        if isinstance(results, Mapping)
        else []
    )
    refs = [r for e in entries if (r := _entry_ref(e)) is not None]
    if len(refs) != len(set(refs)):
        dup = next(r for r in refs if refs.count(r) > 1)
        raise ValidationError(f"Two entries of {run_name} carry the same id {dup!r}; not written.")
    by_doi = {
        normalise_doi(e["prism:doi"]): e for e in entries if isinstance(e.get("prism:doi"), str)
    }
    out = []
    for i in identifiers:
        entry = by_doi.get(i)
        if entry is None:
            out.append(_outcome(i, status, "not_found"))
            continue
        n = _count(entry.get("affiliation"))
        out.append(_outcome(i, status, "value" if n else "absent", n))
    return out


class _Recorder:
    """The ``httpx`` response hook that persists each response before the client parses it."""

    def __init__(self, run_dir: Path, progress: _Progress, *, secrets: list[bytes]) -> None:
        self._run_dir = run_dir
        self.progress = progress
        self._secrets = secrets
        #: What the current client call asked for; set by the loop before each call.
        self.view: Literal["STANDARD", "META"] = "STANDARD"
        self.identifiers: list[str] = []

    def __call__(self, response: httpx.Response) -> None:
        progress = self.progress
        progress.responses_seen += 1
        status = response.status_code
        # A STANDARD 404 names no record (a proxy or gateway fault); the client retries it.
        if status not in _STORED_STATUSES or (status == 404 and self.view == "STANDARD"):
            return
        response.read()
        body = response.content
        index = len(progress.requests)
        suffix, stored, encoding, raw_sha256 = _stored_form(progress.media_type, status, body)
        name = f"response-{index:04d}{suffix}"
        if any(secret in body for secret in self._secrets):
            raise ApiKeyInBodyError(
                f"The response for {name} contains the Scopus key or token; it was not "
                "written and the run stays unsealed (ADR 0041 Decision 6)."
            )
        if progress.media_type == RDF_MEDIA_TYPE:
            outcomes = rdf_outcomes(self.identifiers[0], status, body)
        else:
            outcomes = _outcomes(self.view, self.identifiers, status, body, name)
        guard_writable(self._run_dir)
        atomic_write_bytes(self._run_dir / name, stored)
        remaining = response.headers.get("X-RateLimit-Remaining", "")
        progress.requests.append(
            CascadeRequest(
                index=index,
                file=name,
                sha256=sha256(stored).hexdigest(),
                encoding=encoding,
                raw_sha256=raw_sha256,
                view=self.view,
                identifiers=self.identifiers,
                http_status=status,
                retrieved_at=datetime.now(UTC),
                quota_remaining=int(remaining) if remaining.isdigit() else None,
                outcomes=outcomes,
            )
        )
        _save(self._run_dir, progress)


def _seal(
    run_dir: Path, progress: _Progress, *, api_key_used: bool, criteria_version: str
) -> CascadeRunManifest:
    """Write ``manifest.json`` and drop the sidecar; refuses a run without opt-in.

    Raises:
        ValidationError: If ``fallback_opt_in`` is false (ADR 0041 Decision 6).
    """
    if not opt_in_accepted(progress.fallback_opt_in, progress.trigger):
        raise ValidationError(
            f"Refusing to seal {run_dir.name}: a cascade run needs fallback_opt_in "
            "(ADR 0041 Decision 6)."
        )
    files = [r.file for r in progress.requests]
    manifest = CascadeRunManifest(
        run_id=run_dir.name,
        started_at=progress.started_at,
        finished_at=datetime.now(UTC),
        endpoint=ENDPOINT,
        client_version=_CLIENT_VERSION,
        criteria_version=criteria_version,
        fallback_opt_in=progress.fallback_opt_in,
        trigger=progress.trigger,
        response_media_type=progress.media_type,
        request_cap=progress.cap,
        api_key_used=api_key_used,
        budget_requests=progress.budget_requests,
        requests_made=progress.responses_seen,
        stop_reason=progress.stop_reason,
        requests=progress.requests,
        payload_files=files,
        payload_sha256=payload_sha256(run_dir, files),
    )
    guard_writable(run_dir)
    atomic_write_bytes(
        run_dir / RUN_MANIFEST_FILENAME, manifest.model_dump_json(indent=2).encode("utf-8") + b"\n"
    )
    (run_dir / PROGRESS_FILENAME).unlink(missing_ok=True)
    return manifest


def _key_forms(settings: Settings) -> tuple[list[str], list[bytes]]:
    """The key and token, and every form of them (raw, percent-encoded, JSON-escaped) as bytes."""
    tokens = [require_scopus_key(settings), settings.scopus_insttoken]
    values = [t.get_secret_value() for t in tokens if t is not None]
    forms = {f for v in values for f in (v, quote_plus(v, safe=""), json.dumps(v)[1:-1])}
    return values, [s.encode("utf-8") for s in forms if s]


def _open_run(project: Project, progress: _Progress) -> Path:
    """Create a new run directory under ``raw/scopus-cascade/`` with its sidecar."""
    run_dir = project.raw_dir / SCOPUS_CASCADE_DIRNAME / new_run_id()
    run_dir.mkdir(parents=True)
    _save(run_dir, progress)
    logger.info("scopus_cascade.capture.run_started", run_id=run_dir.name)
    return run_dir


def _seal_and_log(
    project: Project, run_dir: Path, progress: _Progress, *, api_key_used: bool
) -> CascadeRunManifest:
    manifest = _seal(
        run_dir, progress, api_key_used=api_key_used, criteria_version=project.criteria.version
    )
    logger.info(
        "scopus_cascade.capture.run_sealed",
        run_id=run_dir.name,
        responses=len(manifest.requests),
        stop_reason=manifest.stop_reason,
    )
    return manifest


def _abort_if_malformed(progress: _Progress, eid: str) -> None:
    """Stop the call when the answer just stored could not be read (refusals: a later ticket)."""
    if progress.requests[-1].outcomes[0].outcome == "malformed":
        raise ValidationError(
            f"Scopus answered {eid} with a response that is not a valid RDF record. It is kept "
            "in the run, which stays unsealed."
        )


def resumable_rdf_run(project: Project) -> tuple[Path, _Progress] | None:
    """The newest unsealed RDF run (interrupted, cancelled or aborted) and its sidecar, if any."""
    base = project.raw_dir / SCOPUS_CASCADE_DIRNAME
    for run_dir in sorted(base.iterdir(), reverse=True) if base.is_dir() else []:
        sidecar = run_dir / PROGRESS_FILENAME
        if run_dir.is_dir() and not is_sealed(run_dir) and sidecar.is_file():
            progress = _Progress.model_validate_json(sidecar.read_text(encoding="utf-8"))
            if progress.media_type == RDF_MEDIA_TYPE:
                return run_dir, progress
    return None


def _ask_rdf(client: ScopusClient, recorder: _Recorder, ids: list[str], cap: int | None) -> None:
    """One request per id until the call's own cap or the weekly quota stops it."""
    progress = recorder.progress
    start = progress.responses_seen  # a resumed run already holds earlier calls' responses
    for ident in ids:
        if cap is not None and progress.responses_seen - start >= cap:
            progress.stop_reason = "budget"
            return
        recorder.identifiers = [ident]
        try:
            client.abstract_meta_rdf(f"2-s2.0-{ident}")
        except QuotaExceededError:
            progress.stop_reason = "quota"
            return
        _abort_if_malformed(progress, f"2-s2.0-{ident}")


def _rdf_ids(scopus_ids: Iterable[str], request_cap: int | None) -> list[str]:
    """The distinct bare ids to ask for; refuses a non-numeric id or a cap below 1."""
    ids = list(dict.fromkeys(i.removeprefix("scopus:").removeprefix("2-s2.0-") for i in scopus_ids))
    if bad := next((i for i in ids if not _EID_RE.fullmatch(f"2-s2.0-{i}")), None):
        raise ValidationError(f"Scopus id {bad!r} is not numeric (expected digits).")
    if request_cap is not None and request_cap < 1:
        raise ValidationError("The request cap must be at least 1.")
    return ids


def _new_rdf_run(project: Project) -> tuple[Path, _Progress]:
    progress = _Progress(
        fallback_opt_in=False,
        trigger="search_view",
        media_type=RDF_MEDIA_TYPE,
        started_at=datetime.now(UTC),
    )
    return _open_run(project, progress), progress


def capture_rdf_cascade(
    project: Project,
    *,
    scopus_ids: Iterable[str],
    request_cap: int | None = None,
    settings: Settings | None = None,
    transport: httpx.BaseTransport | None = None,
    rate_limiter: RateLimiter | None = None,
) -> CascadeRunManifest | None:
    """Ask Abstract Retrieval for RDF, once per record, and seal the run (#490 Decisions 19, 22).

    No opt-in: the run's trigger is the project's Search view. An unsealed RDF run of the
    project (interrupted, cancelled or aborted) is resumed instead of starting a new one. The
    cap counts only the HTTP responses of this call, retries included, so a retried request can
    overshoot it. A cap or weekly-quota stop seals the run with the work done. A 401 or 403
    raises ``AuthError`` or ``EntitlementError`` and a malformed answer raises
    ``ValidationError``; both leave the run unsealed with the response stored.

    Args:
        project: A STANDARD project; everything is written under ``project.raw_dir``.
        scopus_ids: Bare Scopus ids (``scopus:`` and ``2-s2.0-`` prefixes are stripped).
        request_cap: Cap on this call's HTTP responses (at least 1); ``None`` for no cap.
        settings: Environment settings (the API key); defaults to ``Settings()``.
        transport: An ``httpx`` transport, for tests.
        rate_limiter: An injectable limiter, for tests.

    Returns:
        The sealed run's manifest, or ``None`` when there is nothing to ask for and no run to
        resume.

    Raises:
        ValidationError: On an id that is not digits or a cap below 1 (no request, no
            directory), or a malformed answer.
        ApiKeyInBodyError: If a response body contains the key or token.
    """
    require_capability(project, "scopus_cascade")
    ids = _rdf_ids(scopus_ids, request_cap)
    resumed = resumable_rdf_run(project)
    if not ids and resumed is None:
        logger.info("scopus_cascade.capture.nothing_to_request")
        return None
    resolved = settings if settings is not None else Settings()
    values, secrets = _key_forms(resolved)
    run_dir, progress = resumed if resumed is not None else _new_rdf_run(project)
    progress.cap = request_cap  # the cap of the call that seals
    recorder = _Recorder(run_dir, progress, secrets=secrets)
    recorder.view = "META"
    http = httpx.Client(transport=transport, timeout=30.0, event_hooks={"response": [recorder]})
    try:
        with ScopusClient(resolved, http_client=http, rate_limiter=rate_limiter) as client:
            _ask_rdf(client, recorder, ids, request_cap)
    finally:
        http.close()
    return _seal_and_log(project, run_dir, progress, api_key_used=bool(values))


def capture_scopus_cascade(
    project: Project,
    *,
    dois: Iterable[str] = (),
    scopus_ids: Iterable[str] = (),
    fallback_opt_in: bool,
    budget_requests: int,
    settings: Settings | None = None,
    transport: httpx.BaseTransport | None = None,
    rate_limiter: RateLimiter | None = None,
) -> CascadeRunManifest | None:
    """Run one cascade acquisition and seal it under ``raw/scopus-cascade/``.

    Args:
        project: The project; everything is written under ``project.raw_dir``.
        dois: DOIs for level 2 (``STANDARD``, batched); normalised, de-duplicated.
        scopus_ids: Scopus ids for level 3 (``META``, one request each); a
            ``scopus:`` prefix or ``2-s2.0-`` is accepted and stripped.
        fallback_opt_in: Must be true; recorded in the manifest.
        budget_requests: Cap on HTTP responses received (positive); approximate, since
            retried 429s inside one unit can overshoot it by up to ``MAX_ATTEMPTS - 1``.
        settings: Environment settings (the API key); defaults to ``Settings()``.
        transport: An ``httpx`` transport, for tests.
        rate_limiter: An injectable limiter, for tests.

    Returns:
        The sealed run's manifest, or ``None`` when there is nothing to ask for.

    Raises:
        ValidationError: Without opt-in, with a non-positive budget or a bad DOI or Scopus
            id (no request, no directory); on duplicate ids in one response (the run stays unsealed).
        ApiKeyInBodyError: If a response body contains the key or token.
    """
    require_capability(project, "scopus_cascade")
    if not fallback_opt_in:
        raise ValidationError("A cascade run needs fallback_opt_in (ADR 0041 Decision 6).")
    if budget_requests < 1:
        raise ValidationError("budget_requests must be at least 1 (ADR 0041 Decision 6).")
    doi_plan = list(dict.fromkeys(normalise_doi(d) for d in dois))
    id_plan = list(
        dict.fromkeys(i.removeprefix("scopus:").removeprefix("2-s2.0-") for i in scopus_ids)
    )
    # Reject what the client would reject mid-run, before any request or directory.
    if bad := next((d for d in doi_plan if '"' in d), None):
        raise ValidationError(f"DOI {bad!r} contains a double quote and cannot be queried.")
    if bad := next((i for i in id_plan if not _EID_RE.fullmatch(f"2-s2.0-{i}")), None):
        raise ValidationError(
            f"Scopus id {bad!r} is not numeric (expected digits or 2-s2.0-<digits>)."
        )
    if not doi_plan and not id_plan:
        logger.info("scopus_cascade.capture.nothing_to_request")
        return None

    resolved = settings if settings is not None else Settings()
    values, secrets = _key_forms(resolved)
    progress = _Progress(
        fallback_opt_in=fallback_opt_in,
        budget_requests=budget_requests,
        started_at=datetime.now(UTC),
    )
    run_dir = _open_run(project, progress)

    recorder = _Recorder(run_dir, progress, secrets=secrets)
    size = ScopusClient.PAGE_SIZE
    units: list[tuple[Literal["STANDARD", "META"], list[str]]] = [
        ("STANDARD", doi_plan[i : i + size]) for i in range(0, len(doi_plan), size)
    ] + [("META", [i]) for i in id_plan]
    http = httpx.Client(transport=transport, timeout=30.0, event_hooks={"response": [recorder]})
    try:
        with ScopusClient(resolved, http_client=http, rate_limiter=rate_limiter) as client:
            for view, identifiers in units:
                if progress.responses_seen >= budget_requests:
                    progress.stop_reason = "budget"
                    break
                recorder.view, recorder.identifiers = view, identifiers
                try:
                    if view == "STANDARD":
                        client.search_standard_by_dois(identifiers, fallback_opt_in=True)
                    else:
                        client.abstract_meta(f"2-s2.0-{identifiers[0]}", fallback_opt_in=True)
                except QuotaExceededError:
                    progress.stop_reason = "quota"
                    break
    finally:
        http.close()

    return _seal_and_log(project, run_dir, progress, api_key_used=bool(values))


__all__ = ["PROGRESS_FILENAME", "capture_scopus_cascade"]
