"""#507: a subject-area restriction in a STANDARD project applies only once every record is covered.

The refusal holds whether or not an abstract run exists, and every refusal there names `cascade`.
Synthetic RDF only; each test names the defect it fails on.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from prismabib.errors import ConfigError
from prismabib.prisma import engine
from prismabib.project import Project
from prismabib.store.db import connect
from prismabib.store.load import build_store
from tests.prisma_helpers import CriteriaSpec, write_criteria
from tests.store_helpers import (
    insert_registered_record,
    make_entry,
    write_sealed_rdf_run,
    write_sealed_run,
)

pytestmark = pytest.mark.integration

_FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "scopus_rdf"
#: One subject (ASJC 1300, BIOC) for record 9000000001.
_BODY = (_FIXTURES / "abstract_meta_no_doi_two_authors_two_affiliations_keywords.rdf").read_bytes()
_BROKEN = (_FIXTURES / "synthetic_malformed.rdf").read_bytes()
_SUBJECT = b'<dc:subject rdf:resource="http://data.elsevier.com/vocabulary/ASJC/1300" />'
SEARCH = "20260101T000000Z-aaaaaaaa"
CASCADE = "20260102T000000Z-bbbbbbbb"
CASCADE_2 = "20260102T000100Z-dddddddd"
IDS = ("9000000001", "9000000002")


def _body(identifier: str) -> bytes:
    return _BODY.replace(b"9000000001", identifier.encode())


def _project(tmp_path: Path, *, view: str = "STANDARD") -> Project:
    project = Project.init("std", title="Std", root=tmp_path, search_view=view)
    write_criteria(project, CriteriaSpec(subject_areas=("BIOC",)))
    write_sealed_run(
        project.raw_dir,
        SEARCH,
        [make_entry(eid=f"2-s2.0-{i}", title=f"Study {i}", doi=f"10.1000/{i}") for i in IDS],
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        view=view,
    )
    return project


def _answer(project: Project, run_id: str, *answers: tuple[str, int, bytes]) -> None:
    write_sealed_rdf_run(project.raw_dir, run_id, list(answers))
    build_store(project, rebuild=True)


def _refusal(project: Project) -> str:
    with pytest.raises(ConfigError) as caught:
        engine.automated_set(project)
    return str(caught.value)


def test_restriction__standard_without_any_run__is_refused_and_names_cascade(
    tmp_path: Path,
) -> None:
    """Fails while the refusal waits for an abstract run (a STANDARD project has none)."""
    project = _project(tmp_path)
    build_store(project, rebuild=True)

    message = _refusal(project)

    assert "prismabib cascade" in message
    assert "enrich" not in message


def test_restriction__one_record_still_uncovered__is_refused_and_names_cascade(
    tmp_path: Path,
) -> None:
    """Fails if the restriction applies to a half-covered corpus."""
    project = _project(tmp_path)
    _answer(project, CASCADE, (IDS[0], 200, _body(IDS[0])))

    message = _refusal(project)

    assert "1 of the 2 records" in message
    assert "prismabib cascade" in message


def test_restriction__every_record_covered__applies(tmp_path: Path) -> None:
    """Fails if a covered corpus is still refused; not entitled and not found count as covered."""
    project = _project(tmp_path)
    _answer(project, CASCADE, (IDS[0], 200, _body(IDS[0])), (IDS[1], 403, b""))

    assert engine.automated_set(project) == {"scopus:2-s2.0-" + IDS[0], "scopus:2-s2.0-" + IDS[1]}


def test_restriction__not_found_record__counts_as_covered(tmp_path: Path) -> None:
    """Fails if a record Scopus does not have blocks the restriction for good."""
    project = _project(tmp_path)
    _answer(project, CASCADE, (IDS[0], 200, _body(IDS[0])), (IDS[1], 404, b""))

    assert len(engine.automated_set(project)) == 2


def test_restriction__malformed_record__blocks_until_a_later_cascade_answers_it(
    tmp_path: Path,
) -> None:
    """Fails if a malformed answer covers its record, or if a later answer does not unblock it."""
    project = _project(tmp_path)
    _answer(project, CASCADE, (IDS[0], 200, _body(IDS[0])), (IDS[1], 200, _BROKEN))

    assert "1 of the 2 records" in _refusal(project)

    _answer(project, CASCADE_2, (IDS[1], 200, _body(IDS[1])))

    assert len(engine.automated_set(project)) == 2


def test_restriction__registered_record_with_an_area_and_no_coverage__does_not_block(
    tmp_path: Path,
) -> None:
    """Fails if a Registered record (it carries an area, never a coverage row) blocks."""
    project = _project(tmp_path)
    _answer(project, CASCADE, (IDS[0], 200, _body(IDS[0])), (IDS[1], 200, _body(IDS[1])))
    connection = connect(project, read_only=False)
    try:
        insert_registered_record(connection)
        connection.execute(
            "INSERT INTO subject_areas VALUES ('registered:ev-1', '1300')",
        )
    finally:
        connection.close()

    assert len(engine.automated_set(project)) == 3


def test_restriction__no_recognisable_code__is_refused_and_names_cascade(tmp_path: Path) -> None:
    """Fails if the 'no recognisable subject code' refusal still talks about COMPLETE or enrich."""
    project = _project(tmp_path)
    none_assigned = tuple((i, 200, _body(i).replace(_SUBJECT, b"")) for i in IDS)
    _answer(project, CASCADE, *none_assigned)

    message = _refusal(project)

    assert "recognises" in message
    assert "prismabib cascade" in message
    assert "view=COMPLETE" not in message
    assert "enrich" not in message


def test_restriction__complete_project_without_an_abstract_run__still_applies_unchecked(
    tmp_path: Path,
) -> None:
    """Fails if the new rule leaks into COMPLETE: its refusal still needs an abstract run."""
    project = _project(tmp_path, view="COMPLETE")
    write_criteria(project, CriteriaSpec(subject_areas=("BIOC",)))
    build_store(project, rebuild=True)

    message = _refusal(project)

    assert "recognises" in message
    assert "cascade" not in message
