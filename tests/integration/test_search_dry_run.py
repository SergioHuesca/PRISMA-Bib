"""#495: ``prismabib search --dry-run`` plans a STANDARD search by counting and writes nothing."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import httpx
import pytest
import respx
import typer.main
from typer.testing import CliRunner

from prismabib.cli import app
from prismabib.project import Project
from prismabib.sources.scopus import ScopusClient
from tests.paging_helpers import FakeCounter

pytestmark = pytest.mark.integration

runner = CliRunner()
_URL = ScopusClient.SEARCH_ENDPOINT
_SCOPUS = "sentinel-scopus-key"
_OPENALEX = "sentinel-openalex-key"
_DENIED = {"service-error": {"status": {"statusCode": "AUTHORIZATION_ERROR", "statusText": "no"}}}
_SPREAD = dict.fromkeys(range(1990, 2025), 120)  # 4,200 records, 35 years


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No real ``.env`` and no real key can reach a test."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SCOPUS_API_KEY", _SCOPUS)
    monkeypatch.setenv("OPENALEX_API_KEY", _OPENALEX)
    monkeypatch.delenv("SCOPUS_INSTTOKEN", raising=False)


def _project(tmp_path: Path, view: str | None = "STANDARD") -> Project:
    project = Project.init(
        "demo",
        title="Demo",
        root=tmp_path,
        source_mode="scopus+openalex",
        actor="tester",
        search_view=view,  # type: ignore[arg-type]
    )
    toml = project.root / "project.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8").replace("terms = []", 'terms = ["carbon"]', 1),
        encoding="utf-8",
    )
    return project


def _tree(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _answering(per_year: Mapping[int, int], **kwargs: int) -> tuple[FakeCounter, respx.Route]:
    """Route (inside an active mock) that answers each count from ``per_year``."""
    counter = FakeCounter(per_year, **kwargs)

    def answer(request: httpx.Request) -> httpx.Response:
        total = counter(request.url.params["query"])
        body = {"search-results": {"opensearch:totalResults": str(total), "entry": []}}
        return httpx.Response(200, json=body)

    return counter, respx.get(_URL).mock(side_effect=answer)


def _dry(tmp_path: Path) -> object:
    return runner.invoke(app, ["search", "demo", "--dry-run", "--root", str(tmp_path)])


def test_dry_run__plans_with_counting_requests_only_and_writes_nothing(tmp_path: Path) -> None:
    _project(tmp_path)
    before = _tree(tmp_path)
    with respx.mock:
        counter, route = _answering(_SPREAD)
        result = _dry(tmp_path)
    out = result.output  # type: ignore[attr-defined]
    assert result.exit_code == 0, out  # type: ignore[attr-defined]
    assert "4,200 records" in out
    assert "Requests per pass" in out
    assert "beyond the measured size" not in out
    assert route.call_count == len(counter.queries) > 1
    for call in route.calls:
        params = call.request.url.params
        assert params["view"] == "STANDARD"
        assert int(params["count"]) <= 25
        assert not {"cursor", "start", "facets"} & set(params)
    assert _tree(tmp_path) == before  # no run directory, no counts file, nothing
    assert _SCOPUS not in out and _OPENALEX not in out
    assert not any(_SCOPUS.encode() in data for data in _tree(tmp_path).values())


def test_dry_run__total_above_6602__is_allowed_and_marked_beyond_the_measured_size(
    tmp_path: Path,
) -> None:
    _project(tmp_path)
    with respx.mock:
        _answering(dict.fromkeys(range(1990, 2025), 200))  # 7,000
        result = _dry(tmp_path)
    assert result.exit_code == 0, result.output  # type: ignore[attr-defined]
    assert "7,000 records" in result.output  # type: ignore[attr-defined]
    assert "beyond the measured size" in result.output  # type: ignore[attr-defined]


def test_dry_run__complete_project__is_refused_before_any_request(tmp_path: Path) -> None:
    _project(tmp_path, "COMPLETE")
    with respx.mock:
        route = respx.route().respond(500)
        result = _dry(tmp_path)
    assert result.exit_code == 1  # type: ignore[attr-defined]
    assert "STANDARD" in result.output  # type: ignore[attr-defined]
    assert route.call_count == 0


@pytest.mark.parametrize("status", [401, 403])
def test_dry_run__refused_key__names_the_setting_after_one_standard_request(
    tmp_path: Path, status: int
) -> None:
    _project(tmp_path)
    before = _tree(tmp_path)
    with respx.mock:
        route = respx.get(_URL).mock(return_value=httpx.Response(status, json=_DENIED))
        result = _dry(tmp_path)
    assert result.exit_code == 1  # type: ignore[attr-defined]
    assert "Search view setting" in result.output  # type: ignore[attr-defined]
    assert [c.request.url.params["view"] for c in route.calls] == ["STANDARD"]
    assert _tree(tmp_path) == before


def test_dry_run__discards_no_unfinished_run_of_the_other_view(tmp_path: Path) -> None:
    project = _project(tmp_path)
    run = project.raw_dir / "20260101T000000Z-aaaaaaaa"
    run.mkdir(parents=True)
    (run / "page-0000.jsonl").write_text("{}\n", encoding="utf-8")
    state = {
        "query": 'TITLE-ABS-KEY("carbon")',
        "view": "COMPLETE",
        "endpoint": _URL,
        "started_at": "2026-11-01T00:00:00Z",
        "payload_files": ["page-0000.jsonl"],
    }
    (run / "cursor.json").write_text(json.dumps(state), encoding="utf-8")
    before = _tree(tmp_path)
    with respx.mock:
        _answering(_SPREAD)
        result = _dry(tmp_path)
    assert result.exit_code == 0, result.output  # type: ignore[attr-defined]
    assert _tree(tmp_path) == before
    assert not json.loads((run / "cursor.json").read_text(encoding="utf-8")).get("discarded")


def test_dry_run__one_year_above_5000__refuses_and_names_the_year(tmp_path: Path) -> None:
    _project(tmp_path)
    with respx.mock:
        _answering({2018: 300, 2019: 5001, 2020: 300})
        result = _dry(tmp_path)
    assert result.exit_code == 1  # type: ignore[attr-defined]
    assert "2019" in result.output  # type: ignore[attr-defined]


def test_dry_run__parts_that_do_not_add_up__stop_and_name_the_parent(tmp_path: Path) -> None:
    _project(tmp_path)
    before = _tree(tmp_path)
    with respx.mock:
        _answering(_SPREAD, unyeared=5)
        result = _dry(tmp_path)
    assert result.exit_code == 1  # type: ignore[attr-defined]
    assert 'TITLE-ABS-KEY("carbon")' in result.output  # type: ignore[attr-defined]
    assert _tree(tmp_path) == before


def test_dry_run__weekly_quota_stops_counting__exits_non_zero_and_says_it_can_resume(
    tmp_path: Path,
) -> None:
    _project(tmp_path)
    before = _tree(tmp_path)
    quota = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "99999999999"}
    with respx.mock:
        respx.get(_URL).mock(return_value=httpx.Response(429, headers=quota))
        result = _dry(tmp_path)
    assert result.exit_code != 0  # type: ignore[attr-defined]
    assert "resume" in result.output  # type: ignore[attr-defined]
    assert _tree(tmp_path) == before


def test_search_help__describes_the_dry_run_option() -> None:
    # Declared params, not rendered help: rich colours split the option name on CI.
    params = typer.main.get_command(app).commands["search"].params  # type: ignore[attr-defined]
    option = next(p for p in params if "--dry-run" in p.opts)
    assert "STANDARD" in (option.help or "")
