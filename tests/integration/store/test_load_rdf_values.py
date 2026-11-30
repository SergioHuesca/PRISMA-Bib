"""#504: the loader writes the values of a sealed RDF run to the store (synthetic payloads only).

Authors and author keywords load as ``scopus-meta`` at level 3. RDF affiliations keep their
Scopus id, carry no country and never conflict. Each test names the defect it fails on.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from prismabib.project import Project
from prismabib.store.db import connect
from prismabib.store.load import build_store
from tests.store_helpers import (
    make_entry,
    make_openalex_work,
    scopus_affiliation,
    write_sealed_openalex_run,
    write_sealed_rdf_run,
    write_sealed_run,
)

pytestmark = pytest.mark.integration

_FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "scopus_rdf"
#: Two authors (8900000001, 8900000002), one affiliation (69000001) and four keywords.
_BODY = (_FIXTURES / "abstract_meta_no_doi_two_authors_two_affiliations_keywords.rdf").read_bytes()
#: A record the answer describes with no author, no keyword and no affiliation.
_NO_AUTHOR = (_FIXTURES / "abstract_meta_no_doi_no_author.rdf").read_bytes()
SEARCH = "20260101T000000Z-aaaaaaaa"
OA = "20260101T000100Z-cccccccc"
CASCADE = "20260102T000000Z-bbbbbbbb"
CASCADE_2 = "20260102T000100Z-dddddddd"
R1 = "scopus:2-s2.0-9000000001"
REF = f"scopus-cascade/{CASCADE}/response-0000.rdf#9000000001"


def _project(tmp_path: Path, creator: str | None = None, **entry_kwargs: Any) -> Project:
    project = Project.init("std", title="Std", root=tmp_path, search_view="STANDARD")
    entry = make_entry(eid="2-s2.0-9000000001", title="Study", doi="10.1000/s1", **entry_kwargs)
    if creator:
        entry["dc:creator"] = creator
    write_sealed_run(
        project.raw_dir,
        SEARCH,
        [entry],
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        view="STANDARD",
    )
    return project


def _rdf(project: Project, body: bytes, run_id: str = CASCADE) -> None:
    write_sealed_rdf_run(project.raw_dir, run_id, [("9000000001", 200, body)])


def _openalex(project: Project, **work: Any) -> None:
    works = [
        make_openalex_work(
            openalex_id="https://openalex.org/W1",
            doi="10.1000/s1",
            title="Study",
            year=2020,
            **work,
        )
    ]
    write_sealed_openalex_run(
        project.raw_dir,
        OA,
        [{"lookup": "doi_batch", "identifiers": ["10.1000/s1"], "works": works}],
    )


def _sql(project: Project, sql: str) -> list[tuple[Any, ...]]:
    connection = connect(project, read_only=True)
    try:
        return connection.execute(sql).fetchall()
    finally:
        connection.close()


def _cell(project: Project, field: str) -> tuple[Any, ...]:
    (row,) = _sql(
        project,
        f"SELECT {field}_source, {field}_level, {field}_outcome, {field}_payload_ref "
        f"FROM records WHERE record_id = '{R1}'",
    )
    return row


def _authors(project: Project) -> list[tuple[Any, ...]]:
    return _sql(
        project,
        "SELECT ra.author_id, a.surname, a.given_name, ra.position FROM record_authors ra "
        "JOIN authors a USING (author_id) ORDER BY ra.position",
    )


def test_authors__rdf_answer__load_as_scopus_meta_in_order_with_their_scopus_ids(
    tmp_path: Path,
) -> None:
    """Fails while an RDF answer reaches no table (the author list stays unavailable)."""
    project = _project(tmp_path)
    _rdf(project, _BODY)

    build_store(project, rebuild=True)

    assert _cell(project, "authors") == ("scopus-meta", 3, "value", REF)
    assert _authors(project) == [
        ("8900000001", "Surname1", "Given1", 1),
        ("8900000002", "Surname2", "Given2", 2),
    ]


def test_authors__no_scopus_id__get_a_synthetic_id_from_the_payload_reference(
    tmp_path: Path,
) -> None:
    """Fails if an author without an id is dropped, or if one with an id gets a made-up one."""
    project = _project(tmp_path)
    _rdf(project, _BODY.replace(b"<api:authid>8900000002</api:authid>", b""))

    build_store(project, rebuild=True)

    assert [row[0] for row in _authors(project)] == ["8900000001", "cascade:9000000001:2"]


def test_authors__the_first_author_field_and_no_rdf__are_unavailable(tmp_path: Path) -> None:
    """Fails if the search entry's `dc:creator` (a first author only) is taken as the list."""
    project = _project(tmp_path, creator="Surname1 G.")

    build_store(project, rebuild=True)

    assert _cell(project, "authors") == ("unavailable", 0, "unavailable", None)
    assert _authors(project) == []


