"""#496: ``prismabib search`` in a STANDARD project, and the plan it prints (synthetic, fast)."""

from __future__ import annotations

from pathlib import Path

import pytest
import respx
from typer.testing import CliRunner

from prismabib.capture.paging import Part, SplitPlan
from prismabib.capture.search_plan import format_plan
from prismabib.cli import app
from prismabib.project import Project
from prismabib.sources.ratelimit import RateLimiter
from prismabib.sources.scopus import ScopusClient
from tests.paging_service import FakeScopus

pytestmark = pytest.mark.integration

runner = CliRunner()


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SCOPUS_API_KEY", "unit-key")
    monkeypatch.setenv("OPENALEX_API_KEY", "unit-oa-key")
    monkeypatch.delenv("SCOPUS_INSTTOKEN", raising=False)
    monkeypatch.setattr(
        "prismabib.capture.search_standard.RateLimiter", lambda: RateLimiter(rate=10_000.0)
    )


def _project(tmp_path: Path) -> None:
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


def test_format_plan__a_search_prints_the_plan_alone_and_a_dry_run_adds_its_closing_lines() -> None:
    plan = SplitPlan(30, (Part("(q)", 30, "all years"),))
    searching = format_plan(plan)
    dry = format_plan(plan, 3)
    assert dry[: len(searching)] == searching
    assert not any("Counting requests sent" in line for line in searching)
    assert dry[-2:] == ["Counting requests sent: 3", "Dry run: nothing was written."]
    assert "Requests per pass: 2" in searching[-1]


def test_search__standard_project__plans_reads_seals_and_summarises(tmp_path: Path) -> None:
    _project(tmp_path)
    with respx.mock:
        FakeScopus({2020: 30}).install(ScopusClient.SEARCH_ENDPOINT)
        result = runner.invoke(app, ["search", "demo", "--root", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert result.output.index("Requests per pass") < result.output.index("page 1 written")
    assert "total_results  30" in result.output
    assert "paging record" in result.output
    assert "unit-key" not in result.output


def test_search__standard_interrupted__says_the_run_is_not_sealed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _project(tmp_path)

    def interrupt(*_args: object, **_kwargs: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr("prismabib.cli.capture_standard_search", interrupt)
    result = runner.invoke(app, ["search", "demo", "--root", str(tmp_path)])
    assert result.exit_code == 130
    assert "not sealed" in result.output
