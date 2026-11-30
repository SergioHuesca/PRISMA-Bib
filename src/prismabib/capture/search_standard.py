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
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, NoReturn, cast
from urllib.parse import quote_plus

import httpx
import structlog

from prismabib import __version__ as _CLIENT_VERSION
from prismabib.capture.layout import (
    RUN_MANIFEST_FILENAME,
    atomic_write_bytes,
    guard_writable,
    is_sealed,
    new_run_id,
)
from prismabib.capture.manifest import RunManifest
from prismabib.capture.openalex import ApiKeyInBodyError
from prismabib.capture.paging import (
    PAGE_SIZE,
    EntryWithoutEidError,
    Part,
    PassResult,
    SplitPlan,
    page_entries,
    read_part,
)
from prismabib.capture.progress import CaptureProgress
from prismabib.capture.search_cap import (
    RequestBudget,
    RequestCapReachedError,
    SearchStoppedError,
    is_stop,
)
from prismabib.capture.search_counts import KeptCounts
from prismabib.capture.search_plan import MEASURED_SIZE, counted_plan, requests_per_pass
from prismabib.capture.writer import (
    _CURSOR_FILENAME,
    NoEidPage,
    PartProgress,
    PassEntry,
    RefusedRequest,
    StoredPage,
    StoredPart,
    _CursorState,
    _entry_count,
    _find_resumable_run,
    _load_cursor_state,
    _save_cursor_state,
    _write_page,
    check_search_can_start,
    payload_sha256,
)
from prismabib.config import Settings
from prismabib.errors import (
    AuthError,
    CaptureCancelledError,
    EntitlementError,
    PrismabibError,
    StoreError,
    ValidationError,
)
from prismabib.project import Project
from prismabib.sources.ratelimit import RateLimiter
from prismabib.sources.scopus import JsonDict, ScopusClient, extract_total_results

logger = structlog.get_logger(__name__)

PAGING_RECORD_FILENAME = "paging-record.json"
#: Bumped when the paging record's shape changes (ticket #500 verifies its digest).
PAGING_RECORD_VERSION = 1


class IncompleteSearchError(ValidationError):
    """A STANDARD search did not reach the API's total; it is unsealed and its work is kept."""


class RunDiscardedError(ValidationError):
    """A STANDARD run whose data can no longer be trusted: marked discarded, its pages kept."""


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


class _BodyTap:
    """The ``httpx`` response hook that holds the last successful body, exactly as received.

    Refuses a body that contains the key or token (raw, percent-encoded or JSON-escaped).
    """

    def __init__(self, settings: Settings) -> None:
        tokens = [settings.scopus_api_key, settings.scopus_insttoken]  # checked before a search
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


def _pass_entry(index: int, result: PassResult) -> PassEntry:
    """One pass as the paging record lists it; ``distinct`` is the part's union so far."""
    return PassEntry(
        part=index,
        pass_number=result.number,
        sort=result.sort,
        entries_read=result.entries_read,
        new=result.new,
        repeated=result.repeated,
        distinct=result.distinct,
    )


def _pass_json(entry: PassEntry) -> dict[str, Any]:
    """A pass in the paging record's own key names (``pass``, not ``pass_number``)."""
    fields = entry.model_dump(exclude={"pass_number"})
    return {**fields, "pass": entry.pass_number}


def _eids_of(page_file: Path) -> set[str]:
    """The EIDs of a stored page (one canonical-JSON entry per line)."""
    lines = page_file.read_text(encoding="utf-8").splitlines()
    return {json.loads(line)["eid"] for line in lines if line}


def _plan_of(state: _CursorState) -> SplitPlan:
    parts = tuple(Part(p.query, p.total, p.label) for p in state.parts)
    return SplitPlan(cast("int", state.total_results), parts)


