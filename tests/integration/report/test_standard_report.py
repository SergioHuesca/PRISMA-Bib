"""#500: numbers and methods text of a STANDARD project, from the paging records (synthetic data).

Each test names the defect it fails on.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from prismabib.errors import StoreError
from prismabib.project import Project
from prismabib.report.fill import fill_manuscript
from prismabib.report.numbers import numbers_map
from prismabib.store.db import connect
from prismabib.store.load import build_store
from tests.store_helpers import (
    make_entry,
    scopus_affiliation,
    write_sealed_rdf_run,
    write_sealed_run,
)

pytestmark = pytest.mark.integration

RUN_A, RUN_A2, RUN_B = (f"2026010{n}T000000Z-{c * 8}" for n, c in ((1, "a"), (2, "b"), (3, "c")))
VIEW_KEY = "methods.search_view_sentence"
FOUND_KEY = "methods.standard_search_sentence"


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def _paging_record(parts: int, passes: int, *, beyond: bool = False) -> dict[str, Any]:
    body: dict[str, Any] = {
        "version": 1,
        "view": "STANDARD",
        "beyond_measured_size": beyond,
        "outcome": "sealed",
        "parts": [{"label": f"p{i}", "total": 1, "distinct": 1} for i in range(parts)],
        "passes": [{"part": 0, "pass": i + 1} for i in range(passes)],
        "raw_files": [],
    }
    return {**body, "digest": hashlib.sha256(_canonical(body)).hexdigest()}


def _run(
    project: Project,
    run_id: str,
    query: str,
    *,
    parts: int = 1,
    passes: int = 1,
    beyond: bool = False,
    view: str = "STANDARD",
) -> Path:
    entry = make_entry(
        eid=f"2-s2.0-{run_id[:8]}1",
        affiliation=[scopus_affiliation("University of Lima", "Lima", "Peru")],
    )
    run = write_sealed_run(
        project.raw_dir,
        run_id,
        [entry],
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        query=query,
        view=view,
    )
    if view == "STANDARD":
        record = _paging_record(parts, passes, beyond=beyond)
        (run / "paging-record.json").write_text(json.dumps(record), encoding="utf-8")
    return run


def _standard_project(tmp_path: Path) -> Project:
    return Project.init(
        "std",
        title="Std",
        root=tmp_path,
        source_mode="scopus+openalex",
        actor="tester",
        search_view="STANDARD",
    )


def _numbers(project: Project) -> dict[str, Any]:
    build_store(project, rebuild=True)
    return numbers_map(project)


def test_numbers__standard_project__states_the_view_and_sums_the_earliest_run_of_each_query(
    tmp_path: Path,
) -> None:
    """Fails if a later run of the same query is summed, or a distinct query is left out."""
    project = _standard_project(tmp_path)
    _run(project, RUN_A, "q one", parts=3, passes=4)
    _run(project, RUN_A2, "q one", parts=9, passes=9)  # a later run of the same query
    _run(project, RUN_B, "q two", parts=2, passes=2)
    numbers = _numbers(project)
    view = numbers[VIEW_KEY]
    assert "Search view" in view and "STANDARD" in view
    assert "5 parts" in view and "6 passes" in view
    assert "distinct records equal" in view
    assert "beyond the measured size" not in view
    found = numbers[FOUND_KEY]
    assert "Scopus STANDARD" in found
    assert "OpenAlex or manual entry" in found
    assert "per record entry" in found
    assert "COMPLETE" not in numbers["methods.cascade_sentence"]
    assert "Scopus search" in numbers["methods.cascade_sentence"]


def test_numbers__standard_run_beyond_the_measured_size__says_so(tmp_path: Path) -> None:
    """Fails if the size bound is left out of the methods text when it was exceeded."""
    project = _standard_project(tmp_path)
    _run(project, RUN_A, "q one", beyond=True)
    assert "beyond the measured size of 6,602" in _numbers(project)[VIEW_KEY]


def test_numbers__missing_paging_record__is_refused_naming_the_run(tmp_path: Path) -> None:
    """Fails if a STANDARD run without its paging record is reported anyway."""
    project = _standard_project(tmp_path)
    run = _run(project, RUN_A, "q one")
    build_store(project, rebuild=True)
    (run / "paging-record.json").unlink()
    with pytest.raises(StoreError, match=RUN_A):
        numbers_map(project)


def test_numbers__altered_paging_record__is_refused_on_its_digest(tmp_path: Path) -> None:
    """Fails if a paging record whose content changed after sealing is trusted."""
    project = _standard_project(tmp_path)
    run = _run(project, RUN_A, "q one", parts=2)
    build_store(project, rebuild=True)
    path = run / "paging-record.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    record["parts"] = record["parts"][:1]
    path.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(StoreError, match="digest"):
        numbers_map(project)


def test_numbers__complete_project__has_no_standard_keys_and_reads_no_paging_file(
    tmp_path: Path,
) -> None:
    """Fails if a COMPLETE project gains a key or needs a paging record."""
    project = Project.init("cmp", title="Cmp", root=tmp_path)
    _run(project, RUN_A, "q one", view="COMPLETE")
    numbers = _numbers(project)
    assert VIEW_KEY not in numbers and FOUND_KEY not in numbers
    assert "COMPLETE" in numbers["methods.cascade_sentence"]


def test_fill__manuscript_that_does_not_cite_the_standard_keys__still_fills() -> None:
    """Fails if the new keys were not under the optional ``methods.`` prefix."""
    numbers = {"corpus.size": 3, VIEW_KEY: "a sentence", FOUND_KEY: "another"}
    assert fill_manuscript("{{corpus.size}} records", numbers) == "3 records"


_RDF_BODY = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "scopus_rdf"
    / "abstract_meta_no_doi_two_authors_two_affiliations_keywords.rdf"
).read_bytes()
EID_A, EID_B = "202601011", "202601031"  # the bare ids `_run` gives the records of RUN_A, RUN_B
CASCADE_1, CASCADE_2 = "20260110T000000Z-dddddddd", "20260111T000000Z-eeeeeeee"
NO_COUNTRY = "without a country"


def _rdf_body(eid: str) -> bytes:
    return _RDF_BODY.replace(b"9000000001", eid.encode())


def _two_records(tmp_path: Path) -> Project:
    project = _standard_project(tmp_path)
    _run(project, RUN_A, "q one")
    _run(project, RUN_B, "q two")
    return project


def test_numbers__before_any_cascade__counts_zero_and_states_the_country_limit(
    tmp_path: Path,
) -> None:
    """Fails if the count needs a cascade to have run, or the limit is left out (#490 D31)."""
    found = _numbers(_two_records(tmp_path))[FOUND_KEY]
    assert "0 records were completed by Abstract Retrieval META (RDF)" in found
    assert NO_COUNTRY in found and "country analyses" in found


def test_numbers__after_a_cascade__counts_only_records_with_a_value_answer(
    tmp_path: Path,
) -> None:
    """Fails if a 404 answer, or a second answer for one record, is counted as completed."""
    project = _two_records(tmp_path)
    write_sealed_rdf_run(
        project.raw_dir, CASCADE_1, [(EID_A, 200, _rdf_body(EID_A)), (EID_B, 404, b"")]
    )
    write_sealed_rdf_run(project.raw_dir, CASCADE_2, [(EID_A, 200, _rdf_body(EID_A))])
    numbers = _numbers(project)
    assert "1 record was completed by Abstract Retrieval META (RDF)" in numbers[FOUND_KEY]
    cascade = numbers["methods.cascade_sentence"]
    assert "Author lists were taken from Scopus RDF for 1 records" in cascade
    assert "Keywords were taken from Scopus RDF for 1 records" in cascade
    assert "Affiliations were taken from the Scopus search for 2 records" in cascade
    assert "COMPLETE" not in cascade


def test_build__before_and_after_a_cascade__store_numbers_and_methods_move_together(
    tmp_path: Path,
) -> None:
    """Fails if any one of the store, the counts or the sentence ignores the RDF answers."""
    project = _two_records(tmp_path)
    before = _numbers(project)
    assert before["methods.cascade.authors.unavailable"] == 2
    assert before["methods.cascade.authors.level3"] == 0
    write_sealed_rdf_run(project.raw_dir, CASCADE_1, [(EID_A, 200, _rdf_body(EID_A))])
    after = _numbers(project)
    assert after["methods.cascade.authors.unavailable"] == 1
    assert after["methods.cascade.authors.level3"] == 1
    assert after["methods.cascade.keywords.level3"] == 1
    assert "1 record was completed" in after[FOUND_KEY]
    connection = connect(project, read_only=True)
    try:
        rows = connection.execute(
            "SELECT record_id, authors_source FROM records ORDER BY record_id"
        ).fetchall()
    finally:
        connection.close()
    assert rows == [
        (f"scopus:2-s2.0-{EID_A}", "scopus-meta"),
        (f"scopus:2-s2.0-{EID_B}", "unavailable"),
    ]
