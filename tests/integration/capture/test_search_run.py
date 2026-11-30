"""Review of #490: one dispatch (``run_search``) and the refusals that run once per search.

Synthetic data; the service is a fake at the HTTP boundary.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

import prismabib.capture.search_plan as search_plan_module
import prismabib.capture.search_standard as search_standard_module
import prismabib.capture.writer as writer_module
import prismabib.source_mode as source_mode_module
from prismabib.capture.search_cap import SearchStoppedError
from prismabib.capture.search_run import run_search
from prismabib.capture.search_standard import capture_standard_search
from prismabib.capture.writer import capture_search
from prismabib.config import Settings
from prismabib.errors import ConfigError
from prismabib.project import Project
from prismabib.sources.ratelimit import RateLimiter
from prismabib.sources.scopus import ScopusClient
from tests.paging_service import FakeScopus

pytestmark = pytest.mark.integration

_URL = ScopusClient.SEARCH_ENDPOINT
_SCOPUS = "run-search-scopus-key-4c71e90b"  # pragma: allowlist secret
_OPENALEX = "run-search-openalex-key-7d02a5f3"  # pragma: allowlist secret
_QUERY = 'TITLE-ABS-KEY("carbon")'
_MODULES = (writer_module, search_standard_module, search_plan_module, source_mode_module)


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)


def _settings() -> Settings:
    return Settings(_env_file=None, scopus_api_key=_SCOPUS, openalex_api_key=_OPENALEX)  # type: ignore[arg-type]


def _count_calls(monkeypatch: pytest.MonkeyPatch, name: str) -> list[str]:
    """Wrap ``name`` in every module that holds it; each call appends the module's name."""
    calls: list[str] = []
    for module in _MODULES:
        original = getattr(module, name, None)
        if original is None:
            continue

        def wrapper(
            *args: Any, _o: Callable[..., Any] = original, _m: str = module.__name__, **kw: Any
        ) -> Any:
            calls.append(_m)
            return _o(*args, **kw)

        monkeypatch.setattr(module, name, wrapper)
    return calls


def test_standard_search__the_capability_and_the_scopus_key__are_checked_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = Project.init(
        "demo",
        title="Demo",
        root=tmp_path,
        source_mode="scopus+openalex",
        actor="tester",
        search_view="STANDARD",
    )
    capability = _count_calls(monkeypatch, "require_capability")
    key = _count_calls(monkeypatch, "require_scopus_key")

    with respx.mock:
        FakeScopus({2020: 30}).install(_URL)
        capture_standard_search(
            project, query=_QUERY, settings=_settings(), rate_limiter=RateLimiter(rate=10_000.0)
        )

    assert len(capability) == 1, capability
    assert len(key) == 1, key


def test_complete_search__the_capability_and_the_scopus_key__are_checked_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = Project.init("demo", title="Demo", root=tmp_path)
    capability = _count_calls(monkeypatch, "require_capability")
    key = _count_calls(monkeypatch, "require_scopus_key")
    page = {
        "search-results": {
            "opensearch:totalResults": "1",
            "entry": [{"dc:identifier": "SCOPUS_ID:1"}],
            "cursor": {"@current": "*", "@next": ""},
        }
    }

    with respx.mock:
        respx.get(_URL).mock(return_value=httpx.Response(200, json=page))
        capture_search(project, query=_QUERY, settings=_settings())

    assert len(capability) == 1, capability
    assert len(key) == 1, key


def _standard(tmp_path: Path) -> Project:
    return Project.init(
        "demo",
        title="Demo",
        root=tmp_path,
        source_mode="scopus+openalex",
        actor="tester",
        search_view="STANDARD",
    )


def test_capture_search__in_a_standard_project__is_refused_before_any_request(
    tmp_path: Path,
) -> None:
    project = _standard(tmp_path)

    with respx.mock:
        route = respx.route().respond(500)
        with pytest.raises(ConfigError, match="run_search"):
            capture_search(project, query=_QUERY, settings=_settings())

    assert route.call_count == 0
    assert not any(project.raw_dir.iterdir())


def test_run_search__a_standard_project__reaches_the_plan_and_the_cap(tmp_path: Path) -> None:
    project = _standard(tmp_path)
    plans: list[int] = []

    with respx.mock:
        service = FakeScopus({2020: 30})
        service.install(_URL)
        with pytest.raises(SearchStoppedError, match="request cap of 2"):
            run_search(
                project,
                query=_QUERY,
                settings=_settings(),
                rate_limiter=RateLimiter(rate=10_000.0),
                on_plan=lambda plan: plans.append(plan.total),
                max_requests=2,
            )

    assert plans == [30] and {r.view for r in service.requests} == {"STANDARD"}


def test_run_search__a_complete_project__reads_by_cursor_and_refuses_a_cap(
    tmp_path: Path,
) -> None:
    project = Project.init("demo", title="Demo", root=tmp_path)
    page = {
        "search-results": {
            "opensearch:totalResults": "1",
            "entry": [{"dc:identifier": "SCOPUS_ID:1"}],
            "cursor": {"@current": "*", "@next": ""},
        }
    }

    with respx.mock:
        route = respx.get(_URL).mock(return_value=httpx.Response(200, json=page))
        with pytest.raises(ConfigError, match="--scopus-budget"):
            run_search(project, query=_QUERY, settings=_settings(), max_requests=5)
        assert route.call_count == 0
        manifest = run_search(project, query=_QUERY, settings=_settings())

    assert manifest.view == "COMPLETE" and "cursor" in route.calls[0].request.url.params
