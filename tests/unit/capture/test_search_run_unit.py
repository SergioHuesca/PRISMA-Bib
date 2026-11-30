"""Review of #490: the dispatch and the readiness check, as pure logic (fakes, no files)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

import prismabib.search_view as search_view_module
from prismabib import source_mode
from prismabib.capture import search_run
from prismabib.config import Settings
from prismabib.errors import ConfigError
from prismabib.project import Project

pytestmark = pytest.mark.unit

_PROJECT = cast("Project", object())


@pytest.mark.parametrize(("view", "expected"), [("STANDARD", True), ("COMPLETE", False)])
def test_is_standard__reads_the_validated_view(
    monkeypatch: pytest.MonkeyPatch, view: str, expected: bool
) -> None:
    monkeypatch.setattr(search_view_module, "search_view", lambda _project: view)

    assert search_view_module.is_standard(_PROJECT) is expected


def test_run_search__a_standard_project__passes_everything_to_the_standard_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(search_run, "is_standard", lambda _project: True)
    monkeypatch.setattr(
        search_run, "capture_standard_search", lambda _project, **kw: seen.update(kw) or "manifest"
    )

    result = search_run.run_search(_PROJECT, query="q", on_plan=print, max_requests=7)

    assert result == "manifest"
    assert (seen["query"], seen["on_plan"], seen["max_requests"]) == ("q", print, 7)


def test_run_search__a_complete_project__runs_the_cursor_search_and_refuses_a_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(search_run, "is_standard", lambda _project: False)
    monkeypatch.setattr(
        search_run, "capture_search", lambda _project, **kw: seen.update(kw) or "manifest"
    )

    with pytest.raises(ConfigError, match="--scopus-budget"):
        search_run.run_search(_PROJECT, max_requests=1)
    assert not seen

    assert search_run.run_search(_PROJECT, query="q", on_plan=print) == "manifest"
    assert "on_plan" not in seen and seen["query"] == "q"


def _ready(
    monkeypatch: pytest.MonkeyPatch, view: str, mode: str, *, openalex: bool, scopus: bool
) -> str:
    monkeypatch.setattr(source_mode, "search_view", lambda _project: view)
    monkeypatch.setattr(source_mode, "checked_mode", lambda _project: mode)
    settings = SimpleNamespace(
        scopus_api_key=SimpleNamespace(get_secret_value=lambda: "k") if scopus else None,
        openalex_api_key=SimpleNamespace(get_secret_value=lambda: "k") if openalex else None,
    )
    return source_mode.require_search_view_ready(_PROJECT, cast("Settings", settings))


def test_require_search_view_ready__every_refusal_comes_before_a_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _ready(monkeypatch, "COMPLETE", "scopus", openalex=False, scopus=True) == "COMPLETE"
    assert (
        _ready(monkeypatch, "STANDARD", "scopus+openalex", openalex=True, scopus=True) == "STANDARD"
    )
    with pytest.raises(ConfigError, match="SCOPUS_API_KEY"):
        _ready(monkeypatch, "COMPLETE", "scopus", openalex=False, scopus=False)
    with pytest.raises(ConfigError, match="scopus\\+openalex"):
        _ready(monkeypatch, "STANDARD", "scopus", openalex=True, scopus=True)
    with pytest.raises(ConfigError, match="OPENALEX_API_KEY"):
        _ready(monkeypatch, "STANDARD", "scopus+openalex", openalex=False, scopus=True)
