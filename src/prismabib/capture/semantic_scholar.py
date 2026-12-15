"""The Semantic Scholar Layer 0 run: persist every response, then seal (ADR 0050, after ADR 0031).

A citation-search registration (ADR 0050) whose paper OpenAlex did not resolve can be registered
from a sealed Semantic Scholar Graph API response. :func:`capture_semantic_scholar` asks the API
for each DOI (``/paper/DOI:<doi>``) and each ``(title, year)`` pair
(``/paper/search/match``) and writes ``raw/semanticscholar/<run_id>/response-NNNN.jsonl``, one
file per HTTP response, then ``manifest.json``, the seal, exactly as ADR 0031 does for OpenAlex.

Only a 200 or a 404 is stored. A 429 or 5xx is retried a few times with a pause and is never
stored; when the retries run out the run stays unsealed, and a later capture starts a new run
(an unsealed run is never read). A 401 or 403 is stored and then raised: the run never seals.

**The key.** An optional ``SEMANTIC_SCHOLAR_API_KEY`` is read from the environment (or
``.env``) and sent as the ``x-api-key`` header. The manifest holds ``api_key_used`` only, never
the key, and a body that contains it is never written: the run stays unsealed and the error
names the file only.

:func:`read_s2_response` is the reader the registration writer and the loader share.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, Final, Literal

import httpx
import structlog
from pydantic import BaseModel, ConfigDict

from prismabib import __version__ as _CLIENT_VERSION
from prismabib.capture.layout import (
    RUN_MANIFEST_FILENAME,
    SEMANTIC_SCHOLAR_DIRNAME,
    atomic_write_bytes,
    guard_writable,
    is_sealed,
    new_run_id,
)
from prismabib.capture.openalex import (
    _encode_line,  # pyright: ignore[reportPrivateUsage]  # one encoding rule (ADR 0031 Decision 2)
)
from prismabib.capture.writer import payload_sha256
from prismabib.config import Settings
from prismabib.errors import AuthError, EntitlementError, UpstreamError, ValidationError
from prismabib.project import Project
from prismabib.source_mode import require_capability
from prismabib.sources.openalex import normalise_doi, normalise_title
from prismabib.sources.semantic_scholar import ENDPOINT, FIELDS

logger = structlog.get_logger(__name__)

#: Responses that are data. A 429/5xx is retried and never stored.
_STORED_STATUSES: Final = frozenset({200, 401, 403, 404})
_RETRYABLE: Final = frozenset({429, 500, 502, 503, 504})
#: Pause between two requests: the shared, keyless rate is about one request a second.
MIN_INTERVAL_SECONDS: Final = 1.1
MAX_RETRIES: Final = 4
_KEY_HEADER: Final = "x-api-key"

S2Lookup = Literal["doi", "title_match", "arxiv"]
#: The ``held`` key of an arXiv lookup (kept apart from DOIs, ADR 0051).
ARXIV_KEY_PREFIX: Final = "ARXIV:"


class S2Request(BaseModel):
    """One HTTP request of a Semantic Scholar run, and the one file that holds its response.

    Attributes:
        index: Request order; also the number in ``response-NNNN.jsonl``.
        file: The response file, relative to the run directory.
        sha256: Digest of the stored file's bytes.
        encoding: ``verbatim`` (the body plus a newline) or ``compact`` (the body held a line
            break; ``raw_sha256`` digests the body as received).
        raw_sha256: Digest of the body as received; set only when compact.
        lookup: ``doi``, ``title_match`` or (ADR 0051) ``arxiv``.
        identifier: The normalised DOI, the title as sent, or the arXiv id (lower case).
        year: The year filter of a title match; ``None`` for a DOI.
        params: The query parameters as sent (never the key, which is a header).
        http_status: 200, 401, 403 or 404.
        retrieved_at: The real request time (UTC).
        paper_id: The ``paperId`` the response holds; ``None`` for a 404 or no paper.
    """

    model_config = ConfigDict(frozen=True)

    index: int
    file: str
    sha256: str
    encoding: Literal["verbatim", "compact"]
    raw_sha256: str | None = None
    lookup: S2Lookup
    identifier: str
    year: int | None = None
    params: dict[str, str]
    http_status: int
    retrieved_at: datetime
    paper_id: str | None = None


class S2RunManifest(BaseModel):
    """The manifest of one Semantic Scholar Layer 0 run; its presence is the seal."""

    model_config = ConfigDict(frozen=True)

    run_id: str
    started_at: datetime
    finished_at: datetime
    endpoint: str
    api_key_used: bool
    requests: list[S2Request]
    payload_files: list[str]
    payload_sha256: str
    client_version: str


class S2KeyInBodyError(ValidationError):
    """A response body contains the API key; it was not written."""


def papers_in(body: Any) -> list[dict[str, Any]]:
    """The papers of one parsed body: a paper object, or the ``data`` list of a title match."""
    if isinstance(body, dict) and isinstance(body.get("data"), list):
        return [p for p in body["data"] if isinstance(p, dict) and p.get("paperId")]
    if isinstance(body, dict) and body.get("paperId"):
        return [body]
    return []


def _paper_id(status: int, body: bytes) -> str | None:
    if status != 200:
        return None
    try:
        papers = papers_in(json.loads(body))
    except ValueError:
        return None
    first = papers[0].get("paperId") if papers else None
    return first if isinstance(first, str) else None


def held(s2_dir: Path) -> set[str | tuple[str, int]]:
    """DOIs, ``ARXIV:<id>`` keys and ``(normalised title, year)`` pairs a sealed run already
    answered (200 or 404)."""
    found: set[str | tuple[str, int]] = set()
    for manifest in sealed_manifests(s2_dir):
        for request in manifest.requests:
            if request.http_status not in (200, 404):
                continue
            if request.lookup == "doi":
                found.add(request.identifier)
            elif request.lookup == "arxiv":
                found.add(ARXIV_KEY_PREFIX + request.identifier)
            elif request.year is not None:
                found.add((normalise_title(request.identifier), request.year))
    return found


def sealed_manifests(s2_dir: Path) -> list[S2RunManifest]:
    """Every sealed run's readable manifest under ``raw/semanticscholar/``, oldest first.

    A manifest that does not parse is skipped, as an unreadable OpenAlex manifest is: its
    responses cannot back a registration, and a later capture asks again.
    """
    if not s2_dir.is_dir():
        return []
    manifests: list[S2RunManifest] = []
    for run_dir in sorted(p for p in s2_dir.iterdir() if p.is_dir() and is_sealed(p)):
        try:
            text = (run_dir / RUN_MANIFEST_FILENAME).read_text(encoding="utf-8")
            manifests.append(S2RunManifest.model_validate_json(text))
        except (OSError, ValueError):
            logger.warning("semantic_scholar.manifest_unreadable", run=run_dir.name)
    return manifests


@dataclass(frozen=True)
class _Unit:
    lookup: S2Lookup
    identifier: str
    year: int | None = None

    def request(self) -> tuple[str, dict[str, str]]:
        if self.lookup == "doi":
            return f"{ENDPOINT}/paper/DOI:{self.identifier}", {"fields": FIELDS}
        if self.lookup == "arxiv":
            return f"{ENDPOINT}/paper/ARXIV:{self.identifier}", {"fields": FIELDS}
        params = {"query": self.identifier, "fields": FIELDS}
        if self.year is not None:
            params["year"] = str(self.year)
        return f"{ENDPOINT}/paper/search/match", params


def plan_semantic_scholar(
    project: Project,
    *,
    dois: Iterable[str] = (),
    titles: Iterable[tuple[str, int]] = (),
    refresh: bool = False,
    arxiv_ids: Iterable[str] = (),
) -> list[tuple[str, str, int | None]]:
    """The requests a capture would send: ``(lookup, identifier, year)``; nothing is sent."""
    return [
        (u.lookup, u.identifier, u.year) for u in _plan(project, dois, titles, refresh, arxiv_ids)
    ]


def _plan(
    project: Project,
    dois: Iterable[str],
    titles: Iterable[tuple[str, int]],
    refresh: bool,
    arxiv_ids: Iterable[str] = (),
) -> list[_Unit]:
    already = set() if refresh else held(project.raw_dir / SEMANTIC_SCHOLAR_DIRNAME)
    units = [
        _Unit("doi", d) for d in dict.fromkeys(normalise_doi(d) for d in dois) if d not in already
    ]
    units += [
        _Unit("arxiv", a)
        for a in dict.fromkeys(a.strip().lower() for a in arxiv_ids if a.strip())
        if ARXIV_KEY_PREFIX + a not in already
    ]
    seen: set[tuple[str, int]] = set()
    for title, year in titles:
        key = (normalise_title(title), year)
        if key not in already and key not in seen:
            seen.add(key)
            units.append(_Unit("title_match", title, year))
    return units


def capture_semantic_scholar(
    project: Project,
    *,
    dois: Iterable[str] = (),
    titles: Iterable[tuple[str, int]] = (),
    refresh: bool = False,
    settings: Settings | None = None,
    transport: httpx.BaseTransport | None = None,
    sleep: Callable[[float], None] = time.sleep,
    arxiv_ids: Iterable[str] = (),
) -> S2RunManifest | None:
    """Run one Semantic Scholar acquisition and seal it under ``raw/semanticscholar/``.

    Args:
        project: The project; everything is written under ``project.raw_dir``.
        dois: DOIs to look up (``/paper/DOI:<doi>``); normalised and de-duplicated.
        titles: ``(title, year)`` pairs for ``/paper/search/match``.
        arxiv_ids: ADR 0051: arXiv ids to look up (``/paper/ARXIV:<id>``), for the type
            fallback of a work with no DOI Semantic Scholar knows.
        refresh: Ask again for identifiers a sealed run already answered.
        settings: Environment settings (the optional key); defaults to ``Settings()``.
        transport: An ``httpx`` transport, for tests.
        sleep: The pause between requests and before a retry; injected in tests.

    Returns:
        The sealed run's manifest, or ``None`` when nothing needed asking.

    Raises:
        ConfigError: If the project's sources mode does not allow the lookup (mode ``scopus``).
        AuthError, EntitlementError: On a 401 or 403; the response is on disk and the run
            stays unsealed.
        UpstreamError: When a 429 or 5xx persists after the retries; the run stays unsealed.
        S2KeyInBodyError: If a response body contains the API key.
    """
    require_capability(project, "semantic_scholar_lookup")
    units = _plan(project, dois, titles, refresh, arxiv_ids)
    if not units:
        logger.info("semantic_scholar.capture.nothing_to_request")
        return None
    resolved = settings if settings is not None else Settings()
    key_secret = resolved.semantic_scholar_api_key
    secret = key_secret.get_secret_value() if key_secret is not None else ""
    headers = {_KEY_HEADER: secret} if secret else {}

    started = datetime.now(UTC)
    run_dir = project.raw_dir / SEMANTIC_SCHOLAR_DIRNAME / new_run_id()
    run_dir.mkdir(parents=True)
    logger.info("semantic_scholar.capture.run_started", run_id=run_dir.name, requests=len(units))
    requests: list[S2Request] = []
    with httpx.Client(transport=transport, timeout=30.0, headers=headers) as http:
        for position, unit in enumerate(units):
            if position:
                sleep(MIN_INTERVAL_SECONDS)
            url, params = unit.request()
            response = _send(http, url, params, sleep)
            requests.append(_store(run_dir, len(requests), unit, params, response, secret))
            if response.status_code == 401:
                raise AuthError(
                    f"Semantic Scholar refused the key (HTTP 401); {requests[-1].file} is kept "
                    "and the run stays unsealed."
                )
            if response.status_code == 403:
                raise EntitlementError(
                    f"Semantic Scholar refused the request (HTTP 403); {requests[-1].file} is "
                    "kept and the run stays unsealed."
                )
    files = [r.file for r in requests]
    manifest = S2RunManifest(
        run_id=run_dir.name,
        started_at=started,
        finished_at=datetime.now(UTC),
        endpoint=ENDPOINT,
        api_key_used=bool(secret),
        requests=requests,
        payload_files=files,
        payload_sha256=payload_sha256(run_dir, files),
        client_version=_CLIENT_VERSION,
    )
    guard_writable(run_dir)
    atomic_write_bytes(
        run_dir / RUN_MANIFEST_FILENAME, manifest.model_dump_json(indent=2).encode("utf-8") + b"\n"
    )
    logger.info("semantic_scholar.capture.run_sealed", run_id=run_dir.name)
    return manifest


def _send(
    http: httpx.Client, url: str, params: dict[str, str], sleep: Callable[[float], None]
) -> httpx.Response:
    """One request, retried on 429, 5xx and network errors; a stored status is returned as is."""
    problem = "no answer"
    for attempt in range(MAX_RETRIES + 1):
        try:
            response = http.get(url, params=params)
        except httpx.TransportError as exc:
            problem, wait = f"a network error ({type(exc).__name__})", ""
        else:
            if response.status_code in _STORED_STATUSES:
                return response
            if response.status_code not in _RETRYABLE:
                problem = f"HTTP {response.status_code}"
                break
            problem, wait = f"HTTP {response.status_code}", response.headers.get("retry-after", "")
        if attempt < MAX_RETRIES:
            sleep(float(wait) if wait.isdigit() else 2.0 * (attempt + 1))
    raise UpstreamError(
        f"Semantic Scholar answered {problem} for {url}; the run stays unsealed and a later "
        "capture starts a new one."
    )


def _store(
    run_dir: Path,
    index: int,
    unit: _Unit,
    params: dict[str, str],
    response: httpx.Response,
    secret: str,
) -> S2Request:
    body = response.content
    name = f"response-{index:04d}.jsonl"
    if secret and secret.encode("utf-8") in body:
        raise S2KeyInBodyError(
            f"The response for {name} contains the Semantic Scholar API key; it was not "
            "written and the run stays unsealed."
        )
    line, encoding, raw_sha256 = _encode_line(body)
    guard_writable(run_dir)
    atomic_write_bytes(run_dir / name, line)
    return S2Request(
        index=index,
        file=name,
        sha256=hashlib.sha256(line).hexdigest(),
        encoding=encoding,
        raw_sha256=raw_sha256,
        lookup=unit.lookup,
        identifier=unit.identifier,
        year=unit.year,
        params=params,
        http_status=response.status_code,
        retrieved_at=datetime.now(UTC),
        paper_id=_paper_id(response.status_code, body),
    )


# -- reading a stored response (shared by the writer and the loader) ----------------------------


@dataclass(frozen=True)
class StoredS2Response:
    """One sealed Semantic Scholar response, read back from Layer 0."""

    file: str
    sha256: str
    papers: list[dict[str, Any]]


class S2ResponseRefusal(ValidationError):
    """A stored Semantic Scholar response cannot back a registration."""


def read_s2_response(raw_dir: Path, file: str) -> StoredS2Response:
    """Read ``raw/<file>`` (``semanticscholar/<run>/response-NNNN.jsonl``) and check it.

    Raises:
        S2ResponseRefusal: If the body is missing, is not in a sealed run, is not named by its
            manifest, is not a 200, or does not match its manifest digest.
    """
    parts = PurePosixPath(file).parts
    if len(parts) != 3 or parts[0] != SEMANTIC_SCHOLAR_DIRNAME or ".." in parts or "\\" in file:
        raise S2ResponseRefusal(
            f"payload file {file!r} is not {SEMANTIC_SCHOLAR_DIRNAME}/<run>/response-N.jsonl"
        )
    run_dir = raw_dir / parts[0] / parts[1]
    path = run_dir / parts[2]
    if not path.is_file():
        raise S2ResponseRefusal(f"the Semantic Scholar body {file!r} is missing from Layer 0")
    if not is_sealed(run_dir):
        raise S2ResponseRefusal(f"{file!r} is not in a sealed Semantic Scholar run")
    try:
        manifest = S2RunManifest.model_validate_json(
            (run_dir / RUN_MANIFEST_FILENAME).read_text(encoding="utf-8")
        )
    except ValueError as exc:
        raise S2ResponseRefusal(f"the manifest of {parts[1]} is unreadable: {exc}") from exc
    request = next((r for r in manifest.requests if r.file == parts[2]), None)
    if request is None:
        raise S2ResponseRefusal(f"{file!r} is not named by its run's manifest")
    if request.http_status != 200:
        raise S2ResponseRefusal(f"{file!r} is an HTTP {request.http_status} response")
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if digest != request.sha256:
        raise S2ResponseRefusal(f"{file!r} does not match its manifest digest")
    try:
        body: Any = json.loads(data.decode("utf-8").strip() or "{}")
    except (ValueError, RecursionError) as exc:
        raise S2ResponseRefusal(f"{file!r} is not valid JSON: {exc}") from exc
    return StoredS2Response(file=file, sha256=digest, papers=papers_in(body))


__all__ = [
    "MAX_RETRIES",
    "MIN_INTERVAL_SECONDS",
    "S2KeyInBodyError",
    "S2Request",
    "S2ResponseRefusal",
    "S2RunManifest",
    "StoredS2Response",
    "capture_semantic_scholar",
    "held",
    "papers_in",
    "plan_semantic_scholar",
    "read_s2_response",
    "sealed_manifests",
]
