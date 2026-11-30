"""Fail-closed sanitiser for Abstract Retrieval ``view=META`` RDF/XML (#502).

Unlike the JSON sanitiser in :mod:`tests.fixtures.sanitise`, this one passes
nothing through on trust. Every element and attribute must be named in the
tables below; anything else (an unknown element, attribute or namespace,
text inside a container, a DOCTYPE) raises :class:`UnsanitisedFieldError`
before any byte is returned, and :func:`write_rdf_fixture` writes only a
fully validated result.

Replaced: titles, venue, publisher, keywords, labels and affiliation names (by
numbered placeholders that keep no word shape), author names, every identifier
(record, author, affiliation, PII, PubMed, DOI, ISSN, ISBN) and every URL that
embeds one, volume/issue/page fields, the citation count (always 1), reference
years (always 2000) and the day of the cover date (always 06-15). Passed through,
after a strict shape check: ASJC codes and abbreviations, source/document type
codes, the cover and copyright year and the open-access flags.

Ids and placeholder numbers are assigned inside the call, in first-seen order, so the
output depends on nothing but the input; no text-derived
randomness is used. :func:`assert_nothing_survives` is the
independent check that no original value or id leaked.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path

from prismabib.capture.layout import atomic_write_bytes
from tests.fixtures.sanitise import UnsanitisedFieldError

_NS = {
    "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "api": "http://www.elsevier.com/xml/svapi/rdf/dtd/",
    "dc": "http://purl.org/dc/elements/1.1/",
    "prism": "http://prismstandard.org/namespaces/basic/2.0/",
    "skos": "http://www.w3.org/2004/02/skos/core#",
}
for _prefix, _uri in _NS.items():
    ET.register_namespace(_prefix, _uri)


def _q(name: str) -> str:
    prefix, local = name.split(":")
    return f"{{{_NS[prefix]}}}{local}"


_ABSTRACT = "https://api.elsevier.com/content/abstract/scopus_id/"
_AFFILIATION = "https://api.elsevier.com/content/affiliation/affiliation_id/"
_AUTHOR = "https://api.elsevier.com/content/author/author_id/"
_ASJC = "http://data.elsevier.com/vocabulary/ASJC/"
_ARTICLE = "https://api.elsevier.com/content/article/eid/1-s2.0-"
_EID_URL = "https://api.elsevier.com/content/abstract/eid/"
_PAGE = "https://www.scopus.com/inward/record.uri?scp="

# Synthetic ids are _BASE + running index, so each id space is recognisably
# synthetic and cannot collide with another.
_BASES = {
    "scopus": 9_000_000_000,
    "authid": 8_900_000_000,
    "afid": 69_000_000,
    "pui": 990_000_000,
    "source": 21_999_000_000,
    "pubmed": 99_000_000,
}


class _Ids:
    """Per-call real-to-synthetic id mapping, numbered in first-seen order."""

    def __init__(self) -> None:
        self.affiliation = False
        self.author = 0
        self._maps: dict[str, dict[str, int]] = {}

    def index(self, space: str, real: str) -> int:
        mapping = self._maps.setdefault(space, {})
        return mapping.setdefault(real, len(mapping) + 1)

    def ident(self, space: str, real: str) -> str:
        return str(_BASES[space] + self.index(space, real))


NONBLANK = r"\S+"


def _shape(value: str, pattern: str, what: str) -> re.Match[str]:
    match = re.fullmatch(pattern, value)
    if match is None:
        raise UnsanitisedFieldError(f"RDF {what} has an unrecognised shape")
    return match


def _prose(label: str) -> Callable[[_Ids, str], str]:
    """A numbered placeholder; the number is the text's first-seen order, never its content."""

    def placeholder(ids: _Ids, text: str) -> str:
        return f"{label} {ids.index(label, text)}"

    return placeholder


def _name_label(ids: _Ids, text: str) -> str:
    """Affiliation names and subject labels share ``skos:prefLabel``; tell them apart."""
    return _prose("Affiliation" if ids.affiliation else "Label")(ids, text)


def _id_space(space: str, pattern: str = r"[^\s?#]+") -> Callable[[_Ids, str], str]:
    return lambda ids, text: ids.ident(space, _shape(text, pattern, space).group(0))


def _counter(prefix: str, space: str, width: int) -> Callable[[_Ids, str], str]:
    def number(ids: _Ids, text: str) -> str:
        return f"{prefix}{ids.index(space, _shape(text, NONBLANK, space).group(0)):0{width}d}"

    return number


def _eid(ids: _Ids, text: str) -> str:
    return "2-s2.0-" + ids.ident("scopus", _shape(text, r"2-s2\.0-(\d+)", "eid").group(1))


def _eid_url(ids: _Ids, text: str) -> str:
    return _EID_URL + _eid(
        ids, _shape(text, re.escape(_EID_URL) + r"(2-s2\.0-\d+)", "identifier").group(1)
    )


