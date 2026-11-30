"""#503: the loader reads a sealed RDF cascade run, verifies its bytes and the opt-in rule.

Values reach the store tables in #504; here the run must load, its answers must be checked
against the stored bytes, and an altered file must stop the build.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from prismabib.errors import StoreError
from prismabib.project import Project
from prismabib.store.db import connect
from prismabib.store.load import build_store
from tests.store_helpers import (
    make_entry,
    write_sealed_cascade_run,
    write_sealed_rdf_run,
    write_sealed_run,
)

pytestmark = pytest.mark.integration

_FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "scopus_rdf"
_BODY = (_FIXTURES / "abstract_meta_no_doi_two_authors_two_affiliations_keywords.rdf").read_bytes()
_BROKEN = (_FIXTURES / "synthetic_malformed.rdf").read_bytes()
SEARCH = "20260101T000000Z-aaaaaaaa"
CASCADE = "20260102T000000Z-bbbbbbbb"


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


def _malformed_rows(project: Project) -> list[tuple[str, str]]:
    connection = connect(project, read_only=True)
    try:
        return connection.execute(
            "SELECT run_id, reason FROM malformed_entries ORDER BY 1"
        ).fetchall()
    finally:
        connection.close()


def test_build__sealed_rdf_run_without_opt_in__loads(tmp_path: Path) -> None:
    project = _project(tmp_path)
    write_sealed_rdf_run(project.raw_dir, CASCADE, [("9000000001", 200, _BODY)])

    build_store(project, rebuild=True)

    assert _malformed_rows(project) == []


def test_build__a_malformed_rdf_answer__is_a_malformed_entry_and_the_build_goes_on(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    write_sealed_rdf_run(project.raw_dir, CASCADE, [("9000000001", 200, _BROKEN)])

    build_store(project, rebuild=True)

    assert _malformed_rows(project) == [(CASCADE, "malformed_cascade_body")]


def test_build__an_altered_rdf_file__is_refused(tmp_path: Path) -> None:
    """Fails if the loader reads the stored bytes without checking their digest."""
    project = _project(tmp_path)
    run_dir = write_sealed_rdf_run(project.raw_dir, CASCADE, [("9000000001", 200, _BODY)])
    path = run_dir / "response-0000.rdf"
    path.write_bytes(path.read_bytes().replace(b"Surname1", b"Surname9"))

    with pytest.raises(StoreError, match=r"response-0000\.rdf.*digest"):
        build_store(project, rebuild=True)


def test_build__a_complete_cascade_file_with_a_stale_digest__loads_as_before(
    tmp_path: Path,
) -> None:
    """COMPLETE runs are not digest-checked (spec: no COMPLETE behaviour change)."""
    project = Project.init("c", title="C", root=tmp_path)
    run_dir = write_sealed_cascade_run(
        project.raw_dir,
        CASCADE,
        [{"view": "META", "identifiers": ["1"], "body": {"abstracts-retrieval-response": {}}}],
    )
    path = run_dir / "response-0000.jsonl"
    path.write_bytes(path.read_bytes() + b" ")

    build_store(project, rebuild=True)


def test_build__an_rdf_manifest_that_disagrees_with_the_bytes__is_refused(tmp_path: Path) -> None:
    project = _project(tmp_path)
    run_dir = write_sealed_rdf_run(project.raw_dir, CASCADE, [("9000000001", 200, _BODY)])
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    manifest["requests"][0]["outcomes"][0]["outcome"] = "absent"
    (run_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(StoreError, match="disagree"):
        build_store(project, rebuild=True)


def test_build__false_opt_in_with_the_opt_in_trigger__is_refused(tmp_path: Path) -> None:
    project = _project(tmp_path)
    write_sealed_rdf_run(project.raw_dir, CASCADE, [("9000000001", 200, _BODY)], trigger="opt_in")

    with pytest.raises(StoreError, match="fallback_opt_in"):
        build_store(project, rebuild=True)
