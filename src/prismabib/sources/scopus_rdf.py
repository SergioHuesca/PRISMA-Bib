"""Parser for Abstract Retrieval ``view=META`` answered as RDF/XML (#490 Decisions 17, 19, 25).

Standard library only (:mod:`xml.etree.ElementTree`). ElementTree does not refuse a document
type definition, so a body that declares one is rejected before it is parsed, and a body with a
NUL byte (UTF-16 or UTF-32, which could hide the declaration from the scan) is rejected too.
Anything that is not a well-formed RDF document for the requested record is *malformed*.

The answer carries four fields: ordered authors, author keywords, ASJC subject codes and
affiliations. It has no abstract and no country.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Final

_RDF: Final = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
_API: Final = "{http://www.elsevier.com/xml/svapi/rdf/dtd/}"
_DC: Final = "{http://purl.org/dc/elements/1.1/}"
_PRISM: Final = "{http://prismstandard.org/namespaces/basic/2.0/}"
_SKOS: Final = "{http://www.w3.org/2004/02/skos/core#}"
_DTD_MARKERS: Final = (b"<!DOCTYPE", b"<!ENTITY")
#: The four fields of an answer, in the order the absent list reports them.
FIELDS: Final = ("authors", "keywords", "subject_areas", "affiliations")


class RdfMalformedError(ValueError):
    """The body is not a well-formed RDF answer for the requested record."""


@dataclass(frozen=True)
class RdfAuthor:
    """One author, in the order Scopus lists them."""

    author_id: str
    surname: str
    given_name: str
    affiliation_ids: tuple[str, ...]


@dataclass(frozen=True)
class RdfAffiliation:
    """One affiliation: the Scopus affiliation id and its name (RDF gives no country)."""

    afid: str
    name: str


@dataclass(frozen=True)
class RdfRecord:
    """What one RDF answer holds for its record."""

    eid: str
    authors: tuple[RdfAuthor, ...]
    keywords: tuple[str, ...]
    subject_codes: tuple[str, ...]
    affiliations: tuple[RdfAffiliation, ...]

    @property
    def absent_fields(self) -> tuple[str, ...]:
        """The fields with nothing in them; every field when the answer is wholly empty."""
        held = (self.authors, self.keywords, self.subject_codes, self.affiliations)
        return tuple(name for name, value in zip(FIELDS, held, strict=True) if not value)


def _text(element: ET.Element | None) -> str:
    return (element.text or "").strip() if element is not None else ""


def _tail(resource: str | None) -> str:
    return (resource or "").rstrip("/").rsplit("/", 1)[-1]


def _author(node: ET.Element) -> RdfAuthor:
    return RdfAuthor(
        author_id=_text(node.find(f"{_API}authid")),
        surname=_text(node.find(f"{_API}surname")),
        given_name=_text(node.find(f"{_API}givenName")),
        affiliation_ids=tuple(
            _tail(a.get(f"{_RDF}resource")) for a in node.findall(f"{_API}affiliation")
        ),
    )


def _subject_codes(record: ET.Element, descriptions: list[ET.Element]) -> tuple[str, ...]:
    by_about = {d.get(f"{_RDF}about"): _text(d.find(f"{_API}code")) for d in descriptions}
    refs = [s.get(f"{_RDF}resource") for s in record.findall(f"{_DC}subject")]
    return tuple(by_about.get(r) or _tail(r) for r in refs)


def _affiliations(descriptions: list[ET.Element]) -> tuple[RdfAffiliation, ...]:
    found: dict[str, str] = {}
    for d in descriptions:
        afid = _text(d.find(f"{_API}afid"))
        if afid:
            found.setdefault(afid, _text(d.find(f"{_SKOS}prefLabel")))
    return tuple(RdfAffiliation(afid, name) for afid, name in found.items())


def _parse_tree(body: bytes) -> ET.Element:
    if b"\x00" in body or any(marker in body for marker in _DTD_MARKERS):
        raise RdfMalformedError("the response declares a document type definition or is not UTF-8")
    try:
        return ET.fromstring(body)
    except ET.ParseError as exc:
        raise RdfMalformedError(f"the response is not well-formed XML: {exc}") from exc


def parse_rdf(body: bytes, eid: str) -> RdfRecord:
    """Read one answer.

    Args:
        body: The response bytes, as received.
        eid: The EID that was requested (``2-s2.0-<digits>``); the answer must be about it.

    Raises:
        RdfMalformedError: On a document type definition, broken XML, a root that is not
            ``rdf:RDF``, or an ``api:eid`` other than ``eid``.
    """
    root = _parse_tree(body)
    descriptions = root.findall(f"{_RDF}Description") if root.tag == f"{_RDF}RDF" else []
    record = next((d for d in descriptions if d.find(f"{_API}eid") is not None), None)
    answered = _text(record.find(f"{_API}eid")) if record is not None else ""
    if record is None or answered != eid:
        raise RdfMalformedError(f"the response is not about {eid} (it names {answered or 'none'})")
    return RdfRecord(
        eid=eid,
        authors=tuple(
            _author(a) for a in record.findall(f"{_DC}creator/{_RDF}Seq/{_RDF}li/{_API}Author")
        ),
        keywords=tuple(_text(k) for k in record.findall(f"{_PRISM}keyword")),
        subject_codes=_subject_codes(record, descriptions),
        affiliations=_affiliations(descriptions),
    )


__all__ = [
    "FIELDS",
    "RdfAffiliation",
    "RdfAuthor",
    "RdfMalformedError",
    "RdfRecord",
    "parse_rdf",
]
