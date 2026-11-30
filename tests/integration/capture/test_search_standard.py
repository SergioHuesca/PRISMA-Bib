"""#496: a STANDARD search is read once by offset and sealed only when it reaches the API's total.

All records are synthetic. The service is a fake at the HTTP boundary that counts every request.
"""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path

import pytest
import respx

from prismabib.capture.enrich import _sealed_search_run_dirs
from prismabib.capture.layout import RUN_MANIFEST_FILENAME
from prismabib.capture.manifest import RunManifest
from prismabib.capture.progress import CaptureProgress
from prismabib.capture.search_run import run_search
from prismabib.capture.search_standard import (
    PAGING_RECORD_FILENAME,
    IncompleteSearchError,
    capture_standard_search,
)
from prismabib.config import Settings
from prismabib.errors import (
    AuthError,
    CaptureCancelledError,
    EntitlementError,
    ValidationError,
)
from prismabib.project import Project
from prismabib.sources.ratelimit import RateLimiter
from prismabib.sources.scopus import ScopusClient
from prismabib.store.load import _sealed_run_dirs
from tests.paging_service import FakeScopus, eid

pytestmark = pytest.mark.integration

_URL = ScopusClient.SEARCH_ENDPOINT
_SCOPUS = "sentinel-scopus-key"
_OPENALEX = "sentinel-openalex-key"
_QUERY = 'TITLE-ABS-KEY("carbon")'
_SPREAD = dict.fromkeys(range(1990, 2025), 120)  # 4,200 records, 35 years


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


def _run(project: Project, **kwargs: object) -> RunManifest:
    settings = Settings(scopus_api_key=_SCOPUS, openalex_api_key=_OPENALEX)
    return capture_standard_search(
        project,
        query=_QUERY,
        settings=settings,
        rate_limiter=RateLimiter(rate=10_000.0),
        **kwargs,  # type: ignore[arg-type]
    )


def _run_dirs(project: Project) -> list[Path]:
    return [p for p in project.raw_dir.iterdir() if p.is_dir()] if project.raw_dir.is_dir() else []