def test_authors__rdf_answer_without_authors__takes_the_openalex_ones(tmp_path: Path) -> None:
    """Fails if an RDF answer with an empty author field blocks OpenAlex's list."""
    project = _project(tmp_path)
    _openalex(project, authors=["Ann Smith"])
    _rdf(project, _NO_AUTHOR)

    build_store(project, rebuild=True)

    assert _cell(project, "authors")[:3] == ("openalex", 4, "value")


def test_authors__a_later_answer_without_authors__never_erases_an_earlier_list(
    tmp_path: Path,
) -> None:
    """Fails if the newest run replaces a field with its own emptiness."""
    project = _project(tmp_path)
    _rdf(project, _BODY, CASCADE)
    _rdf(project, _NO_AUTHOR, CASCADE_2)

    build_store(project, rebuild=True)

    assert _cell(project, "authors") == ("scopus-meta", 3, "value", REF)


def test_keywords__rdf_answer__load_as_author_keywords_apart_from_topics(tmp_path: Path) -> None:
    """Fails while the keyword cell stays unavailable, or if topics share the author kind."""
    project = _project(tmp_path)
    _openalex(project, topics=["Graph Theory"])
    _rdf(project, _BODY)

    build_store(project, rebuild=True)

    assert _cell(project, "keywords") == ("scopus-meta", 3, "value", REF)
    kinds = _sql(
        project,
        "SELECT k.term_raw, rk.kind FROM record_keywords rk JOIN keywords k USING (keyword_id) "
        "ORDER BY 2, 1",
    )
    assert kinds == [
        ("Keyword 1", "author"),
        ("Keyword 2", "author"),
        ("Keyword 3", "author"),
        ("Keyword 4", "author"),
        ("Graph Theory", "openalex-topic"),
    ]


def test_keywords__same_term_as_a_topic__keeps_the_scopus_spelling(tmp_path: Path) -> None:
    """Fails if topics are accumulated before the RDF keywords (the topic's raw form would win)."""
    project = _project(tmp_path)
    _openalex(project, topics=["keyword 1"])
    _rdf(project, _BODY)

    build_store(project, rebuild=True)

    raw = _sql(project, "SELECT term_raw FROM keywords WHERE term_norm = 'keyword 1'")
    assert raw == [("Keyword 1",)]


def test_affiliations__rdf_only__keep_the_scopus_id_and_have_no_country(tmp_path: Path) -> None:
    """Fails if a country is read from OpenAlex into, or guessed for, an RDF-only affiliation."""
    project = _project(tmp_path)
    _openalex(project, institutions=[("Some University", "PE")])
    _rdf(project, _BODY)

    build_store(project, rebuild=True)

    assert _cell(project, "affiliations") == ("scopus-meta", 3, "value", REF)
    assert _sql(project, "SELECT afid, name, country_iso3 FROM affiliations") == [
        ("69000001", "Affiliation 1", None)
    ]
    assert _sql(project, "SELECT count(*) FROM provenance_conflicts") == [(0,)]


def test_affiliations__search_and_rdf__the_search_wins(tmp_path: Path) -> None:
    """Fails if the RDF affiliations replace the ones the search itself returned."""
    project = _project(
        tmp_path, affiliation=[scopus_affiliation("University of Lima", "Lima", "Peru")]
    )
    _rdf(project, _BODY)

    build_store(project, rebuild=True)

    assert _cell(project, "affiliations")[:2] == ("scopus-standard", 2)
    assert _sql(project, "SELECT name, country_iso3 FROM affiliations") == [
        ("University of Lima", "PER")
    ]
