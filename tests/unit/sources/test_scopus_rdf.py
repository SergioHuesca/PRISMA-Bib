"""#503: the Abstract Retrieval RDF/XML parser (standard library only, DTD refused).

Bodies are the sanitised and synthetic fixtures of #502; nothing here is a recording.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from prismabib.sources.scopus_rdf import RdfMalformedError, RdfRecord, parse_rdf

pytestmark = pytest.mark.unit

_FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "scopus_rdf"
_EID = "2-s2.0-9000000001"


def _read(name: str) -> bytes:
    return (_FIXTURES / name).read_bytes()


def test_parse_rdf__authors_keywords_subjects_affiliations__are_read_in_order() -> None:
    record = parse_rdf(
        _read("abstract_meta_no_doi_two_authors_two_affiliations_keywords.rdf"), _EID
    )

    assert [(a.author_id, a.surname, a.given_name) for a in record.authors] == [
        ("8900000001", "Surname1", "Given1"),
        ("8900000002", "Surname2", "Given2"),
    ]
    assert record.authors[0].affiliation_ids == ("69000001",)
    assert record.keywords == ("Keyword 1", "Keyword 2", "Keyword 3", "Keyword 4")
    assert record.subject_codes == ("1300",)
    assert [(a.afid, a.name) for a in record.affiliations] == [("69000001", "Affiliation 1")]
    assert record.absent_fields == ()


def test_parse_rdf__record_without_authors__lists_the_fields_it_lacks() -> None:
    record = parse_rdf(_read("abstract_meta_no_doi_no_author.rdf"), _EID)

    assert record.authors == () and record.keywords == () and record.affiliations == ()
    assert record.subject_codes == ("2501", "3101", "1706", "1710")
    assert record.absent_fields == ("authors", "keywords", "affiliations")


def test_parse_rdf__nothing_in_the_four_fields__every_field_is_absent() -> None:
    body = (
        b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
        b'xmlns:api="http://www.elsevier.com/xml/svapi/rdf/dtd/">'
        b"<rdf:Description><api:eid>2-s2.0-9000000001</api:eid></rdf:Description></rdf:RDF>"
    )

    record = parse_rdf(body, _EID)

    assert record == RdfRecord(eid=_EID, authors=(), keywords=(), subject_codes=(), affiliations=())
    assert record.absent_fields == ("authors", "keywords", "subject_areas", "affiliations")


@pytest.mark.parametrize(
    "name", ["synthetic_doctype.rdf", "synthetic_malformed.rdf"], ids=["doctype", "truncated"]
)
def test_parse_rdf__doctype_or_broken_xml__is_malformed(name: str) -> None:
    with pytest.raises(RdfMalformedError):
        parse_rdf(_read(name), _EID)


def test_parse_rdf__a_doctype_is_refused_before_the_parser_sees_it() -> None:
    body = b'<!DOCTYPE x [<!ENTITY a "b">]><x/>'

    with pytest.raises(RdfMalformedError, match="document type"):
        parse_rdf(body, _EID)


def test_parse_rdf__another_record_id__is_malformed() -> None:
    with pytest.raises(RdfMalformedError, match=r"2-s2.0-9000000002"):
        parse_rdf(_read("abstract_meta_doi_one_author_keywords.rdf"), "2-s2.0-9000000002")


def test_parse_rdf__wrong_root_or_no_record__is_malformed() -> None:
    with pytest.raises(RdfMalformedError):
        parse_rdf(b"<html><body>proxy page</body></html>", _EID)
    with pytest.raises(RdfMalformedError):
        parse_rdf(b'<RDF xmlns="http://www.w3.org/1999/02/22-rdf-syntax-ns#"/>', _EID)


def test_parse_rdf__utf16_body__is_malformed_not_a_way_round_the_scan() -> None:
    body = _read("synthetic_doctype.rdf").decode("utf-8").encode("utf-16")

    with pytest.raises(RdfMalformedError):
        parse_rdf(body, _EID)
