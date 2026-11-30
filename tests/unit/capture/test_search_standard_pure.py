"""#496-#499 STANDARD search seams as pure logic: fakes for the client, the writes and the clock.

The scenarios run against real files in ``tests/integration/capture``; these keep the unit tier
(which the prepush complexity gate reads) covering each function.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from prismabib.capture import search_counts, search_plan, search_standard
from prismabib.capture.openalex import ApiKeyInBodyError
from prismabib.capture.paging import Part, SplitPlan
from prismabib.capture.search_cap import RequestBudget, SearchStoppedError
from prismabib.capture.search_counts import KeptCounts
from prismabib.capture.search_standard import (
    IncompleteSearchError,
    RunDiscardedError,
    _BodyTap,
    _open_run,
    _Reader,
    capture_standard_search,
)
from prismabib.capture.writer import PartProgress, StoredPart, _CursorState
from prismabib.config import Settings
from prismabib.errors import (
    AuthError,
    CaptureCancelledError,
    QuotaExceededError,
    ValidationError,
)
from prismabib.project import Project
from prismabib.sources.scopus import ScopusClient, _is_quota_exhausted

pytestmark = pytest.mark.unit

_KEY = "pure-search-scopus-key-90c4e7a1"  # pragma: allowlist secret
_TOKEN = "pure search/token+7"  # pragma: allowlist secret
_SETTINGS = Settings(_env_file=None, scopus_api_key=_KEY, scopus_insttoken=_TOKEN)  # type: ignore[arg-type]
_RUN = Path("run")


def _state(*totals: int) -> _CursorState:
    return _CursorState(
        query="Q",
        view="STANDARD",
        endpoint=ScopusClient.SEARCH_ENDPOINT,
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        total_results=sum(totals),
        parts=[StoredPart(query=f"Q{i}", total=t, label=f"part {i}") for i, t in enumerate(totals)],
        progress=[PartProgress() for _ in totals],
    )


def _page(total: int, eids: list[str]) -> dict[str, Any]:
    entries = [{"eid": e} for e in eids]
    return {"search-results": {"opensearch:totalResults": str(total), "entry": entries}}


class _Client:
    def __init__(self, pages: list[dict[str, Any]]) -> None:
        self.pages, self.asked = pages, []

    def search_page(self, query: str, offset: int, sort: str | None) -> dict[str, Any]:
        self.asked.append((query, offset, sort))
        return self.pages.pop(0)

    def count_total(self, query: str) -> int:
        self.asked.append((query, None, None))
        return self.pages.pop(0)  # type: ignore[return-value]


@pytest.fixture
def writes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replace the file writes of the STANDARD module; each is listed by what it wrote."""
    done: list[str] = []
    monkeypatch.setattr(search_standard, "guard_writable", lambda _run_dir: None)
    monkeypatch.setattr(search_standard, "atomic_write_bytes", lambda p, _d: done.append(p.name))
    monkeypatch.setattr(search_standard, "_write_page", lambda _r, name, _page: done.append(name))
    monkeypatch.setattr(search_standard, "_save_cursor_state", lambda _r, _s: done.append("cursor"))
    return done


def _reader(
    state: _CursorState,
    client: Any = None,
    *,
    cancel: threading.Event | None = None,
    kept: KeptCounts | None = None,
    resumed: bool = False,
    cap: int | None = None,
) -> tuple[_Reader, list[Any]]:
    events: list[Any] = []
    tap = SimpleNamespace(body=b'{"raw":true}')
    reader = _Reader(
        _RUN,
        state,
        client=cast("ScopusClient", client),
        tap=cast("_BodyTap", tap),
        notify=events.append,
        cancel=cancel,
        budget=RequestBudget(cap),
        kept=kept,
        resumed=resumed,
    )
    return reader, events


# -- the body tap and the quota test ---------------------------------------------------------------


def _ok(body: bytes) -> httpx.Response:
    return httpx.Response(200, content=body)


