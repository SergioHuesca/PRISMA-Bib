"""#500: the real CLI ``search`` then ``build`` of a STANDARD project (synthetic data only)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import respx
from typer.testing import CliRunner

from prismabib.cli import app
from prismabib.prisma.flow import compute_flow_counts
from prismabib.project import Project
from prismabib.report.numbers import numbers_map
from prismabib.sources.ratelimit import RateLimiter
from prismabib.sources.scopus import ScopusClient
from prismabib.store.db import connect
from tests.paging_service import FakeScopus, eid

pytestmark = pytest.mark.integration

runner = CliRunner()
_URL = ScopusClient.SEARCH_ENDPOINT
_YEARS = {2019: 3, 2020: 4}  # 7 records


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SCOPUS_API_KEY", "test-scopus-key-500")
    monkeypatch.setenv("OPENALEX_API_KEY", "test-openalex-key-500")
    monkeypatch.delenv("SCOPUS_INSTTOKEN", raising=False)
    monkeypatch.setattr(
        "prismabib.capture.search_standard.RateLimiter", lambda: RateLimiter(rate=10_000.0)
    )


def _project(tmp_path: Path, terms: str = "carbon") -> Project:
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
        toml.read_text(encoding="utf-8").replace("terms = []", f'terms = ["{terms}"]', 1),
        encoding="utf-8",
    )
    return project


def _search_then_build(tmp_path: Path, service: FakeScopus) -> Project:
    project = Project.open("demo", root=tmp_path)
    with respx.mock:
        service.install(_URL)
        searched = runner.invoke(app, ["search", "demo", "--root", str(tmp_path)])
    assert searched.exit_code == 0, searched.output
    built = runner.invoke(app, ["build", "demo", "--root", str(tmp_path)])
    assert built.exit_code == 0, built.output
    return project


def _rows(project: Project, sql: str) -> list[tuple[Any, ...]]:
    connection = connect(project, read_only=True)
    try:
        return connection.execute(sql).fetchall()
    finally:
        connection.close()


def test_build__standard_search__loads_the_records_with_search_affiliations_only(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    _search_then_build(tmp_path, FakeScopus(_YEARS))
    [(n, with_abstract)] = _rows(
        project, "SELECT count(*), count(abstract) FROM records_all WHERE origin = 'scopus'"
    )
    assert (n, with_abstract) == (7, 0)
    fields = _rows(
        project,
        "SELECT abstract_source, abstract_outcome, authors_source, authors_outcome, "
        "affiliations_source, affiliations_level, keywords_source, keywords_outcome "
        "FROM records WHERE record_id = 'scopus:" + eid(2019, 0) + "'",
    )
    assert fields == [
        (
            "unavailable",
            "unavailable",
            "unavailable",
            "unavailable",
            "scopus-standard",
            2,
            "unavailable",
            "unavailable",
        )
    ]
    assert _rows(project, "SELECT count(*) FROM record_authors") == [(0,)]
    assert _rows(project, "SELECT count(*) FROM record_keywords") == [(0,)]
    # Counted per record entry: the shared institution name is one row for each record.
    assert _rows(project, "SELECT count(*) FROM record_affiliations") == [(14,)]
    ids = _rows(
        project,
        "SELECT afid FROM record_affiliations WHERE record_id = 'scopus:"
        + eid(2019, 0)
        + "' ORDER BY afid",
    )
    assert len(ids) == 2 and all(i[0].startswith("search:") for i in ids)
    [(ref,)] = _rows(
        project,
        "SELECT affiliations_payload_ref FROM records WHERE record_id = 'scopus:"
        + eid(2019, 0)
        + "'",
    )
    assert ref.endswith(".jsonl#0") or "#" in ref


def test_numbers__standard_search__level1_is_zero_and_identified_is_the_total(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    _search_then_build(tmp_path, FakeScopus(_YEARS, repeat={None: {eid(2019, 1)}}))
    numbers = numbers_map(project)
    for field in ("abstract", "authors", "affiliations", "keywords"):
        assert numbers[f"methods.cascade.{field}.level1"] == 0
    assert numbers["methods.cascade.affiliations.level2"] == 7
    counts = compute_flow_counts(project)
    assert counts.identified == 7
    assert counts.duplicates_across_searches == 0


def test_build__standard_query_with_total_zero__builds_an_empty_store(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _search_then_build(tmp_path, FakeScopus({}))
    assert _rows(project, "SELECT count(*) FROM records_all") == [(0,)]
    counts = compute_flow_counts(project)
    assert counts.identified == 0
    assert json.dumps(numbers_map(project))  # builds


def test_numbers__real_standard_search__reports_its_parts_and_passes(tmp_path: Path) -> None:
    """Fails if the methods text does not read the paging record the search wrote."""
    project = _project(tmp_path)
    _search_then_build(tmp_path, FakeScopus(_YEARS))
    record = json.loads(next(project.raw_dir.glob("*/paging-record.json")).read_text("utf-8"))
    view = numbers_map(project)["methods.search_view_sentence"]
    assert f"{len(record['parts'])} part" in view
    assert f"{len(record['passes'])} pass" in view


def _searched(tmp_path: Path) -> tuple[Project, Path]:
    project = _project(tmp_path)
    with respx.mock:
        FakeScopus(_YEARS).install(_URL)
        searched = runner.invoke(app, ["search", "demo", "--root", str(tmp_path)])
    assert searched.exit_code == 0, searched.output
    run_dir = next(project.raw_dir.glob("*/paging-record.json")).parent
    return project, run_dir


@pytest.mark.parametrize("damage", ["altered", "missing"])
def test_build__a_raw_page_that_differs_from_its_recorded_digest__is_refused(
    tmp_path: Path, damage: str
) -> None:
    """Fails if build trusts a raw-*.json file without checking the paging record's sha256."""
    _, run_dir = _searched(tmp_path)
    raw = min(run_dir.glob("raw-*.json"))
    if damage == "altered":
        raw.write_bytes(raw.read_bytes().replace(b"Title", b"Titel", 1))
    else:
        raw.unlink()

    built = runner.invoke(app, ["build", "demo", "--root", str(tmp_path)])

    assert built.exit_code != 0
    assert run_dir.name in built.output and raw.name in built.output