class _Reader:
    """One STANDARD run, new or resumed: its directory, its sidecar, and what each part holds."""

    def __init__(
        self,
        run_dir: Path,
        state: _CursorState,
        *,
        client: ScopusClient,
        tap: _BodyTap,
        notify: Callable[[CaptureProgress], None],
        cancel: threading.Event | None,
        budget: RequestBudget,
        kept: KeptCounts | None,
        resumed: bool,
    ) -> None:
        self.run_dir, self.state, self.client, self.tap = run_dir, state, client, tap
        self.notify, self.cancel, self.resumed = notify, cancel, resumed
        self.budget, self.kept = budget, kept  # kept: the counts a new run started from
        self.phase: Literal["recount", "read"] = "read"
        self.run_id, self.plan = run_dir.name, _plan_of(state)
        self.seen: list[set[str]] = [set() for _ in self.plan.parts]
        for page in state.pages:
            self.seen[page.part] |= _eids_of(run_dir / page.file)
        self.entries_read = 0  # by this call
        self.last_request: dict[str, Any] = {}

    @classmethod
    def new(cls, project: Project, query: str, plan: SplitPlan, **kwargs: Any) -> _Reader:
        run_dir = project.raw_dir / new_run_id()
        run_dir.mkdir(parents=True)
        state = _CursorState(
            query=query,
            view="STANDARD",
            endpoint=ScopusClient.SEARCH_ENDPOINT,
            started_at=datetime.now(UTC),
            total_results=plan.total,
            parts=[StoredPart(query=p.query, total=p.total, label=p.label) for p in plan.parts],
            progress=[PartProgress() for _ in plan.parts],
        )
        _save_cursor_state(run_dir, state)  # the split, before the first page
        return cls(run_dir, state, resumed=False, **kwargs)

    def run(self, criteria_version: str, on_plan: Callable[[SplitPlan], None]) -> RunManifest:
        """Recount (a resumed run), read every part, seal; any stop is recorded in the run."""
        try:
            if self.resumed:
                self.require_cap_for_recount()
                self.recount()
            on_plan(self.plan)
            self.read_all()
            return self.seal(criteria_version)
        except PrismabibError as exc:
            self.record_stop(exc)
            if is_stop(exc):
                raise self.budget.stopped(exc, self.stop_note()) from exc
            raise

    def stop_note(self) -> str:
        """What a cap or quota stop says about the run, by the point it came at."""
        if self.phase == "recount":
            return (
                "The recount before reading is unfinished, so no page was read and the run stays "
                "unfinished. The search can resume: the next call counts the whole query and "
                "every part again in full."
            )
        if not self.state.pages:
            return plan_needs(self.plan)
        return (
            "The pages read are kept and the run stays unsealed. The search can resume: search "
            "again to continue without repeating any read."
        )

    def require_cap_for_recount(self) -> None:
        """Refuse, before any request, a cap below the recount of every part plus one page."""
        needed = len(self.plan.parts) + 2
        if self.budget.cap is not None and self.budget.cap < needed:
            raise SearchStoppedError(
                f"The cap of {self.budget.cap:,} is below the {needed:,} requests a resumed run "
                f"needs: the whole query and {len(self.plan.parts):,} part(s) are counted again, "
                f"then one page is read. The smallest cap that can read a page is {needed:,}. No "
                "request was sent and the run stays unfinished: the search can resume with a "
                "larger cap."
            )

    def drop_counts(self) -> None:
        """The run holds its split and a page, or has sealed: the kept counts are not needed."""
        if self.kept is not None:
            self.kept.remove()
            self.kept = None

    def discard(self, reason: str) -> NoReturn:
        """Mark the run discarded with ``reason`` (its pages stay) and stop."""
        self.drop_counts()
        self.state.discarded, self.state.discard_reason = True, reason
        _save_cursor_state(self.run_dir, self.state)
        raise RunDiscardedError(
            f"{reason} The run is marked discarded (its pages are kept); search again to start "
            "a new run."
        )

    def count(self, query: str) -> int:
        self.last_request = {"query": query, "start": None, "sort": None}
        return self.budget.guard(self.client.count_total)(query)

    def recount(self) -> None:
        """Count the whole query and every part again, before any page; a changed total discards."""
        self.phase = "recount"
        counted = [(self.state.query, self.plan.total)]
        counted += [(part.query, part.total) for part in self.plan.parts]
        for query, stored in counted:
            if (now := self.count(query)) != stored:
                self.discard(
                    f"The query {query!r} now reports {now:,} records, not the {stored:,} the "
                    "run stored."
                )
        self.phase = "read"

    def fetch(self, query: str, offset: int, sort: str | None) -> JsonDict:
        """One page of a part; a total that differs from the stored one discards the run."""
        self.last_request = {"query": query, "start": offset, "sort": sort}
        page = self.budget.guard(self.client.search_page)(query, offset, sort)
        stored = next(p.total for p in self.plan.parts if p.query == query)
        if (now := extract_total_results(page)) != stored:
            self.discard(
                f"A page of {query!r} at offset {offset} reports {now:,} records, not the "
                f"{stored:,} the run stored."
            )
        return page

    def progress_event(
        self, event: Literal["started", "resumed", "page", "sealed"], pages: int, entries: int
    ) -> CaptureProgress:
        """A report with the distinct records the run holds (the parts are disjoint years)."""
        distinct = sum(len(seen) for seen in self.seen)
        return CaptureProgress(
            event, self.run_id, pages, entries, self.plan.total, standard=True, distinct=distinct
        )

    def read_all(self) -> None:
        event: Literal["started", "resumed"] = "resumed" if self.resumed else "started"
        pages = len(self.state.pages)
        self.notify(self.progress_event(event, pages, 0))
        for index, part in enumerate(self.plan.parts):
            progress = self.state.progress[index]
            read_part(
                self.fetch,
                part,
                self.seen[index],
                on_page=functools.partial(self._keep, index),
                on_pass=functools.partial(self._pass_done, index),
                resume=(progress.passes_done + 1, progress.next_offset),
            )

    def _pass_done(self, index: int, result: PassResult) -> None:
        held = self.state.progress[index]  # the pass's whole count, across any resumed calls
        whole = replace(
            result, entries_read=held.pass_entries, new=result.distinct - held.pass_base
        )
        self.state.progress[index] = PartProgress(
            passes_done=result.number, pass_base=result.distinct
        )
        self.state.pass_log.append(_pass_entry(index, whole))
        _save_cursor_state(self.run_dir, self.state)

    def _keep(self, index: int, pass_number: int, offset: int, page: JsonDict) -> None:
        guard_writable(self.run_dir)
        self.drop_counts()
        raw = f"raw-{index:02d}-pass{pass_number}-{offset:05d}.json"
        atomic_write_bytes(self.run_dir / raw, self.tap.body)
        name = f"page-{len(self.state.payload_files):04d}.jsonl"
        _write_page(self.run_dir, name, page)
        digest = hashlib.sha256(self.tap.body).hexdigest()
        self.state.payload_files.append(name)
        self.state.pages.append(
            StoredPage(
                file=name,
                part=index,
                pass_number=pass_number,
                offset=offset,
                raw=raw,
                sha256=digest,
            )
        )
        held = self.state.progress[index]
        self.state.progress[index] = PartProgress(
            passes_done=pass_number - 1,
            next_offset=offset + PAGE_SIZE,
            pass_entries=held.pass_entries + len(page_entries(page)),
            pass_base=held.pass_base,
        )
        _save_cursor_state(self.run_dir, self.state)
        self.entries_read += len(page_entries(page))
        self._report(page)
        self._check_surplus(index)
        if self.cancel is not None and self.cancel.is_set():
            raise CaptureCancelledError(f"capture of run {self.run_id} cancelled; resume it later.")

    def _report(self, page: JsonDict) -> None:
        pages = len(self.state.payload_files)
        logger.info(
            "capture.page_written",
            run_id=self.run_id,
            page_index=pages - 1,
            result_count=_entry_count(page),
            total_results=self.plan.total,
        )
        self.notify(self.progress_event("page", pages, self.entries_read))

    def _check_surplus(self, index: int) -> None:
        part = self.plan.parts[index]
        if len(self.seen[index]) > part.total:
            self.discard(
                f"{part.label}: {len(self.seen[index]):,} distinct records read, more than the "
                f"{part.total:,} the part reports."
            )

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
                f"Missing records by part -- {'; '.join(gaps)}. The pages read are kept; "
                "search again to read the incomplete parts in 5 more passes."
            )
        distinct = len(set().union(*self.seen))
        if distinct != self.plan.total:
            raise IncompleteSearchError(
                f"The parts hold {distinct:,} distinct records together, not the "
                f"{self.plan.total:,} the whole query reports, so the search is not sealed."
            )

    def paging_record(self, outcome: str, reason: str | None) -> dict[str, Any]:
        state = self.state
        body: dict[str, Any] = {
            "version": PAGING_RECORD_VERSION,
            "query": state.query,
            "view": "STANDARD",
            "total": self.plan.total,
            "beyond_measured_size": self.plan.total > MEASURED_SIZE,
            "outcome": outcome,
            "reason": reason,
            "parts": [
                {"query": p.query, "label": p.label, "total": p.total, "distinct": len(seen)}
                for p, seen in zip(self.plan.parts, self.seen, strict=True)
            ],
            "passes": [_pass_json(p) for p in state.pass_log],
            "repeated_entries": sum(p.repeated for p in state.pass_log),
            "refused": [r.model_dump() for r in state.refused],
            "entries_without_eid": [e.model_dump() for e in state.no_eid],
            "raw_files": [{"file": p.raw, "sha256": p.sha256} for p in state.pages],
        }
        return {**body, "digest": hashlib.sha256(_canonical(body)).hexdigest()}

    def write_paging_record(self, outcome: str, reason: str | None = None) -> None:
        guard_writable(self.run_dir)
        record = self.paging_record(outcome, reason)
        atomic_write_bytes(
            self.run_dir / PAGING_RECORD_FILENAME,
            json.dumps(record, indent=2, sort_keys=True).encode() + b"\n",
        )

    def record_stop(self, exc: PrismabibError) -> None:
        """Keep what a stop tells about the run: refused request, EID-less page, outcome."""
        if is_sealed(self.run_dir):
            return
        if isinstance(exc, EntryWithoutEidError):
            self.state.no_eid.append(
                NoEidPage(query=exc.query, start=exc.offset, entries=exc.entries)
            )
        elif isinstance(exc, AuthError | EntitlementError):
            self.state.refused.append(
                RefusedRequest(**self.last_request, error=type(exc).__name__, message=str(exc))
            )
        _save_cursor_state(self.run_dir, self.state)
        outcome = "discarded" if self.state.discarded else "stopped"
        if isinstance(exc, IncompleteSearchError):
            outcome = "incomplete"
        self.write_paging_record(outcome, self.state.discard_reason or str(exc))

    def seal(self, criteria_version: str) -> RunManifest:
        self.require_complete()
        self.drop_counts()
        self.write_paging_record(
            "sealed"
        )  # before the manifest: a crash between leaves it unsealed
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
        self.notify(self.progress_event("sealed", len(files), self.entries_read))
        return manifest


