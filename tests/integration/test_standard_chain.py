"""Review of #490: the real CLI chain ``search`` -> ``cascade`` -> ``build`` of a STANDARD project.

The fake Scopus service loses one record on the first pass and repeats another; the second pass
recovers the lost one. Everything is synthetic, at the HTTP boundary, and counted.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import respx
from typer.testing import CliRunner

from prismabib.capture.layout import is_sealed
from prismabib.capture.manifest import CascadeRunManifest, RunManifest
from prismabib.cli import app
from prismabib.prisma.flow import compute_flow_counts
from prismabib.project import Project
from prismabib.report.numbers import numbers_map
from prismabib.sources.ratelimit import RateLimiter
from prismabib.sources.scopus import ScopusClient
from prismabib.store.db import connect
from tests.integration.test_standard_cascade import Services
from tests.paging_service import FakeScopus, eid

pytestmark = pytest.mark.integration

runner = CliRunner()
_SCOPUS_KEY = "chain-test-scopus-key-3e9a71c4"  # pragma: allowlist secret
_OPENALEX_KEY = "chain-test-openalex-key-82d05fb1"  # pragma: allowlist secret
_YEARS = {2019: 6, 2020: 6}  # 12 records, one part
_LOST = eid(2020, 2)  # missing from the first pass, returned by the second
_REPEATED = eid(2019, 1)  # served twice in the first pass


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SCOPUS_API_KEY", _SCOPUS_KEY)
    monkeypatch.setenv("OPENALEX_API_KEY", _OPENALEX_KEY)
    monkeypatch.delenv("SCOPUS_INSTTOKEN", raising=False)
    fast = lambda *a, **k: RateLimiter(rate=10_000.0)  # noqa: E731
    monkeypatch.setattr("prismabib.capture.search_standard.RateLimiter", fast)
    monkeypatch.setattr("prismabib.sources.scopus.RateLimiter", fast)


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


def _cli(tmp_path: Path, name: str) -> str:
    result = runner.invoke(app, [name, "demo", "--root", str(tmp_path)])
    assert result.exit_code == 0, result.output
    return result.output


def _rows(project: Project, sql: str) -> list[tuple[Any, ...]]:
    connection = connect(project, read_only=True)
    try:
        return connection.execute(sql).fetchall()
    finally:
        connection.close()


def test_chain__a_lost_and_a_repeated_entry__are_recovered_and_never_counted_as_duplicates(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    total = sum(_YEARS.values())
    scopus = FakeScopus(_YEARS, lose={None: {_LOST}}, repeat={None: {_REPEATED}})
    services = Services()

    with respx.mock:
        scopus.install(ScopusClient.SEARCH_ENDPOINT)
        _cli(tmp_path, "search")
    with respx.mock:
        services.install()
        _cli(tmp_path, "cascade")
    _cli(tmp_path, "build")

    # The requests: one count, then one page per pass in alternating sort orders, never a cursor.
    assert len(scopus.requests) - len(scopus.pages) == 1
    assert [page.sort for page in scopus.pages] == [None, "+orig-load-date"]
    assert {r.view for r in scopus.requests} == {"STANDARD"}
    assert all("cursor" not in r.params for r in scopus.requests)
    assert len(services.rdf) == total  # one Abstract Retrieval request per distinct record

    # The sealed runs: one search run holding every distinct record, one RDF run.
    (manifest_path,) = (
        p for p in project.raw_dir.glob("*/manifest.json") if p.parent.parent == project.raw_dir
    )
    manifest = RunManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
    assert (manifest.view, manifest.total_results) == ("STANDARD", total)
    record = json.loads((manifest_path.parent / "paging-record.json").read_text(encoding="utf-8"))
    first, second = record["passes"]
    assert (first["entries_read"], first["new"], first["repeated"]) == (total, total - 1, 1)
    assert (second["new"], second["distinct"]) == (1, total)
    assert record["repeated_entries"] == sum(p["repeated"] for p in record["passes"])
    (rdf_dir,) = (p for p in (project.raw_dir / "scopus-cascade").iterdir() if is_sealed(p))
    rdf = CascadeRunManifest.model_validate_json((rdf_dir / "manifest.json").read_text("utf-8"))
    assert len(rdf.requests) == total and rdf.stop_reason == "complete"

    # The store and the numbers: identified is the API's total, repeats are not duplicates.
    ids = {
        row[0]
        for row in _rows(project, "SELECT record_id FROM records_all WHERE origin = 'scopus'")
    }
    assert ids == {f"scopus:{e}" for e in scopus.eids("")}
    counts = compute_flow_counts(project)
    assert counts.identified == total
    assert counts.duplicates_across_searches == 0
    assert numbers_map(project)["methods.cascade.affiliations.level1"] == 0