def _cover_date(ids: _Ids, text: str) -> str:
    """Keep the year only; the day is invented, so the exact date cannot identify a record."""
    return _shape(text, r"(\d{4})-\d\d-\d\d", "cover date").group(1) + "-06-15"


def _fixed(value: str) -> Callable[[_Ids, str], str]:
    return lambda ids, text: value


def _keep(pattern: str) -> Callable[[_Ids, str], str]:
    return lambda ids, text: _shape(text, pattern, "value").group(0)


_LEAVES: dict[str, Callable[[_Ids, str], str]] = {
    "dc:identifier": _eid_url,
    "api:scopusId": _id_space("scopus"),
    "api:eid": _eid,
    "api:pui": _id_space("pui", r"\d+"),
    "api:sourceId": _id_space("source", r"\d+"),
    "api:pubmedId": _id_space("pubmed", r"\d+"),
    "api:pii": _counter("S", "pii", 16),
    "api:authid": _id_space("authid", r"\d+"),
    "api:afid": _id_space("afid", r"\d+"),
    "prism:doi": _counter("10.5555/fixture.", "doi", 4),
    "prism:issn": _counter("0000", "issn", 4),
    "prism:isbn": _counter("97800000", "isbn", 5),
    "api:surname": lambda ids, text: f"Surname{ids.author}",
    "api:givenName": lambda ids, text: f"Given{ids.author}",
    "dc:title": _prose("Title"),
    "dc:publisher": _prose("Publisher"),
    "prism:publicationName": _prose("Venue"),
    "prism:keyword": _prose("Keyword"),
    "skos:prefLabel": _name_label,
    "skos:altLabel": _prose("Alias"),
    "prism:volume": _fixed("1"),
    "prism:issueIdentifier": _fixed("1"),
    "prism:startingPage": _fixed("1"),
    "prism:endingPage": _fixed("10"),
    "prism:pageRange": _fixed("1-10"),
    "api:articleNumber": _fixed("1"),
    "api:code": _keep(r"\d{4}"),
    "api:abbrev": _keep(r"[A-Z]{4}"),
    "prism:contentType": _keep("Abstract"),
    "prism:aggregationType": _keep(r"Journal|Conference Proceeding|Book|Book Series|Trade Journal"),
    "api:srctype": _keep(r"[jpbkd]"),
    "api:subtype": _keep(r"[a-z]{2}"),
    "api:subtypeDescription": _keep(
        r"Article|Conference Paper|Book Chapter|Conference Review|Note|Short Survey|Review|Erratum|Editorial"
    ),
    "api:citedbyCount": _fixed("1"),
    "prism:copyrightYear": _keep(r"\d{4}"),
    "prism:publicationYear": _fixed("2000"),
    "prism:coverDate": _cover_date,
    "api:openaccess": _keep(r"[0-2]"),
    "api:openaccessFlag": _keep(r"true|false"),
}

#: Tags whose text must stay empty, with the attribute each may carry.
_CONTAINERS: dict[str, str | None] = {
    "rdf:RDF": None,
    "rdf:Seq": None,
    "rdf:li": None,
    "dc:creator": None,
    "rdf:Description": "rdf:about",
    "api:Author": "rdf:about",
    "api:affiliation": "rdf:resource",
    "api:article": "rdf:resource",
    "api:reference": "rdf:resource",
    "api:scopusPage": "rdf:resource",
    "dc:subject": "rdf:resource",
}


def _url(ids: _Ids, tag: str, value: str) -> str:
    """Rewrite one ``rdf:about`` / ``rdf:resource`` URL, refusing unknown shapes."""
    if tag == "api:scopusPage":
        scp = _shape(
            value,
            r"https://www\.scopus\.com/inward/record\.uri\?[^#]*?scp=(\d+)(?:&|$)[^#]*",
            "page URL",
        )
        return _PAGE + ids.ident("scopus", scp.group(1))
    if tag == "api:article":
        pii = _shape(value, re.escape(_ARTICLE) + r"(\S+)", "article URL").group(1)
        return _ARTICLE + _counter("S", "pii", 16)(ids, pii)
    if tag == "dc:subject":
        return _ASJC + _shape(value, re.escape(_ASJC) + r"(\d{4})", "subject URL").group(1)
    for prefix, space in _URL_SPACES.get(tag, ()):
        if value.startswith(prefix):
            return prefix + ids.ident(
                space, _shape(value[len(prefix) :], r"[^\s?#]+", "URL").group(0)
            )
    if tag == "rdf:Description" and re.fullmatch(re.escape(_ASJC) + r"\d{4}", value):
        return value
    raise UnsanitisedFieldError(f"RDF {tag} carries a URL of an unrecognised shape")


_URL_SPACES: dict[str, tuple[tuple[str, str], ...]] = {
    "rdf:Description": ((_ABSTRACT, "scopus"), (_AFFILIATION, "afid")),
    "api:Author": ((_AUTHOR, "authid"),),
    "api:affiliation": ((_AFFILIATION, "afid"),),
    "api:reference": ((_ABSTRACT, "scopus"),),
}


