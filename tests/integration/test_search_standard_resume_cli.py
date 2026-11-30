"""#498: the real ``prismabib search`` resumes a STANDARD run, or discards it (synthetic data).

The fake service interrupts the CLI, changes totals and refuses requests.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import respx
from typer.testing import CliRunner

from prismabib.cli import app
from prismabib.project import Project
from prismabib.sources.ratelimit import RateLimiter
from prismabib.sources.scopus import ScopusClient
from tests.paging_service import FakeScopus, Request

pytestmark = pytest.mark.integration

runner = CliRunner()
_URL = ScopusClient.SEARCH_ENDPOINT
_YEARS = {2020: 60}


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SCOPUS_API_KEY", "sentinel-scopus-key")
    monkeypatch.setenv("OPENALEX_API_KEY", "sentinel-openalex-key")
    monkeypatch.delenv("SCOPUS_INSTTOKEN", raising=False)
    monkeypatch.setattr(
        "prismabib.capture.search_standard.RateLimiter", lambda: RateLimiter(rate=10_000.0)
    )


def _project(tmp_path: Path) -> Project:
    project = Project.init(
        "demo",
        title="Demo",
        root=tmp_path,
        source_mode="scopus+openalex",
        actor="tester",
        search_view="STANDARD",
    )
    toml = project.root / "project.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8").replace("terms = []", 'terms = ["carbon"]', 1),
        encoding="utf-8",
    )
    return project


def _search(tmp_path: Path) -> object:
    return runner.invoke(app, ["search", "demo", "--root", str(tmp_path)])


def _interrupt_at_page(service: FakeScopus, number: int) -> None:
    def hook(_request: Request) -> None:
        if len(service.pages) == number:
            raise KeyboardInterrupt

    service.on_page = hook


def test_cli_search__standard_interrupted__says_it_resumes_and_the_next_search_resumes(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    service = FakeScopus(dict(_YEARS))
    with respx.mock:
        service.install(_URL)
        _interrupt_at_page(service, 2)
        first = _search(tmp_path)
        service.on_page = None
        second = _search(tmp_path)
    assert first.exit_code == 130, first.output  # type: ignore[attr-defined]
    assert "starts a new run" not in first.output  # type: ignore[attr-defined]
    assert "resume" in first.output  # type: ignore[attr-defined]
    assert second.exit_code == 0, second.output  # type: ignore[attr-defined]
    assert "Resuming run" in second.output  # type: ignore[attr-defined]
    assert "cursor saved" not in second.output  # type: ignore[attr-defined]
    assert len(list(project.raw_dir.glob("*/manifest.json"))) == 1
    assert len([d for d in project.raw_dir.iterdir() if d.is_dir()]) == 1
    assert [r.start for r in service.pages] == [
        0,
        25,
        25,
        50,
    ]  # page 2 was cut, so it is read again


def test_cli_search__standard_changed_total__discards_the_run_and_the_next_search_is_new(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    service = FakeScopus(dict(_YEARS))
    with respx.mock:
        service.install(_URL)
        _interrupt_at_page(service, 2)
        _search(tmp_path)
        service.on_page = None
        service.per_year[2020] = 61
        discarded = _search(tmp_path)
        fresh = _search(tmp_path)
    assert discarded.exit_code == 1, discarded.output  # type: ignore[attr-defined]
    assert "discarded" in discarded.output  # type: ignore[attr-defined]
    assert "61" in discarded.output  # type: ignore[attr-defined]
    assert fresh.exit_code == 0, fresh.output  # type: ignore[attr-defined]
    assert len([d for d in project.raw_dir.iterdir() if d.is_dir()]) == 2


def test_cli_search__standard_refused_request__exits_non_zero_and_resumes_later(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    service = FakeScopus(dict(_YEARS), status=403, refuse_after_pages=1)
    with respx.mock:
        service.install(_URL)
        refused = _search(tmp_path)
        service.status = None
        resumed = _search(tmp_path)
    assert refused.exit_code == 1, refused.output  # type: ignore[attr-defined]
    assert "Search view setting" in refused.output  # type: ignore[attr-defined]
    assert resumed.exit_code == 0, resumed.output  # type: ignore[attr-defined]
    assert len(list(project.raw_dir.glob("*/manifest.json"))) == 1
