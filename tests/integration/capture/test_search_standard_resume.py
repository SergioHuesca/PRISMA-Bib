"""#498: a STANDARD search resumes an unfinished run, or discards one whose data cannot be trusted.

Synthetic records; the fake service at the HTTP boundary changes totals, interrupts and refuses.
"""

from __future__ import annotations

import json
import threading
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
import respx

from prismabib.capture.layout import is_sealed
from prismabib.capture.manifest import RunManifest
from prismabib.capture.paging import EntryWithoutEidError
from prismabib.capture.search_standard import (
    PAGING_RECORD_FILENAME,
    IncompleteSearchError,
    RunDiscardedError,
    capture_standard_search,
)
from prismabib.config import Settings
from prismabib.errors import CaptureCancelledError, EntitlementError
from prismabib.project import Project
from prismabib.sources.cache import HttpCache
from prismabib.sources.ratelimit import RateLimiter
from prismabib.sources.scopus import ScopusClient
from tests.paging_service import FakeScopus, eid

pytestmark = pytest.mark.integration

_URL = ScopusClient.SEARCH_ENDPOINT
_QUERY = 'TITLE-ABS-KEY("carbon")'
_PART = f"({_QUERY})"
_ONE_PART = {2020: 60}  # three pages of 25, 25 and 10


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)


def _project(tmp_path: Path) -> Project:
    return Project.init(
        "demo",
        title="Demo",
        root=tmp_path,
        source_mode="scopus+openalex",
        actor="tester",
        search_view="STANDARD",
    )


def _run(project: Project, cancel: threading.Event | None = None) -> RunManifest:
    return capture_standard_search(
        project,
        query=_QUERY,
        settings=Settings(scopus_api_key="test-scopus-key", openalex_api_key="test-openalex-key"),
        rate_limiter=RateLimiter(rate=10_000.0),
        cancel=cancel,
    )


def _dirs(project: Project) -> list[Path]:
    return sorted(p for p in project.raw_dir.iterdir() if p.is_dir())


def _state(run_dir: Path) -> dict[str, Any]:
    return json.loads((run_dir / "cursor.json").read_text(encoding="utf-8"))


def _record(run_dir: Path) -> dict[str, Any]:
    return json.loads((run_dir / PAGING_RECORD_FILENAME).read_text(encoding="utf-8"))


def _cancel_after(service: FakeScopus, pages: int) -> threading.Event:
    """An event the service sets while it answers page ``pages``; the capture stops after it."""
    cancel = threading.Event()
    service.on_page = lambda _r: cancel.set() if len(service.pages) == pages else None
    return cancel


def test_search__interrupted_mid_pass__resumes_it_and_repeats_no_read(tmp_path: Path) -> None:
    project = _project(tmp_path)
    service = FakeScopus(dict(_ONE_PART))
    with respx.mock:
        service.install(_URL)
        with pytest.raises(CaptureCancelledError):
            _run(project, _cancel_after(service, 2))
        (run_dir,) = _dirs(project)
        assert not is_sealed(run_dir)
        before = len(service.requests)
        manifest = _run(project)
    assert _dirs(project) == [run_dir]  # the same run, not a new one
    assert manifest.run_id == run_dir.name and manifest.pages_fetched == 3
    reads = Counter((r.query, r.start, r.sort) for r in service.pages)
    assert set(reads.values()) == {1}  # no page was read twice across the two calls
    assert [r.start for r in service.pages] == [0, 25, 50]
    # the recount of the whole query and of every part comes before any page of the resumed call
    assert [r.start for r in service.requests[before:]][:2] == [None, None]
    assert [r.query for r in service.requests[before:][:2]] == [_QUERY, _PART]