def test_body_tap__keeps_the_last_good_body__and_refuses_one_holding_a_key_form() -> None:
    tap = _BodyTap(_SETTINGS)

    tap(httpx.Response(500, content=b"ignored"))
    assert tap.body == b""
    tap(_ok(b'{"a":1}'))
    assert tap.body == b'{"a":1}'
    for leaked in (_KEY, "pure+search%2Ftoken%2B7", _TOKEN):
        with pytest.raises(ApiKeyInBodyError):
            tap(_ok(f'{{"t":"{leaked}"}}'.encode()))
    assert tap.body == b'{"a":1}'


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({}, False),
        ({"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "x"}, False),
        ({"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "4102444800"}, True),
        ({"X-RateLimit-Remaining": "5", "X-RateLimit-Reset": "4102444800"}, False),
    ],
)
def test_is_quota_exhausted__only_a_spent_and_far_reset_429_is_the_weekly_quota(
    headers: dict[str, str], expected: bool
) -> None:
    assert _is_quota_exhausted(headers) is expected


def test_search_page__an_offset_out_of_range__is_refused_before_a_request() -> None:
    client = ScopusClient.__new__(ScopusClient)
    with pytest.raises(ValidationError, match="no request sent"):
        client.search_page("q", ScopusClient.MAX_START_PLUS_COUNT, None)


def test_search_page__sends_the_offset_and_the_sort_and_names_the_view_on_a_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = ScopusClient.__new__(ScopusClient)
    seen: list[dict[str, str]] = []
    monkeypatch.setattr(
        ScopusClient, "_uncached", lambda _s, params: seen.append(params) or ({"p": 1}, None)
    )

    assert client.search_page("q", 25, "+orig-load-date") == {"p": 1}
    client.search_page("q", 0, None)

    assert seen[0]["sort"] == "+orig-load-date" and seen[0]["start"] == "25"
    assert "sort" not in seen[1] and seen[1]["view"] == "STANDARD"

    def refuse(_s: Any, _params: Any) -> Any:
        raise AuthError("401")

    monkeypatch.setattr(ScopusClient, "_uncached", refuse)
    with pytest.raises(AuthError, match="Search view"):
        client.search_page("q", 0, None)


# -- the reader --------------------------------------------------------------------------------------


def test_reader_fetch__a_page_total_that_differs_from_the_stored_one__discards_the_run(
    writes: list[str],
) -> None:
    state = _state(30)
    reader, _ = _reader(state, _Client([_page(30, ["a"]), _page(31, ["b"])]))

    assert reader.fetch("Q0", 0, None)["search-results"]["opensearch:totalResults"] == "30"
    with pytest.raises(RunDiscardedError, match="reports 31"):
        reader.fetch("Q0", 25, None)

    assert state.discarded and "cursor" in writes


def test_reader_recount__a_changed_total__discards_and_the_phase_returns_to_read(
    writes: list[str],
) -> None:
    reader, _ = _reader(_state(30), _Client([30, 30]))
    reader.recount()
    assert reader.phase == "read"

    reader, _ = _reader(_state(30), _Client([30, 29]))
    with pytest.raises(RunDiscardedError, match="now reports 29"):
        reader.recount()


def test_reader_require_complete__each_part_and_then_the_union_must_match() -> None:
    reader, _ = _reader(_state(2, 1))
    reader.seen = [{"a", "b"}, {"c"}]
    reader.require_complete()

    reader.seen = [{"a"}, {"c"}]
    with pytest.raises(IncompleteSearchError, match="part 0: 1 of 2"):
        reader.require_complete()

    reader.seen = [{"a", "b"}, {"b"}]  # right sizes, but the parts overlap
    with pytest.raises(IncompleteSearchError, match="2 distinct records together"):
        reader.require_complete()


def test_reader_paging_record__lists_parts_passes_and_a_digest_of_its_body() -> None:
    state = _state(2)
    reader, _ = _reader(state)
    reader.seen = [{"a", "b"}]

    record = reader.paging_record("sealed", None)
    again = reader.paging_record("sealed", None)

    assert record["parts"] == [{"query": "Q0", "label": "part 0", "total": 2, "distinct": 2}]
    assert (record["outcome"], record["repeated_entries"], record["raw_files"]) == ("sealed", 0, [])
    assert record["digest"] == again["digest"] and len(record["digest"]) == 64


def test_reader_record_stop__keeps_what_the_stop_tells_and_writes_the_record(
    monkeypatch: pytest.MonkeyPatch, writes: list[str]
) -> None:
    from prismabib.capture.paging import EntryWithoutEidError

    state = _state(2)
    reader, _ = _reader(state)
    reader.last_request = {"query": "Q0", "start": 0, "sort": None}
    recorded: list[tuple[str, str | None]] = []
    monkeypatch.setattr(reader, "write_paging_record", lambda o, r=None: recorded.append((o, r)))
    monkeypatch.setattr(search_standard, "is_sealed", lambda _d: False)

    reader.record_stop(AuthError("denied"))
    reader.record_stop(EntryWithoutEidError("no eid", query="Q0", offset=25, entries=3))
    reader.record_stop(IncompleteSearchError("short"))

    assert [r.error for r in state.refused] == ["AuthError"]
    assert [(e.start, e.entries) for e in state.no_eid] == [(25, 3)]
    assert [o for o, _ in recorded] == ["stopped", "stopped", "incomplete"]
    monkeypatch.setattr(search_standard, "is_sealed", lambda _d: True)
    reader.record_stop(AuthError("again"))
    assert len(recorded) == 3  # a sealed run is never written to


def test_reader_keep__stores_the_raw_body_and_the_page_and_advances_the_part(
    writes: list[str],
) -> None:
    state = _state(2)
    reader, events = _reader(state)

    reader._keep(0, 1, 0, _page(2, ["e1", "e2"]))  # pyright: ignore[reportPrivateUsage]

    assert writes[:2] == ["raw-00-pass1-00000.json", "page-0000.jsonl"]
    assert state.payload_files == ["page-0000.jsonl"] and state.pages[0].part == 0
    assert state.progress[0] == PartProgress(passes_done=0, next_offset=25, pass_entries=2)
    assert reader.entries_read == 2 and events[-1].event == "page"


def test_reader_keep__a_surplus_discards_and_a_set_cancel_stops_after_the_page(
    writes: list[str],
) -> None:
    state = _state(1)
    reader, _ = _reader(state)
    reader.seen = [{"a", "b"}]
    with pytest.raises(RunDiscardedError, match="more than the 1"):
        reader._keep(0, 1, 0, _page(1, ["a", "b"]))  # pyright: ignore[reportPrivateUsage]

    stop = threading.Event()
    stop.set()
    reader, _ = _reader(_state(5), cancel=stop)
    with pytest.raises(CaptureCancelledError):
        reader._keep(0, 1, 0, _page(5, ["a"]))  # pyright: ignore[reportPrivateUsage]


def test_reader_run__recounts_only_a_resumed_run_and_turns_a_stop_into_its_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    steps: list[str] = []
    reader, _ = _reader(_state(2), resumed=True)
    for name in ("require_cap_for_recount", "recount", "read_all"):
        monkeypatch.setattr(reader, name, lambda _n=name: steps.append(_n))
    monkeypatch.setattr(reader, "seal", lambda _v: steps.append("seal") or "manifest")
    monkeypatch.setattr(reader, "record_stop", lambda exc: steps.append(f"stop:{exc}"))

    assert reader.run("1.0.0", lambda plan: steps.append("plan")) == "manifest"
    assert steps == ["require_cap_for_recount", "recount", "plan", "read_all", "seal"]

    def quota() -> None:
        raise QuotaExceededError("weekly")

    monkeypatch.setattr(reader, "read_all", quota)
    steps.clear()
    with pytest.raises(SearchStoppedError, match="weekly Scopus quota"):
        reader.run("1.0.0", lambda plan: None)
    assert steps[-1] == "stop:weekly"

    def invalid() -> None:
        raise ValidationError("bad")

    monkeypatch.setattr(reader, "read_all", invalid)
    with pytest.raises(ValidationError, match="bad"):
        reader.run("1.0.0", lambda plan: None)


def test_open_run__resumes_the_newest_unfinished_run_else_counts_and_starts_a_new_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = cast("Project", SimpleNamespace(raw_dir=Path("raw")))
    common: dict[str, Any] = {"tap": object(), "notify": print, "cancel": None}
    budget = RequestBudget(None)
    monkeypatch.setattr(search_standard, "_find_resumable_run", lambda *a, **k: Path("raw/old"))
    monkeypatch.setattr(search_standard, "_load_cursor_state", lambda _p: _state(2))

    resumed = _open_run(project, "Q", cast("ScopusClient", None), budget, **common)

    assert resumed.resumed is True and resumed.run_dir == Path("raw/old")

    plan = SplitPlan(2, (Part("Q0", 2, "all years"),))
    monkeypatch.setattr(search_standard, "_find_resumable_run", lambda *a, **k: None)
    monkeypatch.setattr(search_standard, "KeptCounts", lambda *a, **k: "kept")
    monkeypatch.setattr(search_standard, "counted_plan", lambda *a, **k: plan)
    monkeypatch.setattr(_Reader, "new", classmethod(lambda cls, p, q, pl, **kw: ("new", pl)))

    assert _open_run(project, "Q", cast("ScopusClient", None), budget, **common) == ("new", plan)

    budget = RequestBudget(0)  # a cap that cannot read one page stops before the run exists
    with pytest.raises(SearchStoppedError, match="no page was read"):
        _open_run(project, "Q", cast("ScopusClient", None), budget, **common)


def test_capture_standard_search__checks_once_then_runs_the_reader_it_opened(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran: list[str] = []
    reader = SimpleNamespace(run=lambda version, on_plan: ran.append(version) or "manifest")
    project = cast("Project", SimpleNamespace(criteria=SimpleNamespace(version="2.0.0")))
    monkeypatch.setattr(search_standard, "check_search_can_start", lambda p, s, q: "resolved")
    monkeypatch.setattr(search_standard, "_open_run", lambda *a, **k: reader)

    assert capture_standard_search(project, settings=_SETTINGS, max_requests=3) == "manifest"
    assert ran == ["2.0.0"]


# -- the plan text and the kept counts ---------------------------------------------------------------


def test_format_plan__totals_parts_and_the_dry_run_closing_lines() -> None:
    plan = SplitPlan(7_000, (Part("a", 3_000, "PUBYEAR = 2001"), Part("b", 4_000, "2002..2003")))

    lines = search_plan.format_plan(plan)
    dry = search_plan.format_plan(plan, 12)

    assert "beyond the measured size" in lines[0] and lines[1] == "Parts: 2"
    assert "120 requests" in lines[2] and "Requests per pass: 280" in lines[4]
    assert dry[-2:] == ["Counting requests sent: 12", "Dry run: nothing was written."]
    assert "beyond" not in search_plan.format_plan(SplitPlan(5, (Part("a", 5, "x"),)))[0]


def _kept(totals: dict[str, int], *, writable: bool = True) -> KeptCounts:
    kept = KeptCounts.__new__(KeptCounts)
    kept.query, kept.writable, kept.totals = "WHOLE", writable, dict(totals)
    return kept


def test_kept_counts__a_kept_range_is_reused_and_a_changed_whole_total_drops_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    saved: list[dict[str, int]] = []
    monkeypatch.setattr(KeptCounts, "_save", lambda self: saved.append(dict(self.totals)))
    monkeypatch.setattr(KeptCounts, "remove", lambda self: self.totals.clear())
    kept = _kept({"WHOLE": 10, "R1": 4})
    live = {"WHOLE": 10, "R1": 99, "R2": 6}

    assert kept.count("R1", live.__getitem__) == 4  # kept: no live count
    assert kept.count("R2", live.__getitem__) == 6 and saved[-1]["R2"] == 6
    assert kept.count("WHOLE", live.__getitem__) == 10 and "R1" in kept.totals
    live["WHOLE"] = 11
    assert kept.count("WHOLE", live.__getitem__) == 11 and kept.totals == {"WHOLE": 11}


def test_search_counts_module__is_the_one_the_standard_search_uses() -> None:
    assert search_standard.KeptCounts is search_counts.KeptCounts
