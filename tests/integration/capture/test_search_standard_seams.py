"""#496: the STANDARD search module end to end at the HTTP boundary (synthetic data, fast).

The fuller scenarios are in ``tests/integration/capture/test_search_standard.py``; these keep the
module's own functions covered by the fast unit run.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
import respx

from prismabib.capture.progress import CaptureProgress
from prismabib.capture.search_standard import (
    IncompleteSearchError,
    capture_standard_search,
    standard_summary,
)
from prismabib.config import Settings
from prismabib.errors import AuthError, CaptureCancelledError, ValidationError
from prismabib.project import Project
from prismabib.sources.ratelimit import RateLimiter
from prismabib.sources.scopus import ScopusClient
from tests.paging_service import FakeScopus, eid

pytestmark = pytest.mark.integration

_URL = ScopusClient.SEARCH_ENDPOINT
_QUERY = 'TITLE-ABS-KEY("carbon")'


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


def _run(project: Project, **kwargs: object) -> object:
    settings = Settings(scopus_api_key="unit-key", openalex_api_key="unit-oa-key")
    return capture_standard_search(
        project,
        query=_QUERY,
        settings=settings,
        rate_limiter=RateLimiter(rate=10_000.0),
        **kwargs,  # type: ignore[arg-type]
    )


def test_search__seals_a_one_pass_run_and_summarises_it(tmp_path: Path) -> None:
    project = _project(tmp_path)
    seen: list[CaptureProgress] = []
    plans: list[int] = []
    with respx.mock:
        FakeScopus({2020: 30, 2021: 20}).install(_URL)
        manifest = _run(project, on_progress=seen.append, on_plan=lambda p: plans.append(p.total))
    assert (manifest.view, manifest.total_results, manifest.pages_fetched) == ("STANDARD", 50, 2)  # type: ignore[attr-defined]
    assert plans == [50]
    assert [p.event for p in seen] == ["started", "page", "page", "sealed"]
    assert all(p.standard for p in seen)
    summary = "\n".join(standard_summary(project.raw_dir / manifest.run_id))  # type: ignore[attr-defined]
    assert "parts" in summary and "beyond" not in summary


def test_search__above_6602__the_summary_says_beyond_the_measured_size(tmp_path: Path) -> None:
    project = _project(tmp_path)
    with respx.mock:
        FakeScopus(dict.fromkeys(range(1990, 2025), 200)).install(_URL)
        manifest = _run(project)
    summary = standard_summary(project.raw_dir / manifest.run_id)  # type: ignore[attr-defined]
    assert any("beyond the measured size" in line for line in summary)


def test_search__a_lost_record__is_incomplete_and_unsealed(tmp_path: Path) -> None:
    project = _project(tmp_path)
    with respx.mock:
        FakeScopus({2020: 30}, drop={eid(2020, 4)}).install(_URL)
        with pytest.raises(IncompleteSearchError, match="1 of 30"):
            _run(project)
    assert list(project.raw_dir.glob("*/manifest.json")) == []


def test_search__the_union_of_parts_short_of_the_total__is_not_sealed(tmp_path: Path) -> None:
    project = _project(tmp_path)
    service = FakeScopus(dict.fromkeys(range(1990, 2025), 120))
    real = service.eids
    # the same record in two parts: each part is complete, the union is one short
    service.eids = lambda q: [eid(1990, 0) if e == eid(2024, 0) else e for e in real(q)]  # type: ignore[method-assign]
    with respx.mock:
        service.install(_URL)
        with pytest.raises(IncompleteSearchError, match="distinct"):
            _run(project)


def test_search__a_refused_key__says_so_and_writes_nothing(tmp_path: Path) -> None:
    project = _project(tmp_path)
    with respx.mock:
        FakeScopus({2020: 30}, status=401).install(_URL)
        with pytest.raises(AuthError, match="Search view setting"):
            _run(project)
    assert not project.raw_dir.exists() or not any(project.raw_dir.iterdir())


def test_search__cancelled__stops_after_a_page_unsealed(tmp_path: Path) -> None:
    project = _project(tmp_path)
    cancel = threading.Event()
    with respx.mock:
        FakeScopus({2020: 60}).install(_URL)
        with pytest.raises(CaptureCancelledError):
            _run(project, cancel=cancel, on_progress=lambda p: cancel.set())
    assert list(project.raw_dir.glob("*/manifest.json")) == []


def test_search__a_body_holding_the_key_is_refused_and_not_stored(tmp_path: Path) -> None:
    project = _project(tmp_path)
    with respx.mock:
        FakeScopus({2020: 30}, leak="unit-key").install(_URL)
        with pytest.raises(ValidationError, match="key or token"):
            _run(project)
    assert list(project.raw_dir.rglob("raw-*")) == []
    assert "unit-key" not in "".join(
        p.read_text(encoding="utf-8") for p in project.raw_dir.rglob("*") if p.is_file()
    )


def test_search__total_zero__seals_with_the_record_digest_of_nothing(tmp_path: Path) -> None:
    project = _project(tmp_path)
    with respx.mock:
        FakeScopus({}).install(_URL)
        manifest = _run(project)
    record = json.loads(
        (project.raw_dir / manifest.run_id / "paging-record.json").read_text(encoding="utf-8")  # type: ignore[attr-defined]
    )
    assert (manifest.pages_fetched, record["parts"], record["raw_files"]) == (0, [], [])  # type: ignore[attr-defined]
