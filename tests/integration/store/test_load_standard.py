"""#500: the loader reads a sealed STANDARD search run by its view (synthetic payloads only).

Each test names the defect it fails on.
"""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from prismabib.prisma.flow import compute_flow_counts
from prismabib.project import Project
from prismabib.store.db import connect
from prismabib.store.load import build_store
from tests.store_helpers import (
    make_entry,
    make_openalex_work,
    scopus_affiliation,
    write_sealed_openalex_run,
    write_sealed_run,
)

pytestmark = pytest.mark.integration

RUN = "20260101T000000Z-aaaaaaaa"
RUN_2 = "20260102T000000Z-bbbbbbbb"
OA = "20260103T000000Z-cccccccc"
R1 = "scopus:2-s2.0-900000000001"
PERU = scopus_affiliation("University of Lima", "Lima", "Peru")
CHILE = scopus_affiliation("University of Chile", "Santiago", "Chile")
WITH_ID = scopus_affiliation("Instituto Z", "Quito", "Ecuador", afid="60099")


def _entry(n: int, *affiliations: dict[str, str], **kwargs: Any) -> dict[str, Any]:
    return make_entry(
        eid=f"2-s2.0-90000000000{n}",
        title=f"Study {n}",
        doi=f"10.1000/s{n}",
        affiliation=list(affiliations) or None,
        **kwargs,
    )


def _standard_run(
    project: Project, entries: list[dict[str, Any]], run_id: str = RUN, **kwargs: Any
) -> Path:
    return write_sealed_run(
        project.raw_dir,
        run_id,
        entries,
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        view="STANDARD",
        **kwargs,
    )


def _sql(project: Project, sql: str, *params: object) -> list[tuple[Any, ...]]:
    connection = connect(project, read_only=True)
    try:
        return connection.execute(sql, list(params)).fetchall()
    finally:
        connection.close()


def test_load__standard_entry__supplies_the_record_and_affiliations_only(tmp_path: Path) -> None:
    """Fails if the entry's abstract, author list or keywords are labelled scopus-complete."""
    project = Project.init("std", title="Std", root=tmp_path)
    entry = _entry(
        1,
        PERU,
        WITH_ID,
        description="An abstract Scopus should not give here",
        authkeywords="Alpha | Beta",  # pragma: allowlist secret
        author=[{"authid": "A1", "surname": "Smith", "given-name": "Ann"}],
    )
    _standard_run(project, [entry])
    build_store(project, rebuild=True)
    (row,) = _sql(
        project,
        "SELECT title, abstract, abstract_source, authors_source, keywords_source, "
        "affiliations_source, affiliations_level, affiliations_outcome, affiliations_payload_ref "
        "FROM records WHERE record_id = ?",
        R1,
    )
    assert row == (
        "Study 1",
        None,
        "unavailable",
        "unavailable",
        "unavailable",
        "scopus-standard",
        2,
        "value",
        f"{RUN}/page-0000.jsonl#0",
    )
    for table in ("authors", "record_authors", "keywords", "record_keywords"):
        assert _sql(project, f"SELECT count(*) FROM {table}") == [(0,)]


def test_load__search_affiliations__get_synthetic_ids_from_reference_and_position(
    tmp_path: Path,
) -> None:
    """Fails if an affiliation without an afid is skipped, or the id is not deterministic."""
    project = Project.init("std", title="Std", root=tmp_path)
    _standard_run(project, [_entry(1, PERU, WITH_ID), _entry(2, PERU)])
    build_store(project, rebuild=True)
    ids = _sql(project, "SELECT record_id, afid FROM record_affiliations ORDER BY 1, 2")
    ref = f"{RUN}/page-0000.jsonl"
    assert ids == [
        (R1, "60099"),
        (R1, f"search:{ref}#0:1"),
        ("scopus:2-s2.0-900000000002", f"search:{ref}#1:1"),
    ]
    # The same institution on two entries is two rows: counted per record entry.
    assert _sql(project, "SELECT count(*) FROM affiliations WHERE name = 'University of Lima'") == [
        (2,)
    ]