def read_paging_record(run_dir: Path) -> dict[str, Any]:
    """The paging record of a sealed STANDARD run, after its digest was checked.

    Raises:
        StoreError: If the file is missing, is not JSON, or its content does not match its digest.
    """
    path = run_dir / PAGING_RECORD_FILENAME
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        digest = record.pop("digest")
    except (OSError, ValueError, KeyError, AttributeError) as exc:
        raise StoreError(
            f"run {run_dir.name}: the paging record {path} is missing or unreadable ({exc}), so "
            "the part and pass counts of this STANDARD search cannot be reported."
        ) from exc
    if hashlib.sha256(_canonical(record)).hexdigest() != digest:
        raise StoreError(
            f"run {run_dir.name}: the paging record {path} does not match its digest, so it "
            "was changed after the search sealed and its counts are not reported."
        )
    return cast("dict[str, Any]", record)


def check_raw_pages(
    run_name: str, listed: list[dict[str, str]], read: Callable[[str], bytes]
) -> None:
    """Check each listed raw page's bytes (``read(file)``) against its recorded sha256.

    Raises:
        StoreError: If a page cannot be read or differs from its digest; names the run.
    """
    for item in listed:
        name = item["file"]
        try:
            digest = hashlib.sha256(read(name)).hexdigest()
        except OSError as exc:
            raise StoreError(
                f"run {run_name}: the raw page {name} listed in the paging record cannot be "
                f"read ({exc}), so the run is not loaded."
            ) from exc
        if digest != item["sha256"]:
            raise StoreError(
                f"run {run_name}: the raw page {name} does not match the sha256 in the paging "
                "record, so its bytes were altered after the search and the run is not loaded."
            )


