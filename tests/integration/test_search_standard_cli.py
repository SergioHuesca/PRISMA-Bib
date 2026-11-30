"""#496: the real ``prismabib search`` CLI against a fake STANDARD Scopus service (synthetic data)."""

from __future__ import annotations

from pathlib import Path

import pytest
import respx
from typer.testing import CliRunner

from prismabib.cli import app
from prismabib.project import Project
from prismabib.sources.ratelimit import RateLimiter
from prismabib.sources.scopus import ScopusClient
from tests.paging_service import FakeScopus, eid

pytestmark = pytest.mark.integration

runner = CliRunner()
_URL = ScopusClient.SEARCH_ENDPOINT
_SCOPUS = "sentinel-scopus-key"
_OPENALEX = "sentinel-openalex-key"
_SPREAD = dict.fromkeys(range(1990, 2025), 120)  # 4,200 records


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SCOPUS_API_KEY", _SCOPUS)
    monkeypatch.setenv("OPENALEX_API_KEY", _OPENALEX)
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


def test_cli_search__standard__prints_the_plan_before_the_first_page_then_seals(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    service = FakeScopus(_SPREAD)
    with respx.mock:
        service.install(_URL)
        result = _search(tmp_path)
    out = result.output  # type: ignore[attr-defined]
    assert result.exit_code == 0, out  # type: ignore[attr-defined]
    assert out.index("Requests per pass") < out.index("page 1 written")
    assert "cursor saved" not in out
    assert "total_results  4,200" in out
    assert "STANDARD" in out
    assert "parts" in out
    assert "beyond the measured size" not in out
    assert _SCOPUS not in out and _OPENALEX not in out
    assert len(list(project.raw_dir.glob("*/manifest.json"))) == 1
    assert all(r.view == "STANDARD" and "cursor" not in r.params for r in service.requests)


def test_cli_search__standard_above_6602__says_so(tmp_path: Path) -> None:
    _project(tmp_path)
    with respx.mock:
        FakeScopus(dict.fromkeys(range(1990, 2025), 200)).install(_URL)  # 7,000
        result = _search(tmp_path)
    assert result.exit_code == 0, result.output  # type: ignore[attr-defined]
    assert result.output.count("beyond the measured size") >= 2  # type: ignore[attr-defined]


def test_cli_search__standard_incomplete__exits_non_zero_and_seals_nothing(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    with respx.mock:
        FakeScopus(_SPREAD, drop={eid(2000, 3)}).install(_URL)
        result = _search(tmp_path)
    assert result.exit_code == 1  # type: ignore[attr-defined]
    assert "not complete" in result.output  # type: ignore[attr-defined]
    assert list(project.raw_dir.glob("*/manifest.json")) == []


@pytest.mark.parametrize("status", [401, 403])
def test_cli_search__standard_refused_key__names_the_setting_and_sends_only_one_request(
    tmp_path: Path, status: int
) -> None:
    project = _project(tmp_path)
    service = FakeScopus(_SPREAD, status=status)
    with respx.mock:
        service.install(_URL)
        result = _search(tmp_path)
    assert result.exit_code == 1  # type: ignore[attr-defined]
    assert "Search view setting" in result.output  # type: ignore[attr-defined]
    assert len(service.requests) == 1
    assert service.requests[0].view == "STANDARD"
    assert not project.raw_dir.exists() or not any(project.raw_dir.iterdir())


def test_cli_search__help__describes_both_views() -> None:
    result = runner.invoke(app, ["search", "--help"], terminal_width=200)
    assert "COMPLETE" in result.output and "STANDARD" in result.output
    assert "offset" in result.output