def test_search__a_changed_total_in_the_recount__discards_the_run_and_keeps_its_pages(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    service = FakeScopus(dict(_ONE_PART))
    with respx.mock:
        service.install(_URL)
        with pytest.raises(CaptureCancelledError):
            _run(project, _cancel_after(service, 1))
        (first,) = _dirs(project)
        service.per_year[2020] = 61
        pages_before = len(service.pages)
        with pytest.raises(RunDiscardedError, match="61"):
            _run(project)
        assert len(service.pages) == pages_before  # the recount stopped it before any page
        assert _state(first)["discarded"] is True
        assert "61" in _state(first)["discard_reason"]
        assert (first / "page-0000.jsonl").is_file()  # nothing is deleted
        manifest = _run(project)  # the next call starts a new run
    assert manifest.run_id != first.name and manifest.total_results == 61
    assert not is_sealed(first)


def test_search__a_changed_total_on_the_whole_query_alone__discards_the_run(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    service = FakeScopus(dict(_ONE_PART))
    with respx.mock:
        service.install(_URL)
        with pytest.raises(CaptureCancelledError):
            _run(project, _cancel_after(service, 1))
        (run_dir,) = _dirs(project)
        service.lies = {_QUERY: 61}  # only the whole query's count changes; the part still says 60
        pages_before = len(service.pages)
        with pytest.raises(RunDiscardedError, match="61"):
            _run(project)
        assert len(service.pages) == pages_before  # the recount stopped it before any page
    assert _state(run_dir)["discarded"] is True
    assert _QUERY in _state(run_dir)["discard_reason"]


def test_search__a_changed_total_on_a_page__discards_the_run(tmp_path: Path) -> None:
    project = _project(tmp_path)
    service = FakeScopus(dict(_ONE_PART))
    with respx.mock:
        service.install(_URL)
        with pytest.raises(CaptureCancelledError):
            _run(project, _cancel_after(service, 1))
        (run_dir,) = _dirs(project)
        service.page_total_shift = 1  # a count still says 60; the page now says 61
        with pytest.raises(RunDiscardedError, match="61"):
            _run(project)
    assert _state(run_dir)["discarded"] is True
    assert len(service.pages) == 2  # one page before, the one that disagreed after
    assert _record(run_dir)["outcome"] == "discarded"


def test_search__more_distinct_records_than_the_total__discards_the_run(tmp_path: Path) -> None:
    project = _project(tmp_path)
    service = FakeScopus(dict(_ONE_PART), extra=[eid(1999, 1)])  # served, never counted
    with respx.mock:
        service.install(_URL)
        with pytest.raises(RunDiscardedError, match="more"):
            _run(project)
    (run_dir,) = _dirs(project)
    assert _state(run_dir)["discarded"] is True
    assert (run_dir / "page-0002.jsonl").is_file()  # its pages stay on disk
    assert not is_sealed(run_dir)


def test_search__a_page_with_an_entry_without_eid__is_not_added_and_is_asked_again(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    service = FakeScopus(dict(_ONE_PART))
    service.no_eid = [eid(2020, 30)]
    with respx.mock:
        service.install(_URL)
        with pytest.raises(EntryWithoutEidError):
            _run(project)
        (run_dir,) = _dirs(project)
        assert not (run_dir / "page-0001.jsonl").exists()  # the page was not added
        service.no_eid = []
        manifest = _run(project)
    assert manifest.run_id == run_dir.name and manifest.pages_fetched == 3
    assert [r.start for r in service.pages] == [0, 25, 25, 50]  # that page, requested again
    assert _record(run_dir)["entries_without_eid"] == [{"query": _PART, "start": 25, "entries": 25}]


def test_search__a_refused_request__is_recorded_and_the_run_resumes(tmp_path: Path) -> None:
    project = _project(tmp_path)
    service = FakeScopus(dict(_ONE_PART), status=403, refuse_after_pages=1)
    with respx.mock:
        service.install(_URL)
        with pytest.raises(EntitlementError):
            _run(project)
        (run_dir,) = _dirs(project)
        assert _record(run_dir)["outcome"] == "stopped"
        service.status = None
        manifest = _run(project)
    (refusal,) = _record(run_dir)["refused"]
    assert (refusal["query"], refusal["start"], refusal["error"]) == (
        _PART,
        25,
        "EntitlementError",
    )
    assert manifest.run_id == run_dir.name and _record(run_dir)["outcome"] == "sealed"


def test_search__each_call_gives_a_part_five_more_passes(tmp_path: Path) -> None:
    project = _project(tmp_path)
    service = FakeScopus(dict(_ONE_PART), drop=[eid(2020, 3)])  # lost in every order
    with respx.mock:
        service.install(_URL)
        for _ in range(2):
            with pytest.raises(IncompleteSearchError):
                _run(project)
    (run_dir,) = _dirs(project)
    assert [p["pass"] for p in _record(run_dir)["passes"]] == list(range(1, 11))
    assert len(service.pages) == 2 * 5 * 3


def test_search__finishing_a_cut_pass__is_not_one_of_the_five(tmp_path: Path) -> None:
    project = _project(tmp_path)
    service = FakeScopus(dict(_ONE_PART), drop=[eid(2020, 3)])
    with respx.mock:
        service.install(_URL)
        with pytest.raises(CaptureCancelledError):
            _run(project, _cancel_after(service, 8))  # pass 3 is cut after its second page
        with pytest.raises(IncompleteSearchError):
            _run(project)
    (run_dir,) = _dirs(project)
    assert [p["pass"] for p in _record(run_dir)["passes"]] == list(range(1, 9))  # 3, then 5 more
    resumed = service.pages[8:]
    assert [(r.start, r.sort) for r in resumed[:1]] == [(50, None)]  # pass 3: same order, offset
    assert len(resumed) == 1 + 5 * 3


def test_search__a_cut_pass_resumed__records_the_whole_pass_not_the_resumed_part(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    service = FakeScopus(dict(_ONE_PART), drop=[eid(2020, 3)])  # 59 reachable in every order
    with respx.mock:
        service.install(_URL)
        with pytest.raises(CaptureCancelledError):
            _run(project, _cancel_after(service, 5))  # pass 2 is cut after its second page
        with pytest.raises(IncompleteSearchError):
            _run(project)
    (run_dir,) = _dirs(project)
    record = _record(run_dir)
    pass_two = next(p for p in record["passes"] if p["pass"] == 2)
    assert (pass_two["entries_read"], pass_two["new"], pass_two["repeated"]) == (59, 0, 59)
    assert record["repeated_entries"] == 59 * 6  # passes 2 to 7 repeat everything pass 1 found


def test_search__stopped_on_the_page_that_completes_a_part__resume_still_records_that_pass(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    service = FakeScopus(dict(_ONE_PART), lose={None: [eid(2020, 3)]})  # only pass 2 finds it
    with respx.mock:
        service.install(_URL)
        with pytest.raises(CaptureCancelledError):
            _run(project, _cancel_after(service, 4))  # pass 2's first page holds the missing record
        (run_dir,) = _dirs(project)
        pages_before = len(service.pages)
        manifest = _run(project)
        assert len(service.pages) == pages_before  # nothing left to read
    record = _record(run_dir)
    assert [p["pass"] for p in record["passes"]] == [1, 2]
    pass_two = record["passes"][1]
    assert (pass_two["entries_read"], pass_two["new"], pass_two["repeated"]) == (25, 1, 24)
    assert record["repeated_entries"] == 24
    assert manifest.run_id == run_dir.name and is_sealed(run_dir)


def test_search__resume__never_takes_a_response_from_the_http_cache(tmp_path: Path) -> None:
    project = _project(tmp_path)
    service = FakeScopus(dict(_ONE_PART))
    with respx.mock:
        service.install(_URL)
        with pytest.raises(CaptureCancelledError):
            _run(project, _cancel_after(service, 1))
        (run_dir,) = _dirs(project)
        poison = json.dumps({"search-results": {"entry": [{"eid": "POISON"}]}}).encode()
        for cache_dir in (run_dir / "_http", project.raw_dir / "_cache"):
            for request in service.requests:
                HttpCache(cache_dir).store(_URL, request.params, poison)
        before = len(service.requests)
        manifest = _run(project)
    assert len(service.requests) - before == 2 + 2  # two counts, two pages: all went out
    pages = "".join((run_dir / name).read_text(encoding="utf-8") for name in manifest.payload_files)
    assert "POISON" not in pages and manifest.total_results == 60