def _tree(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_search__reads_each_part_once_and_seals_at_the_unsplit_total(tmp_path: Path) -> None:
    project = _project(tmp_path)
    service = FakeScopus(_SPREAD)
    with respx.mock:
        service.install(_URL)
        manifest = _run(project)
    assert (manifest.view, manifest.total_results) == ("STANDARD", 4200)
    run_dir = project.raw_dir / manifest.run_id
    assert (run_dir / RUN_MANIFEST_FILENAME).is_file()
    assert manifest.pages_fetched == len(manifest.payload_files) == len(service.pages)
    entries = [
        json.loads(line)["eid"]
        for name in manifest.payload_files
        for line in (run_dir / name).read_text(encoding="utf-8").splitlines()
    ]
    assert len(entries) == len(set(entries)) == 4200
    for request in service.requests:
        assert request.view == "STANDARD"
        assert "cursor" not in request.params
        assert request.count <= 25
        assert (request.start or 0) + request.count <= 5000
    assert {r.sort for r in service.pages} == {None}  # the first pass uses the default order
    assert not (run_dir / "cursor.json").exists()
    assert _sealed_run_dirs(project.raw_dir) == [run_dir]


def test_search__stores_the_split_before_the_first_page_and_prints_the_plan_first(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    service = FakeScopus(_SPREAD)
    events: list[str] = []
    stored: list[dict[str, object]] = []

    def at_first_page() -> None:
        (run_dir,) = _run_dirs(project)
        stored.append(json.loads((run_dir / "cursor.json").read_text(encoding="utf-8")))
        events.append("first page requested")

    service.before_first_page = at_first_page
    with respx.mock:
        service.install(_URL)
        _run(project, on_plan=lambda plan: events.append(f"plan {plan.total}"))
    assert events == ["plan 4200", "first page requested"]
    assert stored[0]["total_results"] == 4200
    parts = stored[0]["parts"]
    assert sum(p["total"] for p in parts) == 4200  # type: ignore[index, union-attr]
    assert all(p["query"].startswith(f"({_QUERY})") for p in parts)  # type: ignore[index, union-attr]


def test_search__keeps_every_page_exactly_as_received_and_lists_its_digest(tmp_path: Path) -> None:
    project = _project(tmp_path)
    service = FakeScopus(_SPREAD)
    with respx.mock:
        service.install(_URL)
        manifest = _run(project)
    run_dir = project.raw_dir / manifest.run_id
    record = json.loads((run_dir / PAGING_RECORD_FILENAME).read_text(encoding="utf-8"))
    listed = {item["file"]: item["sha256"] for item in record["raw_files"]}
    assert len(listed) == len(service.bodies)
    kept = [(run_dir / name).read_bytes() for name in listed]
    assert kept == service.bodies  # byte for byte, in request order
    assert list(listed.values()) == [hashlib.sha256(b).hexdigest() for b in service.bodies]
    assert set(manifest.payload_files).isdisjoint(listed)  # not part of the payload digest


def test_search__paging_record_is_written_before_the_seal_with_a_digest(tmp_path: Path) -> None:
    project = _project(tmp_path)
    with respx.mock:
        FakeScopus(_SPREAD).install(_URL)
        manifest = _run(project)
    run_dir = project.raw_dir / manifest.run_id
    record = json.loads((run_dir / PAGING_RECORD_FILENAME).read_text(encoding="utf-8"))
    digest = record.pop("digest")
    canonical = json.dumps(record, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    assert digest == hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    assert record["total"] == 4200
    assert record["beyond_measured_size"] is False
    assert record["repeated_entries"] == 0
    assert [p["pass"] for p in record["passes"]] == [1] * sum(
        p["total"] > 0 for p in record["parts"]
    )
    assert all(p["distinct"] == p["total"] for p in record["parts"])
    assert (run_dir / PAGING_RECORD_FILENAME).stat().st_mtime_ns <= (
        run_dir / RUN_MANIFEST_FILENAME
    ).stat().st_mtime_ns
    assert set(RunManifest.model_fields) == {  # the frozen manifest has no new field
        "run_id", "started_at", "finished_at", "endpoint", "query", "view", "total_results",
        "pages_fetched", "payload_files", "payload_sha256", "client_version", "criteria_version",
    }  # fmt: skip


def test_search__a_record_the_service_loses__is_not_sealed_and_no_reader_takes_it(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    service = FakeScopus(_SPREAD, drop={eid(2000, 3)})
    with respx.mock:
        service.install(_URL)
        with pytest.raises(IncompleteSearchError, match="1 of 960"):
            _run(project)
    (run_dir,) = _run_dirs(project)
    assert not (run_dir / RUN_MANIFEST_FILENAME).exists()
    record = json.loads((run_dir / PAGING_RECORD_FILENAME).read_text(encoding="utf-8"))
    assert record["outcome"] == "incomplete"  # #498: the outcome is recorded in an unsealed run
    assert list(run_dir.glob("page-*.jsonl"))  # the work is kept
    assert _sealed_run_dirs(project.raw_dir) == []
    assert _sealed_search_run_dirs(project.raw_dir) == []


def test_search__total_zero__seals_with_no_records_and_reads_nothing(tmp_path: Path) -> None:
    project = _project(tmp_path)
    service = FakeScopus({})
    with respx.mock:
        service.install(_URL)
        manifest = _run(project)
    assert (manifest.total_results, manifest.pages_fetched, manifest.payload_files) == (0, 0, [])
    assert manifest.payload_sha256 == hashlib.sha256(b"").hexdigest()
    assert service.pages == []
    assert len(service.requests) == 1  # the count of the unsplit query


def test_search__a_part_of_zero_records__is_not_read(tmp_path: Path) -> None:
    project = _project(tmp_path)
    service = FakeScopus({1990: 700, 2000: 700, 2020: 700})  # most year ranges are empty
    with respx.mock:
        service.install(_URL)
        manifest = _run(project)
    assert manifest.total_results == 2100
    assert all(service.eids(r.query) for r in service.pages)


@pytest.mark.parametrize(("status", "error"), [(401, AuthError), (403, EntitlementError)])
def test_search__refused_key__names_the_setting_and_seals_nothing(
    tmp_path: Path, status: int, error: type[Exception]
) -> None:
    project = _project(tmp_path)
    service = FakeScopus(_SPREAD, status=status)
    with respx.mock:
        service.install(_URL)
        with pytest.raises(error, match="Search view setting"):
            _run(project)
    assert [(r.view, r.start) for r in service.requests] == [("STANDARD", None)]
    assert _run_dirs(project) == []


def test_search__parts_that_do_not_add_up__stop_unsealed_and_name_the_parent(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    service = FakeScopus(_SPREAD)
    real = service.eids
    service.eids = lambda q: real(q) + (["2-s2.0-x"] if q == _QUERY else [])  # type: ignore[method-assign]
    with respx.mock:
        service.install(_URL)
        with pytest.raises(ValidationError, match="TITLE-ABS-KEY"):
            _run(project)
    assert service.pages == []
    assert _sealed_run_dirs(project.raw_dir) == []


def test_search__above_6602_records__is_allowed_and_marked_in_the_record(tmp_path: Path) -> None:
    project = _project(tmp_path)
    with respx.mock:
        FakeScopus(dict.fromkeys(range(1990, 2025), 200)).install(_URL)  # 7,000 records
        manifest = _run(project)
    record = json.loads(
        (project.raw_dir / manifest.run_id / PAGING_RECORD_FILENAME).read_text(encoding="utf-8")
    )
    assert (manifest.total_results, record["beyond_measured_size"]) == (7000, True)


def test_search__cancelled_after_a_page__is_unsealed_and_resumable(tmp_path: Path) -> None:
    project = _project(tmp_path)
    cancel = threading.Event()
    with respx.mock:
        FakeScopus(_SPREAD).install(_URL)
        with pytest.raises(CaptureCancelledError):
            _run(
                project,
                cancel=cancel,
                on_progress=lambda p: cancel.set() if p.event == "page" else None,
            )
    assert _sealed_run_dirs(project.raw_dir) == []
    (run_dir,) = _run_dirs(project)
    assert (run_dir / "cursor.json").is_file()


def test_search__reports_started_pages_and_sealed(tmp_path: Path) -> None:
    project = _project(tmp_path)
    seen: list[CaptureProgress] = []
    with respx.mock:
        FakeScopus({2020: 30}).install(_URL)
        manifest = _run(project, on_progress=seen.append)
    assert [p.event for p in seen] == ["started", "page", "page", "sealed"]
    assert seen[-1].records_seen == 30 and seen[-1].total_results == 30
    assert manifest.pages_fetched == 2


def test_search__the_key_is_in_no_stored_file(tmp_path: Path) -> None:
    project = _project(tmp_path)
    with respx.mock:
        FakeScopus({2020: 30}).install(_URL)
        _run(project)
    assert not any(
        _SCOPUS.encode() in data or _OPENALEX.encode() in data for data in _tree(tmp_path).values()
    )


@pytest.mark.parametrize("status", [None, 401])
def test_search__the_keys_are_in_no_log_or_output(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    status: int | None,
) -> None:
    """The key forms must reach neither a log record nor printed output, on success or refusal."""
    caplog.set_level("DEBUG")
    project = _project(tmp_path)
    service = FakeScopus({2020: 30}, status=status)
    with respx.mock:
        service.install(_URL)
        if status is None:
            _run(project)
        else:
            with pytest.raises(AuthError):
                _run(project)
    out, err = capsys.readouterr()
    everything = out + err + caplog.text
    assert "scopus" in everything  # something was logged, so the check below is not vacuous
    for secret in (_SCOPUS, _OPENALEX):
        assert secret not in everything


def test_search__a_cache_entry_is_never_read(tmp_path: Path) -> None:
    project = _project(tmp_path)
    service = FakeScopus({2020: 30})
    with respx.mock:
        service.install(_URL)
        _run(project)
        _run(project)  # the second run asks everything again: nothing was cached
    assert len(service.pages) == 4


def test_search__a_body_that_holds_the_key_is_not_written(tmp_path: Path) -> None:
    project = _project(tmp_path)
    service = FakeScopus({2020: 30}, leak=_SCOPUS)
    with respx.mock:
        service.install(_URL)
        with pytest.raises(ValidationError, match="key"):
            _run(project)
    assert not list(project.raw_dir.rglob("raw-*"))


def test_run_search__in_a_standard_project__reads_standard_and_never_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path)
    monkeypatch.setattr(
        "prismabib.capture.search_standard.RateLimiter", lambda: RateLimiter(rate=10_000.0)
    )
    service = FakeScopus({2020: 30})
    with respx.mock:
        service.install(_URL)
        manifest = run_search(
            project,
            query=_QUERY,
            settings=Settings(scopus_api_key=_SCOPUS, openalex_api_key=_OPENALEX),
        )
    assert manifest.view == "STANDARD"
    assert {r.view for r in service.requests} == {"STANDARD"}
