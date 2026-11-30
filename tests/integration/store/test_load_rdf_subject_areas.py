"""#507: the loader reads ASJC subject areas from sealed RDF runs (synthetic payloads only).

Each answer writes one coverage row for its cascade run. Not entitled and not found count as
covered, a malformed answer writes none, and a refusal never erases an earlier success.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from prismabib.project import Project
from prismabib.store.db import connect
from prismabib.store.load import build_store
from tests.store_helpers import make_entry, write_sealed_rdf_run, write_sealed_run

pytestmark = pytest.mark.integration

_FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "scopus_rdf"
#: One subject (ASJC 1300) for record 9000000001.
_BODY = (_FIXTURES / "abstract_meta_no_doi_two_authors_two_affiliations_keywords.rdf").read_bytes()
_SUBJECT = b'<dc:subject rdf:resource="http://data.elsevier.com/vocabulary/ASJC/1300" />'
#: The same answer with no subject at all (a value that holds authors, keywords and affiliations).
_NO_SUBJECT = _BODY.replace(_SUBJECT, b"")
_BROKEN = (_FIXTURES / "synthetic_malformed.rdf").read_bytes()
SEARCH = "20260101T000000Z-aaaaaaaa"
CASCADE = "20260102T000000Z-bbbbbbbb"
CASCADE_2 = "20260102T000100Z-dddddddd"
R1 = "scopus:2-s2.0-9000000001"
ID = "9000000001"


def _project(tmp_path: Path) -> Project:
    project = Project.init("std", title="Std", root=tmp_path, search_view="STANDARD")
    write_sealed_run(
        project.raw_dir,
        SEARCH,
        [make_entry(eid="2-s2.0-9000000001", title="Study", doi="10.1000/s1")],
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        view="STANDARD",
    )
    return project


def _sql(project: Project, sql: str) -> list[tuple[Any, ...]]:
    connection = connect(project, read_only=True)
    try:
        return connection.execute(sql).fetchall()
    finally:
        connection.close()


def _coverage(project: Project) -> list[tuple[Any, ...]]:
    return _sql(
        project,
        "SELECT record_id, run_id, status FROM record_subject_area_coverage ORDER BY 2, 3",
    )


def _areas(project: Project) -> list[tuple[Any, ...]]:
    return _sql(project, "SELECT record_id, area_code FROM subject_areas ORDER BY 2")


def _build(project: Project, *answers: tuple[int, bytes], run_id: str = CASCADE) -> None:
    write_sealed_rdf_run(project.raw_dir, run_id, [(ID, status, body) for status, body in answers])
    build_store(project, rebuild=True)


def test_subject_areas__value_with_a_code__is_assigned_and_stored(tmp_path: Path) -> None:
    """Fails while an RDF answer's ASJC code reaches neither `subject_areas` nor the coverage."""
    project = _project(tmp_path)

    _build(project, (200, _BODY))

    assert _areas(project) == [(R1, "1300")]
    assert _coverage(project) == [(R1, CASCADE, "assigned")]


def test_subject_areas__value_without_a_code__is_none_assigned(tmp_path: Path) -> None:
    """Fails if an answer with no subject writes no row (the record would never be covered)."""
    project = _project(tmp_path)

    _build(project, (200, _NO_SUBJECT))

    assert _areas(project) == []
    assert _coverage(project) == [(R1, CASCADE, "none_assigned")]


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [(403, b"", "not_entitled"), (401, b"", "not_entitled"), (404, b"", "not_found")],
)
def test_subject_areas__refused_or_missing__is_covered_with_its_status(
    tmp_path: Path, status: int, body: bytes, expected: str
) -> None:
    """Fails if a refusal or a 404 leaves the record uncovered, which would block a restriction."""
    project = _project(tmp_path)

    _build(project, (status, body))

    assert _coverage(project) == [(R1, CASCADE, expected)]


def test_subject_areas__retracted_404__writes_no_row(tmp_path: Path) -> None:
    """Fails if a 404 retracted by the 404 stop (stored as refused) is counted as covered."""
    project = _project(tmp_path)
    run_dir = write_sealed_rdf_run(project.raw_dir, CASCADE, [(ID, 404, b"")])
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    manifest["requests"][0]["outcomes"][0]["outcome"] = "refused"
    (run_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    build_store(project, rebuild=True)

    assert _coverage(project) == []


def test_subject_areas__malformed_answer__writes_no_row(tmp_path: Path) -> None:
    """Fails if a malformed answer covers its record."""
    project = _project(tmp_path)

    _build(project, (200, _BROKEN))

    assert _coverage(project) == []
    assert _areas(project) == []


@pytest.mark.parametrize("order", [(200, 403), (403, 200)])
def test_subject_areas__two_answers_in_one_run__a_success_wins_and_no_key_collides(
    tmp_path: Path, order: tuple[int, int]
) -> None:
    """Fails on the coverage key (record, run) colliding, or a refusal erasing the success."""
    project = _project(tmp_path)
    answers = {200: (200, _BODY), 403: (403, b"")}

    _build(project, *(answers[status] for status in order))

    assert _areas(project) == [(R1, "1300")]
    assert _coverage(project) == [(R1, CASCADE, "assigned")]


def test_subject_areas__later_refusal__never_erases_an_earlier_success(tmp_path: Path) -> None:
    """Fails if a later run's refusal removes the codes an earlier run delivered."""
    project = _project(tmp_path)
    write_sealed_rdf_run(project.raw_dir, CASCADE, [(ID, 200, _BODY)])

    _build(project, (403, b""), run_id=CASCADE_2)

    assert _areas(project) == [(R1, "1300")]
    assert _coverage(project) == [(R1, CASCADE, "assigned"), (R1, CASCADE_2, "not_entitled")]


def test_subject_areas__later_value__replaces_the_earlier_codes(tmp_path: Path) -> None:
    """Fails if the later successful run does not win, as it does for abstract runs."""
    project = _project(tmp_path)
    write_sealed_rdf_run(project.raw_dir, CASCADE, [(ID, 200, _BODY)])

    _build(project, (200, _NO_SUBJECT), run_id=CASCADE_2)

    assert _areas(project) == []
    assert _coverage(project) == [(R1, CASCADE, "assigned"), (R1, CASCADE_2, "none_assigned")]
