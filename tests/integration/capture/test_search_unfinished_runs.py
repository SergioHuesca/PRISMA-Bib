"""#494: which unfinished search runs are resumed, ignored or refused (#490 Decision 5)."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx

from prismabib.capture.search_run import run_search
from prismabib.capture.writer import capture_search
from prismabib.errors import ConfigError
from prismabib.project import Project
from prismabib.sources.scopus import ScopusClient

pytestmark = pytest.mark.integration

_URL = ScopusClient.SEARCH_ENDPOINT
_QUERY = 'TITLE-ABS-KEY("x")'
_PAGE = {
    "search-results": {
        "opensearch:totalResults": "1",
        "entry": [{"dc:identifier": "SCOPUS_ID:1"}],
        "cursor": {"@current": "*", "@next": ""},
    }
}


@pytest.fixture(autouse=True)
def _keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCOPUS_API_KEY", "test-api-key")
    monkeypatch.setenv("OPENALEX_API_KEY", "test-openalex-key")


def _project(tmp_path: Path, *, standard: bool = False) -> Project:
    project = Project.init("demo", title="Demo", root=tmp_path)
    if standard:
        toml = project.root / "project.toml"
        toml.write_text(
            toml.read_text(encoding="utf-8") + '\n[search]\nview = "STANDARD"\n', encoding="utf-8"
        )
    return project


def _unfinished(
    project: Project, run_id: str, *, view: str, pages: int, query: str = _QUERY
) -> Path:
    """An unsealed run the way an interrupted search leaves it."""
    run_dir = project.raw_dir / run_id
    run_dir.mkdir(parents=True)
    files = [f"page-{i:04d}.jsonl" for i in range(pages)]
    for name in files:
        (run_dir / name).write_text('{"dc:identifier": "SCOPUS_ID:9"}\n', encoding="utf-8")
    state = {
        "query": query,
        "view": view,
        "endpoint": _URL,
        "started_at": "2026-11-01T00:00:00Z",
        "payload_files": files,
        "next_cursor": "C1" if pages else None,
    }
    (run_dir / "cursor.json").write_text(json.dumps(state), encoding="utf-8")
    return run_dir


def _runs(project: Project) -> list[str]:
    return sorted(p.name for p in project.raw_dir.iterdir() if p.is_dir() and p.name != "_cache")


def _state(run_dir: Path) -> dict[str, object]:
    return json.loads((run_dir / "cursor.json").read_text(encoding="utf-8"))


def test_search__unfinished_run_without_pages__is_ignored_and_a_new_run_starts(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    empty = _unfinished(project, "20260101T000000Z-aaaaaa", view="COMPLETE", pages=0)

    with respx.mock:
        route = respx.get(_URL).mock(return_value=httpx.Response(200, json=_PAGE))
        manifest = capture_search(project, query=_QUERY)

    assert manifest.run_id != empty.name
    assert [c.request.url.params["cursor"] for c in route.calls] == ["*"]
    assert empty.is_dir() and not _state(empty).get("discarded")  # left alone, not discarded


def test_search__two_unfinished_runs_in_the_project_view__resumes_the_newest(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    older = _unfinished(project, "20260101T000000Z-aaaaaa", view="COMPLETE", pages=1)
    newer = _unfinished(project, "20260102T000000Z-bbbbbb", view="COMPLETE", pages=1)

    with respx.mock:
        route = respx.get(_URL).mock(return_value=httpx.Response(200, json=_PAGE))
        manifest = capture_search(project, query=_QUERY)

    assert manifest.run_id == newer.name and manifest.view == "COMPLETE"
    assert [c.request.url.params["cursor"] for c in route.calls] == ["C1"]
    assert not (older / "manifest.json").exists()


def test_search__only_unfinished_run_is_in_the_other_view__refused_and_discarded(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    other = _unfinished(project, "20260101T000000Z-aaaaaa", view="STANDARD", pages=2)
    pages_before = sorted(p.name for p in other.iterdir())

    with respx.mock:
        route = respx.get(_URL).mock(return_value=httpx.Response(200, json=_PAGE))
        with pytest.raises(ConfigError, match="STANDARD") as refused:
            capture_search(project, query=_QUERY)
        assert route.call_count == 0  # no request in any view
        fresh = capture_search(project, query=_QUERY)  # the next search starts a new run

    assert "COMPLETE" in str(refused.value) and "discarded" in str(refused.value)
    assert _state(other)["discarded"] is True
    assert sorted(p.name for p in other.iterdir()) == pages_before  # nothing deleted
    assert fresh.run_id != other.name
    assert {c.request.url.params["view"] for c in route.calls} == {"COMPLETE"}


def test_search__unfinished_runs_in_both_views__resumes_the_project_view_and_leaves_the_other(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    mine = _unfinished(project, "20260101T000000Z-aaaaaa", view="COMPLETE", pages=1)
    other = _unfinished(project, "20260102T000000Z-bbbbbb", view="STANDARD", pages=1)

    with respx.mock:
        respx.get(_URL).mock(return_value=httpx.Response(200, json=_PAGE))
        manifest = capture_search(project, query=_QUERY)

    assert manifest.run_id == mine.name
    assert not _state(other).get("discarded")


def test_search__standard_project_with_a_complete_unfinished_run__refused_and_discarded(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path, standard=True)
    other = _unfinished(project, "20260101T000000Z-aaaaaa", view="COMPLETE", pages=1)

    with respx.mock:
        route = respx.get(_URL).mock(return_value=httpx.Response(200, json=_PAGE))
        with pytest.raises(ConfigError, match="COMPLETE") as refused:
            run_search(project, query=_QUERY)

    assert "STANDARD" in str(refused.value) and route.call_count == 0
    assert _state(other)["discarded"] is True