def test_load__standard_run__level1_counts_are_zero(tmp_path: Path) -> None:
    """Fails if any field of a STANDARD record is labelled level 1."""
    project = Project.init("std", title="Std", root=tmp_path)
    _standard_run(project, [_entry(1, PERU, description="x"), _entry(2)])
    build_store(project, rebuild=True)
    for field in ("abstract", "authors", "affiliations", "keywords"):
        assert _sql(project, f"SELECT count(*) FROM records WHERE {field}_level = 1") == [(0,)]


def test_load__openalex_disagreeing_on_countries__goes_to_the_conflict_list(
    tmp_path: Path,
) -> None:
    """Fails if a search affiliation is not compared with OpenAlex under the level-2 rule."""
    project = Project.init("std", title="Std", root=tmp_path)
    _standard_run(project, [_entry(1, PERU)])
    work = make_openalex_work(
        openalex_id="https://openalex.org/W1",
        doi="10.1000/s1",
        title="Study 1",
        year=2020,
        institutions=[("Berlin Lab", "DE")],
    )
    write_sealed_openalex_run(
        project.raw_dir,
        OA,
        [{"lookup": "doi_batch", "identifiers": ["10.1000/s1"], "works": [work]}],
    )
    build_store(project, rebuild=True)
    assert _sql(
        project, "SELECT scopus_source, scopus_level, scopus_value FROM provenance_conflicts"
    ) == [("scopus-standard", 2, '["PER"]')]
    (source,) = _sql(project, "SELECT affiliations_source FROM records WHERE record_id = ?", R1)
    assert source == ("scopus-standard",)


def test_load__repeated_entries_in_one_run__are_neither_duplicates_nor_identified(
    tmp_path: Path,
) -> None:
    """Fails if a repeated entry is counted as a duplicate across searches."""
    project = Project.init("std", title="Std", root=tmp_path)
    _standard_run(project, [_entry(1, PERU), _entry(2, CHILE), _entry(1, PERU)], total_results=2)
    build_store(project, rebuild=True)
    counts = compute_flow_counts(project)
    assert counts.identified == 2
    assert counts.duplicates_across_searches == 0
    assert _sql(project, "SELECT count(*) FROM records") == [(2,)]


def test_load__unsealed_standard_run__loads_nothing_and_counts_nothing(tmp_path: Path) -> None:
    """Fails if a run without a manifest reaches the store or the flow counts."""
    project = Project.init("std", title="Std", root=tmp_path)
    sealed = _standard_run(project, [_entry(1, PERU)])
    unsealed = project.raw_dir / RUN_2
    shutil.copytree(sealed, unsealed)
    (unsealed / "manifest.json").unlink()
    (unsealed / "page-0000.jsonl").write_text(
        (sealed / "page-0000.jsonl").read_text(encoding="utf-8").replace("900000000001", "9002"),
        encoding="utf-8",
    )
    build_store(project, rebuild=True)
    assert _sql(project, "SELECT record_id FROM records") == [(R1,)]
    assert _sql(project, "SELECT run_id FROM runs") == [(RUN,)]
    assert compute_flow_counts(project).identified == 1


def test_load__http_cache_in_a_run_directory__is_never_read(tmp_path: Path) -> None:
    """Fails if build serves a record from a run's ``_http`` cache."""
    project = Project.init("std", title="Std", root=tmp_path)
    run = _standard_run(project, [_entry(1, PERU)])
    cache = run / "_http"
    cache.mkdir()
    (cache / "poison.json").write_text(
        '{"search-results": {"entry": [{"eid": "2-s2.0-999", "dc:title": "Poison"}]}}',
        encoding="utf-8",
    )
    build_store(project, rebuild=True)
    assert _sql(project, "SELECT record_id FROM records") == [(R1,)]
