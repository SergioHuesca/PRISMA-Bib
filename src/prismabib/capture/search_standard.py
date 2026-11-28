"""#496, #497: read a STANDARD search by offset, repeat passes per part, seal it only when complete.

A STANDARD key cannot use a cursor, so the query is split by publication year
(:mod:`prismabib.capture.paging`) and each part is read from offset 0, in up to 5 passes in
alternating sort orders until its distinct EIDs equal its total (spec #490, Decisions 6, 7, 8,
12, 13). The run is sealed only when every part holds as many distinct EIDs as its own total and
the union over all parts equals the unsplit query's total, which is the manifest's
``total_results``. Anything less stays unsealed, and no store, count or screening reads it.

Layer 0 holds two forms of each page: ``page-NNNN.jsonl`` (and its ``.meta.json``), which the
loader reads and which is a canonical re-encoding, and ``raw-<part>-pass<k>-<offset>.json``, the
response body byte for byte as received. The raw files are not in ``payload_files``, so they
never change ``payload_sha256``; the paging record lists the digest of each and, written before
the manifest, is itself digested. The frozen manifest model has no field for any of this.

No STANDARD request is served from the HTTP response cache and none sends a cursor: pages come
from :meth:`~prismabib.sources.scopus.ScopusClient.search_page`.
"""

from __future__ import annotations

import functools
import hashlib
import json
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

import httpx
import structlog

from prismabib import __version__ as _CLIENT_VERSION
from prismabib.capture.layout import (
    RUN_MANIFEST_FILENAME,
    atomic_write_bytes,
    guard_writable,
    new_run_id,
)
from prismabib.capture.manifest import RunManifest
from prismabib.capture.openalex import ApiKeyInBodyError
from prismabib.capture.paging import (
    PassResult,
    SplitPlan,
    page_entries,
    read_part,
    split_by_year,
)
from prismabib.capture.progress import CaptureProgress
from prismabib.capture.search_plan import MEASURED_SIZE
from prismabib.capture.writer import (
    StoredPart,
    _CursorState,
    _entry_count,
    _save_cursor_state,
    _write_page,
    check_search_can_start,
    payload_sha256,
)
from prismabib.config import Settings, require_scopus_key
from prismabib.errors import CaptureCancelledError, ValidationError
from prismabib.project import Project
from prismabib.sources.ratelimit import RateLimiter
from prismabib.sources.scopus import JsonDict, ScopusClient

logger = structlog.get_logger(__name__)

PAGING_RECORD_FILENAME = "paging-record.json"
#: Bumped when the paging record's shape changes (ticket #500 verifies its digest).
PAGING_RECORD_VERSION = 1


class IncompleteSearchError(ValidationError):
    """A STANDARD search did not reach the API's total; it is unsealed and its work is kept."""


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


class _BodyTap:
    """The ``httpx`` response hook that holds the last successful body, exactly as received.

    Refuses a body that contains the key or token (raw, percent-encoded or JSON-escaped).
    """

    def __init__(self, settings: Settings) -> None:
        tokens = [require_scopus_key(settings), settings.scopus_insttoken]
        values = [t.get_secret_value() for t in tokens if t is not None]
        forms = {f for v in values for f in (v, quote_plus(v, safe=""), json.dumps(v)[1:-1])}
        self._secrets = [f.encode() for f in forms if f]
        self.body = b""

    def __call__(self, response: httpx.Response) -> None:
        if not response.is_success:
            return
        response.read()
        if any(secret in response.content for secret in self._secrets):
            raise ApiKeyInBodyError(
                "A Scopus response contains the key or token; it was not written and the run "
                "stays unsealed."
            )
        self.body = response.content


def _pass_record(index: int, result: PassResult) -> dict[str, Any]:
    """One pass as the paging record lists it; ``distinct`` is the part's union so far."""
    return {
        "part": index,
        "pass": result.number,
        "sort": result.sort,
        "entries_read": result.entries_read,
        "new": result.new,
        "repeated": result.repeated,
        "distinct": result.distinct,
    }