def verify_raw_pages(run_dir: Path) -> None:
    """Check the ``raw-*.json`` files of a sealed STANDARD run against its paging record.

    Raises:
        StoreError: If the paging record is missing, unreadable or altered, or a raw file it lists
            is missing or differs from its digest. The message names the run.
    """
    record = read_paging_record(run_dir)
    check_raw_pages(run_dir.name, record["raw_files"], lambda name: (run_dir / name).read_bytes())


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


_COUNTING_UNFINISHED = (
    "Counting is unfinished, so no page was read and nothing was sealed. The counts so far are "
    "kept, and the search can resume: search again to continue counting."
)


def plan_needs(plan: SplitPlan) -> str:
    """The stop note for a call that counted everything and could not read its first page."""
    return (
        f"Counting is complete, but no page was read: the plan needs {requests_per_pass(plan):,} "
        "page requests for its first pass. The counts are kept, and the search can resume: "
        "search again, with a larger cap if one was set."
    )


def _open_run(
    project: Project, query: str, client: ScopusClient, budget: RequestBudget, **kwargs: Any
) -> _Reader:
    """The newest unfinished STANDARD run of this query, to resume; else a new, counted one.

    A new run's directory is made only once its first page can be requested, so a stop before
    that leaves counts (a file) and no run.
    """
    found = _find_resumable_run(
        project.raw_dir, query=query, view="STANDARD", endpoint=ScopusClient.SEARCH_ENDPOINT
    )
    if found is not None:
        state = _load_cursor_state(found / _CURSOR_FILENAME)
        return _Reader(
            found, state, client=client, budget=budget, kept=None, resumed=True, **kwargs
        )
    kept = KeptCounts(project.raw_dir, query)
    plan = counted_plan(query, client, budget, kept, unfinished=_COUNTING_UNFINISHED)
    try:
        if plan.parts:
            budget.check()
    except RequestCapReachedError as exc:
        raise budget.stopped(exc, plan_needs(plan)) from exc
    return _Reader.new(project, query, plan, client=client, budget=budget, kept=kept, **kwargs)