def _check_node(el: ET.Element, tag: str) -> None:
    """Refuse text where only structure may be, and children inside a leaf."""
    if (el.tail or "").strip():
        raise UnsanitisedFieldError(f"RDF text after {tag}")
    if tag in _CONTAINERS and (el.text or "").strip():
        raise UnsanitisedFieldError(f"RDF text inside {tag}")
    if tag in _LEAVES and len(el):
        raise UnsanitisedFieldError(f"RDF element inside {tag}")


def _walk(el: ET.Element, ids: _Ids) -> None:
    tag = _tag_name(el.tag)
    if tag not in _LEAVES and tag not in _CONTAINERS:
        raise UnsanitisedFieldError(f"unknown RDF element {el.tag!r}")
    _check_node(el, tag)
    allowed = _CONTAINERS.get(tag)
    for name, value in el.attrib.items():
        if allowed is None or name != _q(allowed):
            raise UnsanitisedFieldError(f"unknown RDF attribute {name!r} on {tag}")
        el.set(name, _url(ids, tag, value))
    if tag in _LEAVES:
        el.text = _LEAVES[tag](ids, el.text or "")
    if tag == "rdf:Description":
        ids.affiliation = el.find(_q("api:afid")) is not None
    if tag == "api:Author":
        authid = el.find(_q("api:authid"))
        if authid is None:
            raise UnsanitisedFieldError("RDF author without authid")
        ids.author = ids.index("authid", authid.text or "")
    for child in el:
        _walk(child, ids)


def _tag_name(tag: str) -> str:
    for prefix, uri in _NS.items():
        if tag.startswith(f"{{{uri}}}"):
            return f"{prefix}:{tag[len(uri) + 2 :]}"
    return tag


def sanitise_rdf(
    raw: bytes,
) -> bytes:
    """Return the sanitised RDF/XML, or raise without returning anything.

    Raises:
        UnsanitisedFieldError: on a DOCTYPE, malformed XML, or any element,
            attribute, text or URL shape the tables above do not name.
    """
    # XML keywords are case-sensitive and entities need a DOCTYPE, so this refuses
    # every DTD (and, harmlessly, a comment that merely mentions one).
    if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        raise UnsanitisedFieldError("RDF declares a DOCTYPE")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise UnsanitisedFieldError(f"RDF is not well-formed: {exc}") from exc
    if _tag_name(root.tag) != "rdf:RDF":
        raise UnsanitisedFieldError("RDF root is not rdf:RDF")
    _walk(root, _Ids())
    return ET.tostring(root, encoding="utf-8") + b"\n"


_PASSED = frozenset(
    {
        "api:code", "api:abbrev", "prism:contentType", "prism:aggregationType", "api:srctype",
        "api:subtype", "api:subtypeDescription", "prism:copyrightYear",
        "api:openaccess", "api:openaccessFlag",
    }
)  # fmt: skip


def _tokens(original: bytes) -> set[str]:
    """Return every original value that must not reappear in the output."""
    tokens: set[str] = set()
    for el in ET.fromstring(original).iter():
        tag = _tag_name(el.tag)
        if tag in _LEAVES and tag not in _PASSED:
            text = (
                (el.text or "").strip().rsplit("/", 1)[-1]
                if tag == "dc:identifier"
                else (el.text or "").strip()
            )
            tokens.add(text)
            tokens.update(re.findall(r"[A-Za-z]{5,}", text))
            tokens.update(re.findall(r"\d{5,}", text))
        for value in el.attrib.values():
            if "ASJC" not in value:
                tokens.add(value.rsplit("/", 1)[-1])
                tokens.update(re.findall(r"\d{5,}", value))
                tokens.update(re.findall(r"partnerID=([^&]+)", value))
    return {t for t in tokens if len(t) >= 4}


def assert_nothing_survives(original: bytes, sanitised: bytes) -> None:
    """Raise if any replaced value, id or URL tail of ``original`` is in ``sanitised``.

    Only the replaced surface of the output (text of replaced elements and
    attribute values, ASJC subject URLs excluded) is searched, so pass-through
    values such as ``Journal`` or a year cannot cause false alarms.
    """
    surface = [
        el.text or ""
        for el in ET.fromstring(sanitised).iter()
        if _tag_name(el.tag) in _LEAVES and _tag_name(el.tag) not in _PASSED
    ] + [v for el in ET.fromstring(sanitised).iter() for v in el.attrib.values() if "ASJC" not in v]
    haystack = "\n".join(surface)
    leaked = sorted(t for t in _tokens(original) if t in haystack)
    if leaked:
        raise AssertionError(f"{len(leaked)} original value(s) survive in the sanitised RDF")


def write_rdf_fixture(
    source: Path,
    destination: Path,
) -> None:
    """Sanitise ``source`` into ``destination``; write only after every check passed."""
    raw = source.read_bytes()
    clean = sanitise_rdf(raw)
    assert_nothing_survives(raw, clean)
    atomic_write_bytes(destination, clean)