class _Reader:
    """One STANDARD run: its directory, its state sidecar, and what each part has yielded."""

    def __init__(
        self,
        project: Project,
        query: str,
        plan: SplitPlan,
        *,
        client: ScopusClient,
        tap: _BodyTap,
        notify: Callable[[CaptureProgress], None],
        cancel: threading.Event | None,
    ) -> None:
        self.plan, self.client, self.tap, self.notify, self.cancel = (
            plan,
            client,
            tap,
            notify,
            cancel,
        )
        self.run_id = new_run_id()
        self.run_dir = project.raw_dir / self.run_id
        self.run_dir.mkdir(parents=True)
        self.state = _CursorState(
            query=query,
            view="STANDARD",
            endpoint=ScopusClient.SEARCH_ENDPOINT,
            started_at=datetime.now(UTC),
            total_results=plan.total,
            parts=[StoredPart(query=p.query, total=p.total, label=p.label) for p in plan.parts],
        )
        _save_cursor_state(self.run_dir, self.state)  # the split, before the first page
        self.seen: list[set[str]] = [set() for _ in plan.parts]
        self.raw: list[dict[str, str]] = []
        self.passes: list[dict[str, Any]] = []
        self.entries_read = 0

    def read_all(self) -> None:
        self.notify(CaptureProgress("started", self.run_id, 0, 0, self.plan.total, standard=True))
        for index, part in enumerate(self.plan.parts):
            if part.total == 0:
                continue  # a part with no records is complete and is not read
            results = read_part(
                self.client.search_page,
                part,
                self.seen[index],
                on_page=functools.partial(self._keep, index),
            )
            self.passes += [_pass_record(index, result) for result in results]

    def _keep(self, index: int, pass_number: int, offset: int, page: JsonDict) -> None:
        guard_writable(self.run_dir)
        name = f"raw-{index:02d}-pass{pass_number}-{offset:05d}.json"
        atomic_write_bytes(self.run_dir / name, self.tap.body)
        self.raw.append({"file": name, "sha256": hashlib.sha256(self.tap.body).hexdigest()})
        filename = f"page-{len(self.state.payload_files):04d}.jsonl"
        _write_page(self.run_dir, filename, page)
        self.state.payload_files.append(filename)
        _save_cursor_state(self.run_dir, self.state)
        self.entries_read += len(page_entries(page))
        logger.info(
            "capture.page_written",
            run_id=self.run_id,
            page_index=len(self.state.payload_files) - 1,
            result_count=_entry_count(page),
            total_results=self.plan.total,
        )
        self.notify(
            CaptureProgress(
                "page",
                self.run_id,
                len(self.state.payload_files),
                self.entries_read,
                self.plan.total,
                standard=True,
            )
        )
        if self.cancel is not None and self.cancel.is_set():
            raise CaptureCancelledError(f"capture of run {self.run_id} cancelled; resume it later.")

    def require_complete(self) -> None:
        """Raise unless every part holds its own total and the parts together hold the query's."""
        gaps = [
            f"{part.label}: {part.total - len(seen):,} of {part.total:,}"
            for part, seen in zip(self.plan.parts, self.seen, strict=True)
            if len(seen) != part.total
        ]
        if gaps:
            raise IncompleteSearchError(
                f"The search is not complete, so it is not sealed and nothing uses it. "
                f"Missing (or surplus) records by part -- {'; '.join(gaps)}. "
                "The pages read are kept."
            )
        distinct = len(set().union(*self.seen))
        if distinct != self.plan.total:
            raise IncompleteSearchError(
                f"The parts hold {distinct:,} distinct records together, not the "
                f"{self.plan.total:,} the whole query reports, so the search is not sealed."
            )

    def paging_record(self) -> dict[str, Any]:
        repeated = sum(p["repeated"] for p in self.passes)
        body: dict[str, Any] = {
            "version": PAGING_RECORD_VERSION,
            "query": self.state.query,
            "view": "STANDARD",
            "total": self.plan.total,
            "beyond_measured_size": self.plan.total > MEASURED_SIZE,
            "parts": [
                {"query": p.query, "label": p.label, "total": p.total, "distinct": len(seen)}
                for p, seen in zip(self.plan.parts, self.seen, strict=True)
            ],
            "passes": self.passes,
            "repeated_entries": repeated,
            "raw_files": self.raw,
        }
        return {**body, "digest": hashlib.sha256(_canonical(body)).hexdigest()}

    def seal(self, criteria_version: str) -> RunManifest:
        self.require_complete()
        guard_writable(self.run_dir)
        atomic_write_bytes(
            self.run_dir / PAGING_RECORD_FILENAME,
            json.dumps(self.paging_record(), indent=2, sort_keys=True).encode() + b"\n",
        )  # before the manifest: a crash between the two leaves an unsealed run
        files = self.state.payload_files
        manifest = RunManifest(
            run_id=self.run_id,
            started_at=self.state.started_at,
            finished_at=datetime.now(UTC),
            endpoint=ScopusClient.SEARCH_ENDPOINT,
            query=self.state.query,
            view="STANDARD",
            total_results=self.plan.total,
            pages_fetched=len(files),
            payload_files=list(files),
            payload_sha256=payload_sha256(self.run_dir, files),
            client_version=_CLIENT_VERSION,
            criteria_version=criteria_version,
        )
        atomic_write_bytes(
            self.run_dir / RUN_MANIFEST_FILENAME,
            manifest.model_dump_json(indent=2).encode("utf-8") + b"\n",
        )
        (self.run_dir / "cursor.json").unlink(missing_ok=True)
        logger.info("capture.run_sealed", run_id=self.run_id, total_results=self.plan.total)
        self.notify(
            CaptureProgress(
                "sealed", self.run_id, len(files), self.entries_read, self.plan.total, standard=True
            )
        )
        return manifest