def capture_standard_search(
    project: Project,
    *,
    query: str | None = None,
    cancel: threading.Event | None = None,
    on_progress: Callable[[CaptureProgress], None] | None = None,
    on_plan: Callable[[SplitPlan], None] | None = None,
    settings: Settings | None = None,
    rate_limiter: RateLimiter | None = None,
    max_requests: int | None = None,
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
        max_requests: Stop this call before a request once this many HTTP responses (counting
            requests and retries included) were received; ``None`` sets no cap. A retried request
            can overshoot it by at most 4.

    Returns:
        The sealed run's manifest.

    Raises:
        SearchStoppedError: If ``max_requests`` or the weekly quota stopped the call; its message
            says what was kept. The search can resume.
        IncompleteSearchError: If a part, or the union of the parts, falls short of its total.
        ConfigError: On a refusal that needs no request, or a year holding over 5,000 records.
        ValidationError: If the parts of a parent do not add up to it, or a page has no EID.
        AuthError: On a 401, with the message that names the Search view setting.
        EntitlementError: On a 403, likewise.
        CaptureCancelledError: If ``cancel`` was set; the run is unsealed.
    """
    settings = settings or Settings()
    resolved = check_search_can_start(project, settings, query)
    tap, budget = _BodyTap(settings), RequestBudget(max_requests)
    with (
        httpx.Client(timeout=30.0, event_hooks={"response": [budget, tap]}) as http,
        ScopusClient(
            settings, http_client=http, rate_limiter=rate_limiter or RateLimiter()
        ) as client,
    ):
        reader = _open_run(
            project,
            resolved,
            client,
            budget,
            tap=tap,
            notify=on_progress or (lambda _p: None),
            cancel=cancel,
        )
        return reader.run(project.criteria.version, on_plan or (lambda _p: None))


__all__ = [
    "PAGING_RECORD_FILENAME",
    "IncompleteSearchError",
    "RunDiscardedError",
    "capture_standard_search",
    "read_paging_record",
    "standard_summary",
    "verify_raw_pages",
]