def standard_summary(run_dir: Path) -> list[str]:
    """The lines ``search`` prints about a sealed STANDARD run: parts, passes, repeats, size mark."""
    record = json.loads((run_dir / PAGING_RECORD_FILENAME).read_text(encoding="utf-8"))
    lines = [
        f"parts          {len(record['parts'])} (read by offset, no cursor)",
        f"passes         {len(record['passes'])}",
        f"repeated       {record['repeated_entries']:,} repeated entries (not duplicates)",
        f"paging record  {PAGING_RECORD_FILENAME} (digest {record['digest']})",
    ]
    if record["beyond_measured_size"]:
        lines.append(f"size           beyond the measured size of {MEASURED_SIZE:,} records")
    return lines


def capture_standard_search(
    project: Project,
    *,
    query: str | None = None,
    cancel: threading.Event | None = None,
    on_progress: Callable[[CaptureProgress], None] | None = None,
    on_plan: Callable[[SplitPlan], None] | None = None,
    settings: Settings | None = None,
    rate_limiter: RateLimiter | None = None,
) -> RunManifest:
    """Run one STANDARD search: count and split, store the split, read each part (up to 5 passes), seal.

    Args:
        project: The project; its Search view must be STANDARD.
        query: The Scopus query; ``None`` builds it from the project's ``[query]`` table.
        cancel: When set, the search stops after the next page with
            :class:`~prismabib.errors.CaptureCancelledError`; the run stays unsealed.
        on_progress: Called at the start, after each page and at the seal.
        on_plan: Called with the split after counting and before the first page is requested.
        settings: The keys to use; ``None`` reads the environment.
        rate_limiter: Injectable for tests; defaults to the Scopus default.

    Returns:
        The sealed run's manifest.

    Raises:
        IncompleteSearchError: If a part, or the union of the parts, falls short of its total.
        ConfigError: On a refusal that needs no request, or a year holding over 5,000 records.
        ValidationError: If the parts of a parent do not add up to it, or a page has no EID.
        AuthError: On a 401, with the message that names the Search view setting.
        EntitlementError: On a 403, likewise.
        CaptureCancelledError: If ``cancel`` was set; the run is unsealed.
    """
    settings = settings or Settings()
    resolved = check_search_can_start(project, settings, query)
    tap = _BodyTap(settings)
    with (
        httpx.Client(timeout=30.0, event_hooks={"response": [tap]}) as http,
        ScopusClient(
            settings, http_client=http, rate_limiter=rate_limiter or RateLimiter()
        ) as client,
    ):
        plan = split_by_year(resolved, client.count_total, last_year=datetime.now(UTC).year + 1)
        reader = _Reader(
            project,
            resolved,
            plan,
            client=client,
            tap=tap,
            notify=on_progress or (lambda _p: None),
            cancel=cancel,
        )
        if on_plan is not None:
            on_plan(plan)
        reader.read_all()
    return reader.seal(project.criteria.version)


__all__ = [
    "PAGING_RECORD_FILENAME",
    "IncompleteSearchError",
    "capture_standard_search",
    "standard_summary",
]
