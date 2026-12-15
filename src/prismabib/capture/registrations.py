"""Reviewer registration of a candidate as a record (ADR 0029, ADR 0032, ADR 0033 Decision 4).

A registration is a Layer 2 event in ``decisions/registrations.jsonl`` written through
:class:`~prismabib.log.AppendOnlyLog`. Three kinds exist: ``register`` (a named reviewer),
``reverse`` (a named reviewer, with a reason from a closed set) and ``supersede`` (written only
by the loader, when a Scopus record now holds the same paper, ADR 0029 section 6).

Every business rule that ADR 0029 section 5 assigns to the writer is enforced here, and the
checks that read the log run inside :meth:`~prismabib.log.AppendOnlyLog.append_if` so the check
and the append share one exclusive lock. :func:`derive_registration` is the single derivation of
the ``registered_records`` columns from the stored OpenAlex body; the writer uses it to refuse and
the loader uses it as its backstop, so the two cannot drift.

A registration has a **route** (ADR 0050): ``manual_search`` (the default, ADR 0029) or
``citation_search``. A citation-search registration names its direction, seed record and round;
it may classify a ``preprint``, ``dissertation`` or ``report`` (classification map version 2), may
lack a DOI when it was matched on title and year, may come from a sealed Semantic Scholar
response when OpenAlex does not hold the paper, and may duplicate a Scopus record that the
automated set removed by subject area only. A manual registration behaves, and is written, byte
for byte as before.

ADR 0051 adds a **type fallback** on the citation route: a work OpenAlex holds with a missing or
unmapped ``type`` takes its doc type from the Semantic Scholar paper with the same DOI or arXiv id
(a sealed response the event names in ``type_payload_ref``), else from its primary source's type
(classification map version 3). The event records how the type was obtained in ``type_source``.

This module never imports the screening-decision log class, never writes Layer 0, and never
touches ``records``.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Annotated, Any, Final, Literal, cast

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    RootModel,
    field_serializer,
    field_validator,
    model_validator,
)

from prismabib.capture.candidates import (
    CandidateLog,
    CandidateView,
    DoiCorrectionEvent,
    near_matches,
    normalise_doi,
    normalise_title,
    title_match,
)
from prismabib.capture.layout import (
    OPENALEX_DIRNAME,
    RUN_MANIFEST_FILENAME,
    SEMANTIC_SCHOLAR_DIRNAME,
    is_sealed,
)
from prismabib.capture.manifest import OpenAlexRequest, OpenAlexRunManifest
from prismabib.capture.semantic_scholar import read_s2_response
from prismabib.errors import LogError, PrismabibError, ValidationError
from prismabib.ids import IdFactory, MonotonicUlidFactory
from prismabib.log import AppendOnlyLog
from prismabib.openalex_map import (
    CITATION_MAP_V2,
    FALLBACK_MAP_VERSIONS,
    KNOWN_MAPS,
    MANUAL_MAP_VERSION,
    MAP_VERSION,
    ClassificationRefusal,
    map_provenance,
    primary_topic_to_subject_area,
    s2_types_to_fallback_doc_type,
    source_type_to_fallback_doc_type,
    source_type_to_venue_type,
    type_crossref_to_fallback_doc_type,
    work_type_to_doc_type,
)
from prismabib.project import Project
from prismabib.sources import semantic_scholar as s2
from prismabib.sources.openalex import (
    OpenAlexWork,
    authorships_to_fields,
    parse_work,
    rebuild_abstract,
    topics_to_keywords,
)

#: ADR 0050: a ``register`` event that uses a route, source or citation field is version 2.
#: Every other event (a manual registration, a reversal, a supersede) is still written as
#: version 1, so a project that never uses the route keeps the same bytes. Both versions load.
CURRENT_REGISTRATION_SCHEMA_VERSION: Final = 2
LEGACY_REGISTRATION_SCHEMA_VERSION: Final = 1
ACCEPTED_REGISTRATION_SCHEMA_VERSIONS: Final = frozenset(
    {LEGACY_REGISTRATION_SCHEMA_VERSION, CURRENT_REGISTRATION_SCHEMA_VERSION}
)
REGISTRATIONS_FILENAME: Final = "registrations.jsonl"
RECORD_ID_PREFIX: Final = "registered:"

MatchRule = Literal["doi", "title_year", "near_confirmed"]
Route = Literal["manual_search", "citation_search"]
Direction = Literal["backward", "forward"]
Source = Literal["openalex", "semantic_scholar"]
#: ADR 0051: how a citation-route OpenAlex registration's doc type was obtained.
TypeSource = Literal[
    "openalex", "semantic_scholar", "openalex_source_type", "openalex_type_crossref"
]
TYPE_SOURCES: Final[tuple[str, ...]] = (
    "openalex",
    "semantic_scholar",
    "openalex_source_type",
    "openalex_type_crossref",
)
ROUTES: Final[tuple[str, ...]] = ("manual_search", "citation_search")
DIRECTIONS: Final[tuple[str, ...]] = ("backward", "forward")
#: ADR 0050: citation searching runs at most three rounds.
MAX_ROUND: Final = 3
ReversalReason = Literal["wrong_doi", "wrong_title", "duplicate_of_scopus", "not_eligible", "other"]
#: ADR 0033 Decision 4: the closed set. ``other`` requires a non-empty ``note``.
REVERSAL_REASONS: Final[tuple[str, ...]] = (
    "wrong_doi",
    "wrong_title",
    "duplicate_of_scopus",
    "not_eligible",
    "other",
)
#: The select fields a body must have been requested with (ADR 0032 deviation vi).
REQUIRED_SELECT_FIELDS: Final = frozenset({"type", "primary_location", "primary_topic"})


class RegistrationRefusal(PrismabibError):
    """The writer (or the loader backstop) refused a registration; nothing was written."""


# -- events ------------------------------------------------------------------------------------


def _none(value: object) -> bool:
    return value is None


class PayloadAddress(BaseModel):
    """Where the work sits in Layer 0 (ADR 0031 ``PayloadRef`` form: file, line 0, work id).

    ``file`` is POSIX and relative to ``raw/``, so the event is the same on every machine. The
    work id is the OpenAlex id, or for a Semantic Scholar response (ADR 0050) the ``paperId``;
    exactly one of the two is present.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    file: str
    line: Literal[0] = 0
    openalex_id: str | None = Field(default=None, exclude_if=_none)
    semantic_scholar_id: str | None = Field(default=None, exclude_if=_none)

    @model_validator(mode="after")
    def _one_work_id(self) -> PayloadAddress:
        if (self.openalex_id is None) == (self.semantic_scholar_id is None):
            raise ValueError("exactly one of openalex_id and semantic_scholar_id is required")
        return self


class _Base(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    event_id: str
    schema_version: int = LEGACY_REGISTRATION_SCHEMA_VERSION
    ts: datetime
    project: str

    @field_validator("schema_version")
    @classmethod
    def _known_version(cls, value: int) -> int:
        if value not in ACCEPTED_REGISTRATION_SCHEMA_VERSIONS:
            raise ValueError(f"unsupported schema_version {value}")
        return value

    @field_validator("event_id", "project")
    @classmethod
    def _nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value

    @field_validator("ts")
    @classmethod
    def _aware_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("ts must be timezone-aware")
        return value.astimezone(UTC)

    @field_serializer("ts", when_used="json")
    def _serialize_ts(self, value: datetime) -> str:
        return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class _Reviewed(_Base):
    """An event a named reviewer wrote."""

    reviewer: str

    @field_validator("reviewer")
    @classmethod
    def _reviewer_named(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("reviewer must not be blank")
        return value


class RegisterEvent(_Reviewed):
    """A reviewer registers one resolved candidate as a record (ADR 0029 section 2, ADR 0050).

    The ADR 0050 fields are optional and left out of the written line while unset, so a manual
    registration is written exactly as before: ``route`` (absent means ``manual_search``),
    ``direction``, ``seed_record_id``, ``round``, ``source`` (absent means ``openalex``) and
    ``scopus_excluded_duplicate``. An event that sets any of them is schema version 2. ADR 0051
    adds ``type_source`` (absent means ``openalex``) and ``type_payload_ref`` (the sealed
    Semantic Scholar response the type was borrowed from), both on ``citation_search`` only.
    """

    action: Literal["register"] = "register"
    record_id: str
    candidate_id: str
    match_rule: MatchRule
    source_level: Literal[4]
    source_payload_ref: PayloadAddress
    source_payload_sha256: str
    doi: str | None = Field(default=None, exclude_if=_none)
    subject_map_version: str
    subject_map_sha256: str
    route: Route = Field(default="manual_search", exclude_if=lambda v: v == "manual_search")
    direction: Direction | None = Field(default=None, exclude_if=_none)
    seed_record_id: str | None = Field(default=None, exclude_if=_none)
    round: int | None = Field(default=None, exclude_if=_none)
    source: Source = Field(default="openalex", exclude_if=lambda v: v == "openalex")
    scopus_excluded_duplicate: str | None = Field(default=None, exclude_if=_none)
    type_source: TypeSource = Field(default="openalex", exclude_if=lambda v: v == "openalex")
    type_payload_ref: PayloadAddress | None = Field(default=None, exclude_if=_none)

    @model_validator(mode="after")
    def _route_rules(self) -> RegisterEvent:
        if self.record_id != RECORD_ID_PREFIX + self.event_id:
            raise ValueError(f"record_id must be exactly {RECORD_ID_PREFIX!r} + event_id")
        citation = self.route == "citation_search"
        if not (self.doi or "").strip():
            if not citation:
                raise ValueError("a registration requires a DOI")
            if self.match_rule == "doi":
                raise ValueError(
                    "a registration without a DOI needs match rule title_year or near_confirmed"
                )
        cited = (self.direction, self.seed_record_id, self.round)
        if citation:
            if None in cited or not (self.seed_record_id or "").strip():
                raise ValueError(
                    "a citation_search registration requires direction, seed_record_id and round"
                )
            if not 1 <= cast(int, self.round) <= MAX_ROUND:
                raise ValueError(f"round must be 1 to {MAX_ROUND}")
        else:
            if any(v is not None for v in cited):
                raise ValueError("direction, seed_record_id and round are refused on manual_search")
            if self.source != "openalex":
                raise ValueError("a semantic_scholar source is allowed only on citation_search")
            if self.scopus_excluded_duplicate is not None:
                raise ValueError("scopus_excluded_duplicate is allowed only on citation_search")
        self._type_rules(citation)
        id_source = (
            "openalex" if self.source_payload_ref.openalex_id is not None else "semantic_scholar"
        )
        if id_source != self.source:
            raise ValueError(f"a {self.source} registration must name a {self.source} work id")
        wanted = (
            CURRENT_REGISTRATION_SCHEMA_VERSION if citation else LEGACY_REGISTRATION_SCHEMA_VERSION
        )
        if self.schema_version != wanted:
            raise ValueError(f"a {self.route} register event is schema_version {wanted}")
        return self

    def _type_rules(self, citation: bool) -> None:
        """ADR 0051: ``type_source`` and ``type_payload_ref`` (citation route, OpenAlex source)."""
        if self.type_source == "openalex" and self.type_payload_ref is None:
            return
        if not citation:
            raise ValueError("type_source and type_payload_ref are allowed only on citation_search")
        if self.source != "openalex":
            raise ValueError("a type fallback applies only to a registration from OpenAlex")
        if self.subject_map_version not in FALLBACK_MAP_VERSIONS:
            raise ValueError(
                f"a type fallback needs classification map version {MAP_VERSION}, not "
                f"{self.subject_map_version}"
            )
        borrowed = self.type_source == "semantic_scholar"
        if borrowed != (self.type_payload_ref is not None):
            raise ValueError(
                "type_payload_ref is required with type_source semantic_scholar, and refused "
                "otherwise"
            )
        ref = self.type_payload_ref
        if ref is not None and ref.semantic_scholar_id is None:
            raise ValueError("type_payload_ref must name a Semantic Scholar paperId")


class ReverseEvent(_Reviewed):
    """A reviewer removes a registration it names (ADR 0029 section 7)."""

    action: Literal["reverse"] = "reverse"
    reverses: str
    reason: ReversalReason
    note: str | None = None

    @model_validator(mode="after")
    def _other_needs_a_note(self) -> ReverseEvent:
        if self.reason == "other" and not (self.note or "").strip():
            raise ValueError("reason 'other' requires a non-empty note")
        return self


class SupersedeEvent(_Base):
    """The loader removes a registration because a Scopus record now holds the paper (section 6)."""

    action: Literal["supersede"] = "supersede"
    reverses: str
    scopus_record_id: str
    match_rule: Literal["doi", "title_year"]
    actor: Literal["system"] = "system"

    @field_validator("scopus_record_id")
    @classmethod
    def _scopus_prefix(cls, value: str) -> str:
        # The field name is ADR 0029's; mode openalex also supersedes by an openalex_records id.
        if not value.startswith(("scopus:", "openalex:")):
            raise ValueError("scopus_record_id must begin 'scopus:' or 'openalex:'")
        return value


_AnyEvent = Annotated[RegisterEvent | ReverseEvent | SupersedeEvent, Field(discriminator="action")]


class RegistrationRecord(RootModel[_AnyEvent]):
    """One line of ``registrations.jsonl``: a ``register``, ``reverse`` or ``supersede`` event."""


def registration_log(path: Path) -> AppendOnlyLog[RegistrationRecord]:
    """The registration log over ``path``, on the shared append-only machinery (ADR 0024).

    It reads schema versions 1 and 2 (ADR 0050).
    """
    return AppendOnlyLog(
        path,
        model=RegistrationRecord,
        current_schema_version=CURRENT_REGISTRATION_SCHEMA_VERSION,
        accepted_schema_versions=ACCEPTED_REGISTRATION_SCHEMA_VERSIONS,
        event_id=lambda record: record.root.event_id,
        noun="registration",
        event_description="registration",
        recovery_hint="register_candidate",
        writer_name="the registration writer",
        labour="human registration",
    )


def load_registration_events(path: Path) -> list[RegisterEvent | ReverseEvent | SupersedeEvent]:
    """Every event in ``path`` (empty when the file does not exist; the file is not created)."""
    if not path.is_file():
        return []
    return [record.root for record in registration_log(path).load()]


def active_registrations(
    events: Sequence[RegisterEvent | ReverseEvent | SupersedeEvent],
) -> list[RegisterEvent]:
    """The ``register`` events no ``reverse`` or ``supersede`` names, sorted by ``event_id``.

    Raises:
        LogError: If a ``reverse``/``supersede`` names something that is not a ``register``
            event (a hand edit; the writer cannot produce it).
    """
    registers = {e.event_id: e for e in events if isinstance(e, RegisterEvent)}
    removed: set[str] = set()
    for event in events:
        if isinstance(event, ReverseEvent | SupersedeEvent):
            if event.reverses not in registers:
                raise LogError(
                    f"{event.action} {event.event_id!r} names {event.reverses!r}, "
                    "which is not a register event in the log"
                )
            removed.add(event.reverses)
    return [registers[i] for i in sorted(registers) if i not in removed]


# -- reading the stored body (shared by writer and loader) ---------------------------------------


@dataclass(frozen=True)
class StoredResponse:
    """One sealed OpenAlex response, read back from Layer 0."""

    file: str
    sha256: str
    works: list[dict[str, Any]]


def read_response(raw_dir: Path, file: str) -> StoredResponse:
    """Read ``raw/<file>`` (``openalex/<run>/response-NNNN.jsonl``) and check it can back a record.

    Raises:
        RegistrationRefusal: If the body is missing, is not in a sealed OpenAlex run, was captured
            before the select amendment, is not a 200, or does not match its manifest digest.
    """
    parts = PurePosixPath(file).parts
    if len(parts) != 3 or parts[0] != OPENALEX_DIRNAME or ".." in parts or "\\" in file:
        raise RegistrationRefusal(f"payload file {file!r} is not openalex/<run>/response-N.jsonl")
    run_dir = raw_dir / parts[0] / parts[1]
    path = run_dir / parts[2]
    if not path.is_file():
        raise RegistrationRefusal(f"the referenced OpenAlex body {file!r} is missing from Layer 0")
    if not is_sealed(run_dir):
        raise RegistrationRefusal(f"{file!r} is not in a sealed OpenAlex run")
    try:
        manifest = OpenAlexRunManifest.model_validate_json(
            (run_dir / RUN_MANIFEST_FILENAME).read_text(encoding="utf-8")
        )
    except ValueError as exc:
        raise RegistrationRefusal(f"the manifest of {parts[1]} is unreadable: {exc}") from exc
    request: OpenAlexRequest | None = next(
        (r for r in manifest.requests if r.file == parts[2]), None
    )
    if request is None:
        raise RegistrationRefusal(f"{file!r} is not named by its run's manifest")
    if request.http_status != 200:
        raise RegistrationRefusal(f"{file!r} is an HTTP {request.http_status} response, not a body")
    if not set(request.api_view.split(",")) >= REQUIRED_SELECT_FIELDS:
        raise RegistrationRefusal(
            f"{file!r} was captured before the select amendment: its select {request.api_view!r} "
            f"lacks {sorted(REQUIRED_SELECT_FIELDS - set(request.api_view.split(',')))} "
            "(ADR 0032 Decision 2). Re-capture the OpenAlex lookup with the amended select."
        )
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if digest != request.sha256:
        raise RegistrationRefusal(f"{file!r} does not match its manifest digest")
    text = data.decode("utf-8").strip()
    try:
        body: Any = json.loads(text) if text else {}
    except (ValueError, RecursionError) as exc:
        raise RegistrationRefusal(f"{file!r} is not valid JSON: {exc}") from exc
    if isinstance(body, dict) and isinstance(body.get("results"), list):
        works = [w for w in body["results"] if isinstance(w, dict)]
    elif isinstance(body, dict) and "id" in body:
        works = [body]
    else:
        works = []
    return StoredResponse(file=file, sha256=digest, works=works)


@dataclass(frozen=True)
class DerivedRegistration:
    """The ``registered_records`` inputs, derived from the stored body (ADR 0032 Decision 2).

    ``doi`` is ``None`` only for a DOI-less citation-search registration, ``subject_code`` only on
    that route (a Semantic Scholar paper, or an OpenAlex work whose topic the map cannot place:
    the route applies no subject test), and exactly one of ``openalex_id`` and
    ``semantic_scholar_id`` is set (ADR 0050).
    """

    openalex_id: str | None
    doi: str | None
    title: str
    abstract: str | None
    year: int
    doc_type: str
    venue_type: str
    venue_name: str
    subject_code: str | None
    source: Source = "openalex"
    semantic_scholar_id: str | None = None
    arxiv_id: str | None = None
    type_source: TypeSource = "openalex"
    type_paper_id: str | None = None


#: The DOI prefix arXiv registers its preprints under (``10.48550/arxiv.<id>``).
_ARXIV_DOI_PREFIX: Final = "10.48550/arxiv."


def arxiv_id_from_doi(doi: str | None) -> str | None:
    """The arXiv id an arXiv DOI names (``10.48550/arxiv.2101.00001`` gives ``2101.00001``)."""
    if doi and doi.lower().startswith(_ARXIV_DOI_PREFIX):
        return doi[len(_ARXIV_DOI_PREFIX) :].lower() or None
    return None


def _map_version(route: str) -> str:
    return MAP_VERSION if route == "citation_search" else MANUAL_MAP_VERSION


def _require_identity(parsed: OpenAlexWork, route: str) -> tuple[str, int]:
    """Refuse a work with no DOI (manual route), OpenAlex id, title or publication year.

    Returns the checked ``(title, publication_year)``.
    """
    if not parsed.doi and route != "citation_search":
        raise RegistrationRefusal("the source work has no DOI; a registration requires one")
    if not isinstance(parsed.openalex_id, str) or not parsed.openalex_id:
        raise RegistrationRefusal("the source work has no OpenAlex id")
    if not isinstance(parsed.title, str) or not parsed.title.strip():
        raise RegistrationRefusal("the source work has no title")
    if parsed.publication_year is None:
        raise RegistrationRefusal("the source work has no publication_year")
    return parsed.title, parsed.publication_year


def _openalex_venue(
    work: Mapping[str, Any], version: str, *, any_location: bool = False
) -> tuple[str, str]:
    """``(venue_type, venue_name)`` of the work's primary source (ADR 0032 Decision 5).

    With ``any_location`` (the citation route under map version 3, ADR 0051) a work whose
    primary location has no source takes the first of its ``locations`` that has one.
    """
    source = _work_source(work, any_location=any_location)
    venue_type = source_type_to_venue_type(source.get("type"), version=version)
    name = source.get("display_name")
    venue_name = name.strip() if isinstance(name, str) else ""
    if not venue_name:
        raise RegistrationRefusal(
            f"venue_name (primary_location.source.display_name) is {name!r}: missing or empty "
            "after strip() (ADR 0032 Decision 5)"
        )
    return venue_type, venue_name


def _openalex_subject(work: Mapping[str, Any], version: str, route: str) -> str | None:
    """The ASJC code of the primary topic; ``None`` on the citation route when unmapped."""
    topic = work.get("primary_topic")
    try:
        return primary_topic_to_subject_area(
            topic if isinstance(topic, Mapping) else None, version=version
        ).code
    except ClassificationRefusal:
        if route != "citation_search":
            raise
        return None


#: An ``arxiv.org/abs/<id>`` or ``/pdf/<id>`` address: a new-style id (``2101.00001``) or an
#: old-style one (``hep-th/9901001``, ``math.GT/0309136``), an optional version and ``.pdf``,
#: then nothing but a query or fragment.
_ARXIV_URL: Final = re.compile(
    r"arxiv\.org/(?:abs|pdf)/(?P<id>[0-9]{4}\.[0-9]{4,5}|[a-z][a-z-]*(?:\.[a-z]{2})?/[0-9]{7})"
    r"(?:v[0-9]+)?(?:\.pdf)?/?(?:[?#].*)?$",
    re.IGNORECASE,
)


def _locations(work: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """``primary_location`` then every entry of ``locations``, in OpenAlex order."""
    found: list[Mapping[str, Any]] = []
    primary = work.get("primary_location")
    if isinstance(primary, Mapping):
        found.append(primary)
    others = work.get("locations")
    if isinstance(others, list):
        found += [loc for loc in others if isinstance(loc, Mapping)]
    return found


def work_arxiv_id(work: Mapping[str, Any]) -> str | None:
    """The arXiv id of an OpenAlex work: from its arXiv DOI, else from any location (ADR 0051).

    A location names an arXiv id when its ``landing_page_url`` or ``pdf_url`` is an
    ``arxiv.org/abs/<id>`` or ``arxiv.org/pdf/<id>`` address (a version suffix is dropped).
    """
    from_doi = arxiv_id_from_doi(parse_work(work).doi or None)
    if from_doi is not None:
        return from_doi
    for location in _locations(work):
        for key in ("landing_page_url", "pdf_url"):
            url = location.get(key)
            match = _ARXIV_URL.search(url) if isinstance(url, str) else None
            if match:
                return match["id"].lower()
    return None


def _work_source(work: Mapping[str, Any], *, any_location: bool) -> Mapping[str, Any]:
    """The work's source: ``primary_location.source``, else (``any_location``) the first of
    ``locations`` that has one (ADR 0051); ``{}`` when there is none."""
    locations = _locations(work)
    primary = work.get("primary_location")
    candidates = locations if any_location else [primary] if isinstance(primary, Mapping) else []
    for location in candidates:
        source = location.get("source")
        if isinstance(source, Mapping) and source:
            return source
    return {}


def s2_paper_for_work(
    doi: str | None, arxiv_id: str | None, papers: Sequence[Mapping[str, Any]]
) -> Mapping[str, Any] | None:
    """The one Semantic Scholar paper with the work's DOI or arXiv id, or ``None`` (ADR 0051).

    A paper matches when its ``externalIds.DOI`` equals the work's DOI, or its
    ``externalIds.ArXiv`` (or the arXiv id its DOI names) equals the work's arXiv id. A paper
    with no ``paperId`` is never a match, and two different papers matching is no match.
    """
    found: dict[str, Mapping[str, Any]] = {}
    for paper in papers:
        external = paper.get("externalIds")
        external = external if isinstance(external, Mapping) else {}
        paper_doi = normalise_doi(_text(external.get("DOI")) or None)
        paper_arxiv = _text(external.get("ArXiv")).lower() or arxiv_id_from_doi(paper_doi)
        paper_id = _text(paper.get("paperId"))
        if paper_id and (
            (doi is not None and paper_doi == doi)
            or (arxiv_id is not None and paper_arxiv == arxiv_id)
        ):
            found[paper_id] = paper
    return next(iter(found.values())) if len(found) == 1 else None


def _publication_types(paper: Mapping[str, Any]) -> list[str]:
    raw = paper.get("publicationTypes")
    return [t for t in raw if isinstance(t, str)] if isinstance(raw, list) else []


def _fallback_doc_type(
    work: Mapping[str, Any],
    version: str,
    type_paper: Mapping[str, Any] | None,
    refusal: ClassificationRefusal,
) -> tuple[str, TypeSource, str | None]:
    """ADR 0051: the doc type of a citation-route work whose OpenAlex ``type`` the map refuses.

    Tries (a) the Semantic Scholar paper's publication types, (b) the OpenAlex source type
    (primary location, else the first location with a source), then (c) ``type_crossref``.
    Returns ``(doc_type, type_source, paperId or None)``.

    Raises:
        ClassificationRefusal: When none applies; the message names every attempt.
    """
    if type_paper is not None:
        types = _publication_types(type_paper)
        borrowed = s2_types_to_fallback_doc_type(types, version=version)
        if borrowed is not None:
            return borrowed, "semantic_scholar", _text(type_paper.get("paperId")) or None
        s2_attempt = f"Semantic Scholar publicationTypes {types!r} are not in the fallback"
    else:
        s2_attempt = "Semantic Scholar holds no paper with the work's DOI or arXiv id"
    source_type = _work_source(work, any_location=True).get("type")
    source_type = source_type if isinstance(source_type, str) else None
    has_arxiv = work_arxiv_id(work) is not None
    from_source = source_type_to_fallback_doc_type(
        source_type, has_arxiv_id=has_arxiv, version=version
    )
    if from_source is not None:
        return from_source, "openalex_source_type", None
    crossref = work.get("type_crossref")
    crossref = crossref if isinstance(crossref, str) else None
    from_crossref = type_crossref_to_fallback_doc_type(crossref, version=version)
    if from_crossref is not None:
        return from_crossref, "openalex_type_crossref", None
    raise ClassificationRefusal(
        f"{refusal}; {s2_attempt}; OpenAlex source type {source_type!r} "
        f"({'with' if has_arxiv else 'without'} an arXiv id) is not in the source-type "
        f"fallback; OpenAlex type_crossref {crossref!r} is not in the type_crossref fallback "
        f"(classification map version {version})"
    )


def type_fallback_needed(work: Mapping[str, Any]) -> bool:
    """Whether a citation-route work's OpenAlex ``type`` is missing or unmapped under the
    current map, so its doc type would come from the fallback (ADR 0051)."""
    try:
        work_type_to_doc_type(cast(str, work.get("type")), version=MAP_VERSION)
    except ClassificationRefusal:
        return True
    return False


def classify_work(
    work: Mapping[str, Any],
    *,
    route: str = "manual_search",
    version: str | None = None,
    type_paper: Mapping[str, Any] | None = None,
) -> DerivedRegistration:
    """Derive every input from one raw OpenAlex work; anything the map cannot cover is a refusal.

    Args:
        work: The raw OpenAlex work.
        route: ``manual_search`` (classification map version 1, a DOI required) or
            ``citation_search`` (version 3; a DOI-less work allowed; a topic the map cannot
            place leaves the subject empty, because the route applies no subject test).
        version: The classification map version to apply; defaults to the route's current one.
            The loader passes the version the event names, so a version 2 event is derived
            under version 2 (no type fallback).
        type_paper: ADR 0051: the Semantic Scholar paper with the work's DOI or arXiv id, whose
            publication type a citation-route work with no usable OpenAlex ``type`` borrows.

    Raises:
        ClassificationRefusal: For a ``type``, source type or subfield outside the map (the
            message names the input and value exactly as the map does). On the citation route
            under version 3 a refused ``type`` is first passed to the type fallback, and the
            refusal names all three attempts.
        RegistrationRefusal: For a missing DOI (manual route), title, year or venue name.
    """
    version = _map_version(route) if version is None else version
    parsed = parse_work(work)
    title, year = _require_identity(parsed, route)
    doi = parsed.doi or None
    type_source: TypeSource = "openalex"  # the OpenAlex `type` itself
    type_paper_id: str | None = None
    try:
        # The map refuses any value outside it, a missing type included, naming input and value
        # (`type None is not in classification map version 1`, ADR 0032 Decision 3).
        doc_type = work_type_to_doc_type(cast(str, work.get("type")), version=version)
    except ClassificationRefusal as refusal:
        if route != "citation_search" or version not in FALLBACK_MAP_VERSIONS:
            raise
        doc_type, type_source, type_paper_id = _fallback_doc_type(
            work, version, type_paper, refusal
        )
    any_location = route == "citation_search" and version in FALLBACK_MAP_VERSIONS
    venue_type, venue_name = _openalex_venue(work, version, any_location=any_location)
    subject = _openalex_subject(work, version, route)
    return DerivedRegistration(
        openalex_id=parsed.openalex_id,
        doi=doi,
        title=title,
        abstract=rebuild_abstract(parsed.abstract_inverted_index),
        year=year,
        doc_type=doc_type,
        venue_type=venue_type,
        venue_name=venue_name,
        subject_code=subject,
        arxiv_id=arxiv_id_from_doi(doi),
        type_source=type_source,
        type_paper_id=type_paper_id,
    )


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _s2_year(paper: Mapping[str, Any]) -> int | None:
    year = paper.get("year")
    if isinstance(year, int) and not isinstance(year, bool):
        return year
    date = _text(paper.get("publicationDate"))
    return int(date[:4]) if len(date) >= 4 and date[:4].isdigit() else None


def classify_s2_paper(paper: Mapping[str, Any]) -> DerivedRegistration:
    """Derive every input from one raw Semantic Scholar paper (ADR 0050, Implementation 12).

    Mirrors :func:`classify_work` through the tables of
    :mod:`prismabib.sources.semantic_scholar`: identity ``paperId``; DOI from
    ``externalIds.DOI``; arXiv id from ``externalIds.ArXiv``; ``year``, else the year of
    ``publicationDate``; doc type from ``publicationTypes`` (a paper with no mapped type but an
    arXiv id is a preprint); venue from ``journal.name``, ``venue``, ``publicationVenue.name``,
    then ``arXiv`` when only an arXiv id exists. No subject area, no language.

    Raises:
        ClassificationRefusal: For a paper with no mapped publication type and no arXiv id.
        RegistrationRefusal: For a missing ``paperId``, title, year or venue.
    """
    paper_id = _text(paper.get("paperId"))
    if not paper_id:
        raise RegistrationRefusal("the Semantic Scholar paper has no paperId")
    title = _text(paper.get("title"))
    if not title:
        raise RegistrationRefusal("the Semantic Scholar paper has no title")
    year = _s2_year(paper)
    if year is None:
        raise RegistrationRefusal("the Semantic Scholar paper has no year or publicationDate")
    external = paper.get("externalIds")
    external = external if isinstance(external, Mapping) else {}
    doi = normalise_doi(_text(external.get("DOI")) or None)
    arxiv = _text(external.get("ArXiv")).lower() or arxiv_id_from_doi(doi)
    raw_types = paper.get("publicationTypes")
    types = [t for t in raw_types if isinstance(t, str)] if isinstance(raw_types, list) else []
    mapped = next((t for t in s2.PUBLICATION_TYPE_PRECEDENCE if t in types), None)
    if mapped is not None:
        doc_type = s2.PUBLICATION_TYPE_TO_DOC_TYPE[mapped]
    elif arxiv:
        doc_type = s2.ARXIV_DOC_TYPE
    else:
        raise ClassificationRefusal(
            f"publicationTypes {types!r} is not in the Semantic Scholar table version "
            f"{s2.S2_MAP_VERSION}, and the paper has no arXiv id"
        )
    journal = paper.get("journal")
    publication_venue = paper.get("publicationVenue")
    names = (
        _text(journal.get("name")) if isinstance(journal, Mapping) else "",
        _text(paper.get("venue")),
        _text(publication_venue.get("name")) if isinstance(publication_venue, Mapping) else "",
        s2.ARXIV_VENUE_NAME if arxiv else "",
    )
    venue_name = next((n for n in names if n), "")
    if not venue_name:
        raise RegistrationRefusal(
            "the Semantic Scholar paper has no venue (journal.name, venue, "
            "publicationVenue.name) and no arXiv id (ADR 0032 Decision 5)"
        )
    abstract = _text(paper.get("abstract")) or None
    return DerivedRegistration(
        openalex_id=None,
        doi=doi,
        title=title,
        abstract=abstract,
        year=year,
        doc_type=doc_type,
        venue_type=s2.DOC_TYPE_TO_VENUE_TYPE[doc_type],
        venue_name=venue_name,
        subject_code=None,
        source="semantic_scholar",
        semantic_scholar_id=paper_id,
        arxiv_id=arxiv or None,
    )


def _s2_paper(raw_dir: Path, event: RegisterEvent) -> tuple[str, dict[str, Any]]:
    """The sealed response digest and the paper a Semantic Scholar ``register`` event names."""
    ref = event.source_payload_ref
    try:
        response = read_s2_response(raw_dir, ref.file)
    except PrismabibError as exc:
        raise RegistrationRefusal(str(exc)) from exc
    paper = next((p for p in response.papers if p.get("paperId") == ref.semantic_scholar_id), None)
    if paper is None:
        raise RegistrationRefusal(f"{ref.file!r} holds no paper {ref.semantic_scholar_id!r}")
    return response.sha256, paper


def _openalex_work(raw_dir: Path, event: RegisterEvent) -> tuple[str, dict[str, Any]]:
    ref = event.source_payload_ref
    response = read_response(raw_dir, ref.file)
    work = next((w for w in response.works if w.get("id") == ref.openalex_id), None)
    if work is None:
        raise RegistrationRefusal(f"{ref.file!r} holds no work {ref.openalex_id!r}")
    return response.sha256, work


def derive_registration(raw_dir: Path, event: RegisterEvent) -> DerivedRegistration:
    """Derive a ``register`` event's columns from the body it references (the loader backstop).

    Raises:
        LogError: If the event names a classification-map version or digest this code does not
            hold, or one its route and source do not use (ADR 0032 Decision 3, ADR 0050).
        RegistrationRefusal, ClassificationRefusal: As :func:`read_response` and
            :func:`classify_work`, plus a digest, work-id or DOI mismatch.
    """
    pair = (event.subject_map_version, event.subject_map_sha256)
    if event.source == "semantic_scholar":
        expected = {(s2.S2_MAP_VERSION, s2.S2_MAP_SHA256)}
    elif event.route == "citation_search":
        expected = {(v, KNOWN_MAPS[v]) for v in (CITATION_MAP_V2, MAP_VERSION)}
    else:
        expected = {(MANUAL_MAP_VERSION, KNOWN_MAPS[MANUAL_MAP_VERSION])}
    if pair not in expected:
        held = sorted(KNOWN_MAPS)
        raise LogError(
            f"register {event.event_id!r} names classification map version "
            f"{event.subject_map_version!r} / {event.subject_map_sha256!r}, which this code "
            f"does not hold for a {event.route} registration from {event.source} (it holds "
            f"versions {', '.join(held)} and {s2.S2_MAP_VERSION})"
        )
    if event.source == "semantic_scholar":
        sha256, paper = _s2_paper(raw_dir, event)
        derived = classify_s2_paper(paper)
    else:
        sha256, work = _openalex_work(raw_dir, event)
        type_paper = _type_paper(raw_dir, event, work)
        derived = classify_work(
            work, route=event.route, version=event.subject_map_version, type_paper=type_paper
        )
    if sha256 != event.source_payload_sha256:
        raise RegistrationRefusal(
            f"{event.source_payload_ref.file!r} no longer matches the registered digest"
        )
    if derived.doi != event.doi:
        raise RegistrationRefusal(f"the stored work's DOI {derived.doi!r} is not {event.doi!r}")
    if derived.type_source != event.type_source:
        raise RegistrationRefusal(
            f"the stored work's doc type comes from {derived.type_source}, but the event "
            f"records type_source {event.type_source}"
        )
    return derived


def _type_paper(
    raw_dir: Path, event: RegisterEvent, work: Mapping[str, Any]
) -> Mapping[str, Any] | None:
    """The Semantic Scholar paper an event's ``type_payload_ref`` names (ADR 0051), or ``None``."""
    ref = event.type_payload_ref
    if ref is None:
        return None
    try:
        response = read_s2_response(raw_dir, ref.file)
    except PrismabibError as exc:
        raise RegistrationRefusal(str(exc)) from exc
    paper = s2_paper_for_work(parse_work(work).doi or None, work_arxiv_id(work), response.papers)
    if paper is None or paper.get("paperId") != ref.semantic_scholar_id:
        raise RegistrationRefusal(
            f"{ref.file!r} holds no paper {ref.semantic_scholar_id!r} with the work's DOI or "
            "arXiv id"
        )
    return paper


@dataclass(frozen=True)
class RegisteredValues:
    """The authors, affiliation names and keywords of a registration's own body.

    Each is a JSON array of text in source order, or ``None`` when the body lacks the field
    (stored as NULL and read as ``unavailable``; ADR 0041 Decision 3, "Registered values"). A
    Semantic Scholar body gives authors only (ADR 0050).
    """

    authors_json: str | None
    affiliations_json: str | None
    keywords_json: str | None


def _as_json(values: Sequence[str]) -> str | None:
    return json.dumps(list(values), ensure_ascii=False, separators=(",", ":")) if values else None


def derive_registered_values(raw_dir: Path, event: RegisterEvent) -> RegisteredValues:
    """Derive a ``register`` event's three JSON columns from the body it references.

    Uses the functions the OpenAlex loader uses (``authorships_to_fields`` and
    ``topics_to_keywords``), so a registered value and a record's level-4 value cannot drift.
    A Semantic Scholar paper gives ``authors[].name`` and nothing else.

    Raises:
        RegistrationRefusal: As :func:`read_response`, or if the body holds no such work.
    """
    if event.source == "semantic_scholar":
        _, paper = _s2_paper(raw_dir, event)
        authors = paper.get("authors")
        names = [
            _text(a.get("name"))
            for a in (authors if isinstance(authors, list) else [])
            if isinstance(a, Mapping) and _text(a.get("name"))
        ]
        return RegisteredValues(
            authors_json=_as_json(names), affiliations_json=None, keywords_json=None
        )
    _, work = _openalex_work(raw_dir, event)
    parsed = parse_work(work)
    people = authorships_to_fields(parsed)
    return RegisteredValues(
        authors_json=_as_json(people.authors),
        affiliations_json=_as_json(people.affiliations),
        keywords_json=_as_json([t.name for t in topics_to_keywords(parsed)]),
    )


# -- the writer ----------------------------------------------------------------------------------

_default_ids: IdFactory = MonotonicUlidFactory()


def _utc_now() -> datetime:
    return datetime.now(UTC)


def matching_works(
    candidate: CandidateView, rule: str, works: Sequence[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The works that satisfy ``rule`` for ``candidate`` (ADR 0029 section 1)."""
    found: list[dict[str, Any]] = []
    for work in works:
        parsed = parse_work(work)
        if _matches(candidate, rule, parsed.doi, parsed.title or "", parsed.publication_year):
            found.append(work)
    return found


def matching_s2_papers(
    candidate: CandidateView, rule: str, papers: Sequence[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The Semantic Scholar papers that satisfy ``rule`` for ``candidate`` (same rules)."""
    found: list[dict[str, Any]] = []
    for paper in papers:
        external = paper.get("externalIds")
        doi = _text(external.get("DOI")) if isinstance(external, Mapping) else ""
        if _matches(
            candidate, rule, normalise_doi(doi or None), _text(paper.get("title")), _s2_year(paper)
        ):
            found.append(paper)
    return found


def _matches(
    candidate: CandidateView, rule: str, doi: str | None, title: str, year: int | None
) -> bool:
    if rule == "doi":
        return candidate.doi is not None and doi == candidate.doi
    if rule == "title_year":
        return candidate.doi is None and title_match(candidate.event, title, year)
    return bool(near_matches(candidate.event, [(title, year)]))


def _layer1_duplicates(project: Project, derived: DerivedRegistration) -> list[str]:
    """``records`` or ``openalex_records`` rows (Layer 1 as last built) holding the paper.

    A row matches on the DOI, on the OpenAlex work id (``openalex_records`` only), on the arXiv
    id an arXiv DOI names, or on normalised title and year. Sorted by record id.
    """
    if not project.db_path.is_file():
        return []
    from prismabib.store.db import connect

    connection = connect(project, read_only=True)
    try:
        rows = connection.execute(
            "SELECT record_id, doi, title, year, NULL FROM records "
            "UNION ALL SELECT record_id, doi, title, year, openalex_id FROM openalex_records"
        ).fetchall()
    finally:
        connection.close()
    key = normalise_title(derived.title)
    found: list[str] = []
    for record_id, doi, title, year, openalex_id in sorted(rows, key=lambda r: str(r[0])):
        row_doi = normalise_doi(doi) if doi else None
        if (
            (row_doi is not None and row_doi == derived.doi)
            or (openalex_id is not None and openalex_id == derived.openalex_id)
            or (derived.arxiv_id is not None and arxiv_id_from_doi(row_doi) == derived.arxiv_id)
            or (title and year == derived.year and normalise_title(title) == key)
        ):
            found.append(str(record_id))
    return found


def _scopus_duplicate(project: Project, derived: DerivedRegistration) -> str | None:
    """The first ``records`` or ``openalex_records`` row that holds the paper, or ``None``."""
    found = _layer1_duplicates(project, derived)
    return found[0] if found else None


def _subject_area_only(project: Project, duplicates: Sequence[str]) -> str | None:
    """The Scopus record a citation-search registration may duplicate (ADR 0050 Decision 6).

    Only when exactly one Layer 1 row holds the paper and the automated set excluded it under
    ``subject_area``; else ``None``. With two such rows the loader could exempt only the one
    the event names and would supersede the registration by the other, so that is refused.
    """
    from prismabib.prisma.engine import automated_exclusion_reasons

    reasons = automated_exclusion_reasons(project)
    if len(duplicates) == 1 and reasons.get(duplicates[0]) == "subject_area":
        return duplicates[0]
    return None


def _readable(raw_dir: Path, event: RegisterEvent) -> DerivedRegistration | None:
    """``event``'s derived columns, or ``None`` when its body cannot be read (DOI test still ran)."""
    try:
        return derive_registration(raw_dir, event)
    except (PrismabibError, OSError):
        return None


def _same_paper(
    active: RegisterEvent, other: DerivedRegistration | None, derived: DerivedRegistration
) -> bool:
    """Whether an active registration holds the paper ``derived`` describes (ADR 0050 Decision 4)."""
    ref = active.source_payload_ref
    if active.doi is not None and active.doi == derived.doi:
        return True
    if ref.openalex_id is not None and ref.openalex_id == derived.openalex_id:
        return True
    if (
        ref.semantic_scholar_id is not None
        and ref.semantic_scholar_id == derived.semantic_scholar_id
    ):
        return True
    if other is None:
        return False
    if other.doi is not None and other.doi == derived.doi:
        return True
    if other.arxiv_id is not None and other.arxiv_id == derived.arxiv_id:
        return True
    return other.year == derived.year and normalise_title(other.title) == normalise_title(
        derived.title
    )


@dataclass(frozen=True)
class CitationContext:
    """What a citation-search registration records about how the paper was found (ADR 0050).

    Attributes:
        direction: ``backward`` (the seed's references) or ``forward`` (works citing the seed).
        seed_record_id: The included record the paper was found from.
        round: 1 to 3; a round above 1 needs a seed that citation search itself registered.
    """

    direction: str
    seed_record_id: str
    round: int


def _check_citation(
    project: Project,
    citation: CitationContext,
    events: Sequence[RegisterEvent | ReverseEvent | SupersedeEvent],
) -> None:
    """Refuse a direction, round or seed the route does not allow (ADR 0050 Decision 4).

    Round 1 takes a seed that is not itself a citation-search registration; a round above 1
    takes a seed that is, registered in the round before it.
    """
    if citation.direction not in DIRECTIONS:
        raise RegistrationRefusal(
            f"direction {citation.direction!r} is not one of {', '.join(DIRECTIONS)}"
        )
    if not 1 <= citation.round <= MAX_ROUND:
        raise RegistrationRefusal(f"round {citation.round} is not 1 to {MAX_ROUND}")
    seed = citation.seed_record_id
    seed_rounds = {
        e.record_id: e.round for e in active_registrations(events) if e.route == "citation_search"
    }
    if citation.round == 1 and seed in seed_rounds:
        raise RegistrationRefusal(
            f"seed {seed!r} is a round {seed_rounds[seed]} citation-search registration, so a "
            f"paper found from it is round {(seed_rounds[seed] or 0) + 1}, not round 1"
        )
    if citation.round > 1 and seed_rounds.get(seed) != citation.round - 1:
        raise RegistrationRefusal(
            f"round {citation.round} needs a seed that citation search registered in round "
            f"{citation.round - 1} and that was then included; {seed!r} is not one"
        )
    from prismabib.prisma.engine import corpus

    if seed not in corpus(project):
        raise RegistrationRefusal(
            f"seed {seed!r} is not in the included set of the current snapshot"
        )


def register_candidate(
    project: Project,
    candidates: CandidateLog,
    *,
    candidate_id: str,
    reviewer: str,
    payload_file: str,
    match_rule: MatchRule,
    source_level: int = 4,
    confirmed_near: bool = False,
    citation: CitationContext | None = None,
    type_payload_file: str | None = None,
    now: Callable[[], datetime] = _utc_now,
    new_id: IdFactory = _default_ids,
) -> RegisterEvent:
    """Register one resolved candidate as a record, or refuse and write nothing.

    Args:
        project: The project (``raw/`` holds the body, ``decisions/`` the log).
        candidates: The candidate log the candidate was pasted into.
        candidate_id: The candidate to register.
        reviewer: The named reviewer. Required.
        payload_file: The sealed response under ``raw/``: ``openalex/<run>/response-NNNN.jsonl``,
            or on the citation-search route ``semanticscholar/<run>/response-NNNN.jsonl``.
        match_rule: ``doi``, ``title_year`` or ``near_confirmed``.
        source_level: The cascade level that resolved it; only 4 is registrable.
        confirmed_near: The reviewer's confirmation; ``near_confirmed`` is refused without it.
        citation: ``None`` for the ``manual_search`` route (ADR 0029); the direction, seed and
            round for the ``citation_search`` route (ADR 0050).
        type_payload_file: ADR 0051, citation route and OpenAlex payload only: a sealed
            Semantic Scholar response (``semanticscholar/<run>/response-NNNN.jsonl``) holding
            the paper with the work's DOI or arXiv id. Its publication type is used only when
            the work's OpenAlex ``type`` is missing or unmapped; the event then names it in
            ``type_payload_ref``.
        now: Clock, injected.
        new_id: ULID source, injected.

    Returns:
        The appended event.

    Raises:
        RegistrationRefusal: For every refusal of ADR 0029 section 5, ADR 0032 Decision 2-5 and
            ADR 0050.
        ClassificationRefusal: For a value the classification map does not cover.
        LogError: If the log fails its own checks.
    """
    _check_register_inputs(source_level, reviewer, match_rule, confirmed_near)
    candidate = next((v for v in candidates.view() if v.event.candidate_id == candidate_id), None)
    if candidate is None:
        raise RegistrationRefusal(f"unknown candidate {candidate_id!r}")
    route: Route = "manual_search" if citation is None else "citation_search"
    from_s2 = PurePosixPath(payload_file).parts[:1] == (SEMANTIC_SCHOLAR_DIRNAME,)
    if from_s2 and citation is None:
        raise RegistrationRefusal(
            "a Semantic Scholar response can back a citation_search registration only (ADR 0050)"
        )
    if type_payload_file is not None and (citation is None or from_s2):
        raise RegistrationRefusal(
            "a type payload applies only to a citation_search registration from OpenAlex (ADR 0051)"
        )
    if citation is not None:
        _check_citation(project, citation, load_registration_events(project.registrations_path))

    sha256, derived = _resolve(
        project, candidate, payload_file, match_rule, route, from_s2, type_payload_file
    )
    if citation is not None:
        _check_year_window(project, derived.year)
    excluded_duplicate = _refuse_duplicates(project, derived, citation)
    event_id = new_id()
    event = RegisterEvent(
        event_id=event_id,
        ts=now(),
        project=project.slug,
        record_id=RECORD_ID_PREFIX + event_id,
        candidate_id=candidate_id,
        reviewer=reviewer,
        match_rule=match_rule,
        source_level=4,
        source_payload_ref=PayloadAddress(
            file=payload_file,
            openalex_id=derived.openalex_id,
            semantic_scholar_id=derived.semantic_scholar_id,
        ),
        source_payload_sha256=sha256,
        doi=derived.doi,
        source=derived.source,
        **_route_fields(route, citation, from_s2, excluded_duplicate),
        **_type_fields(derived, type_payload_file),
    )
    registration_log(project.registrations_path).append_if(
        RegistrationRecord(event),
        _no_active_registration(project, candidate_id, derived, candidates, candidate.doi),
    )
    return event


def _check_year_window(project: Project, year: int) -> None:
    """Refuse a citation-search paper whose resolved year is outside the window (ADR 0050 D7).

    The automated set would leave it out of A without counting it, so equation 5 would fail.
    """
    window = project.criteria.temporal
    if not window.year_start <= year <= window.year_end:
        raise RegistrationRefusal(
            f"the resolved paper's year {year} is outside the temporal window "
            f"{window.year_start}-{window.year_end} of criteria.yaml"
        )


def _check_register_inputs(
    source_level: int, reviewer: str, match_rule: str, confirmed_near: bool
) -> None:
    """The refusals that need no file: level, reviewer and match rule (ADR 0029 section 5)."""
    if source_level in (1, 2, 3):
        raise RegistrationRefusal(
            f"level {source_level} resolves against a Scopus payload: the paper is already a "
            "Scopus record (duplicate); attach it under ADR 0028 Decision 4 instead"
        )
    if source_level != 4:
        raise RegistrationRefusal(f"source level {source_level} is not registrable; only level 4")
    if not reviewer.strip():
        raise RegistrationRefusal("a registration requires a named reviewer")
    if match_rule not in ("doi", "title_year", "near_confirmed"):
        raise RegistrationRefusal(f"unknown match rule {match_rule!r}")
    if match_rule == "near_confirmed" and not confirmed_near:
        raise RegistrationRefusal("a near match needs the reviewer's confirmation")


def _refuse_duplicates(
    project: Project, derived: DerivedRegistration, citation: CitationContext | None
) -> str | None:
    """Refuse a paper Layer 1 already holds, except (citation route) one excluded by subject only.

    Returns the Scopus record a citation registration may duplicate (ADR 0050 Implementation 5),
    or ``None``.
    """
    duplicates = _layer1_duplicates(project, derived)
    if not duplicates:
        return None
    excluded = _subject_area_only(project, duplicates) if citation is not None else None
    if excluded is None:
        duplicate = duplicates[0]
        raise RegistrationRefusal(
            f"the paper is already {'an OpenAlex' if duplicate.startswith('openalex:') else 'a Scopus'}"
            f" record ({duplicate}); a registration would duplicate it"
        )
    return excluded


def _route_fields(
    route: Route, citation: CitationContext | None, from_s2: bool, excluded_duplicate: str | None
) -> dict[str, Any]:
    """The schema version, map provenance and route fields of a new register event."""
    version, digest = (
        (s2.S2_MAP_VERSION, s2.S2_MAP_SHA256) if from_s2 else map_provenance(_map_version(route))
    )
    fields: dict[str, Any] = {
        "schema_version": LEGACY_REGISTRATION_SCHEMA_VERSION,
        "subject_map_version": version,
        "subject_map_sha256": digest,
        "route": route,
    }
    if citation is not None:
        fields.update(
            schema_version=CURRENT_REGISTRATION_SCHEMA_VERSION,
            direction=cast(Direction, citation.direction),
            seed_record_id=citation.seed_record_id,
            round=citation.round,
            scopus_excluded_duplicate=excluded_duplicate,
        )
    return fields


def _type_fields(derived: DerivedRegistration, type_payload_file: str | None) -> dict[str, Any]:
    """``type_source`` and ``type_payload_ref`` of a new register event (ADR 0051)."""
    if derived.type_source == "openalex":
        return {}
    fields: dict[str, Any] = {"type_source": derived.type_source}
    if derived.type_source == "semantic_scholar":
        fields["type_payload_ref"] = PayloadAddress(
            file=cast(str, type_payload_file), semantic_scholar_id=derived.type_paper_id
        )
    return fields


def _no_active_registration(
    project: Project,
    candidate_id: str,
    derived: DerivedRegistration,
    candidates: CandidateLog | None = None,
    candidate_doi: str | None = None,
) -> Callable[[Sequence[RegistrationRecord]], None]:
    """The ``append_if`` check: no active registration of this candidate or this paper, and
    (ADR 0051) the candidate's DOI is still the one the registration was resolved with."""

    def check(existing: Sequence[RegistrationRecord]) -> None:
        if candidates is not None and candidates.effective_doi(candidate_id) != candidate_doi:
            raise RegistrationRefusal(
                f"the DOI of candidate {candidate_id!r} was corrected while it was being "
                "registered; register it again"
            )
        for active in active_registrations([r.root for r in existing]):
            if active.candidate_id == candidate_id:
                raise RegistrationRefusal(
                    f"candidate {candidate_id!r} already has an active registration "
                    f"({active.record_id})"
                )
            quick = active.doi is not None and active.doi == derived.doi
            other = None if quick else _readable(project.raw_dir, active)
            if _same_paper(active, other, derived):
                raise RegistrationRefusal(
                    f"the paper already has an active registration ({active.record_id})"
                )

    return check


def _resolve(
    project: Project,
    candidate: CandidateView,
    payload_file: str,
    match_rule: str,
    route: str,
    from_s2: bool,
    type_payload_file: str | None = None,
) -> tuple[str, DerivedRegistration]:
    """The response digest and the one work (or paper) in it that satisfies ``match_rule``."""
    if from_s2:
        try:
            s2_response = read_s2_response(project.raw_dir, payload_file)
        except PrismabibError as exc:
            raise RegistrationRefusal(str(exc)) from exc
        matched = matching_s2_papers(candidate, match_rule, s2_response.papers)
        sha256 = s2_response.sha256
    else:
        response = read_response(project.raw_dir, payload_file)
        matched = matching_works(candidate, match_rule, response.works)
        sha256 = response.sha256
    if len(matched) != 1:
        raise RegistrationRefusal(
            f"candidate {candidate.event.candidate_id!r} is unresolved under {match_rule!r}: "
            f"{len(matched)} works in {payload_file!r} satisfy it (exactly one is required)"
        )
    if from_s2:
        return sha256, classify_s2_paper(matched[0])
    type_paper = None
    if type_payload_file is not None:
        try:
            type_response = read_s2_response(project.raw_dir, type_payload_file)
        except PrismabibError as exc:
            raise RegistrationRefusal(str(exc)) from exc
        work = matched[0]
        type_paper = s2_paper_for_work(
            parse_work(work).doi or None, work_arxiv_id(work), type_response.papers
        )
    return sha256, classify_work(matched[0], route=route, type_paper=type_paper)


def correct_candidate_doi(
    project: Project,
    candidates: CandidateLog,
    *,
    candidate_id: str,
    new_doi: str,
    reviewer: str,
    reason: str,
    old_doi: str | None = None,
    now: Callable[[], datetime] = _utc_now,
) -> DoiCorrectionEvent:
    """Correct the stored DOI of a candidate, or refuse and write nothing (ADR 0051).

    Args:
        project: The project (its registrations are checked).
        candidates: The candidate log.
        candidate_id: The candidate.
        new_doi: The correct DOI.
        reviewer: The named reviewer.
        reason: Why the stored DOI is wrong. Required.
        old_doi: The DOI being corrected; defaults to the candidate's effective DOI now. A
            stale value (the DOI changed since the reviewer looked) is refused.
        now: Clock, injected.

    Raises:
        ValidationError: For an unknown candidate, a candidate with no DOI (enrich it by
            pasting instead), a stale ``old_doi``, an unchanged DOI, a blank reviewer or reason.
        RegistrationRefusal: While the candidate has an active registration (reverse it first,
            ADR 0029).
    """
    current = next((v for v in candidates.view() if v.event.candidate_id == candidate_id), None)
    if current is None:
        raise ValidationError(f"unknown candidate {candidate_id!r}")
    if current.doi is None:
        raise ValidationError(
            f"candidate {candidate_id!r} has no DOI to correct; paste it with its DOI instead"
        )
    current_doi = current.doi

    def correct(
        events: Sequence[RegisterEvent | ReverseEvent | SupersedeEvent],
    ) -> DoiCorrectionEvent:
        def no_active_registration() -> None:
            active = next(
                (a for a in active_registrations(events) if a.candidate_id == candidate_id), None
            )
            if active is not None:
                raise RegistrationRefusal(
                    f"candidate {candidate_id!r} has an active registration "
                    f"({active.record_id}); reverse it first (ADR 0029)"
                )

        return candidates.correct_doi(
            candidate_id_=candidate_id,
            old_doi=old_doi if old_doi is not None else current_doi,
            new_doi=new_doi,
            reviewer=reviewer,
            reason=reason,
            corrected_at=now(),
            check=no_active_registration,
        )

    path = project.registrations_path
    if not path.is_file():  # no registration yet; do not create the log for a correction
        return correct([])
    # Hold the registration log for the whole correction, so no registration of this candidate
    # can be appended between the check and the write; the registration writer re-reads the
    # effective DOI under the same lock (`_no_active_registration`).
    with registration_log(path).exclusive_section() as records:
        return correct([r.root for r in records])


def reverse_registration(
    project: Project,
    *,
    reverses: str,
    reviewer: str,
    reason: str,
    note: str | None = None,
    now: Callable[[], datetime] = _utc_now,
    new_id: IdFactory = _default_ids,
) -> ReverseEvent:
    """Reverse an active registration, or refuse and write nothing (ADR 0029 section 7).

    Args:
        project: The project.
        reverses: The ``event_id`` of the ``register`` event (or its ``registered:`` record id).
        reviewer: The named reviewer. Required.
        reason: One of :data:`REVERSAL_REASONS`.
        note: Required (non-empty) when ``reason`` is ``other``.
        now: Clock, injected.
        new_id: ULID source, injected.

    Raises:
        RegistrationRefusal: For a reason outside the closed set, a missing reviewer or note, or a
            target that is unknown or already removed.
    """
    if reason not in REVERSAL_REASONS:
        raise RegistrationRefusal(
            f"reversal reason {reason!r} is not one of {', '.join(REVERSAL_REASONS)}"
        )
    if not reviewer.strip():
        raise RegistrationRefusal("a reversal requires a named reviewer")
    if reason == "other" and not (note or "").strip():
        raise RegistrationRefusal("reversal reason 'other' requires a non-empty note")
    target = reverses.removeprefix(RECORD_ID_PREFIX)
    event = ReverseEvent(
        event_id=new_id(),
        ts=now(),
        project=project.slug,
        reviewer=reviewer,
        reverses=target,
        reason=cast(ReversalReason, reason),  # checked against REVERSAL_REASONS above
        note=note if (note or "").strip() else None,  # a blank note is no note, GUI and CLI alike
    )
    _refuse_without_log(project, target)
    registration_log(project.registrations_path).append_if(
        RegistrationRecord(event), _require_active(target)
    )
    return event


def supersede_registration(
    project: Project,
    *,
    reverses: str,
    scopus_record_id: str,
    match_rule: Literal["doi", "title_year"],
    now: Callable[[], datetime] = _utc_now,
    new_id: IdFactory = _default_ids,
) -> SupersedeEvent:
    """Append a ``supersede`` event for an active registration (the loader's step, section 6)."""
    event = SupersedeEvent(
        event_id=new_id(),
        ts=now(),
        project=project.slug,
        reverses=reverses,
        scopus_record_id=scopus_record_id,
        match_rule=match_rule,
    )
    _refuse_without_log(project, reverses)
    registration_log(project.registrations_path).append_if(
        RegistrationRecord(event), _require_active(reverses)
    )
    return event


def _refuse_without_log(project: Project, target: str) -> None:
    """Refuse before opening the log, which would create an empty file for a refused call."""
    if not project.registrations_path.is_file():
        raise RegistrationRefusal(f"{target!r} is not an active registration (no registrations)")


def _require_active(target: str) -> Callable[[Sequence[RegistrationRecord]], None]:
    def check(existing: Sequence[RegistrationRecord]) -> None:
        if target not in {a.event_id for a in active_registrations([r.root for r in existing])}:
            raise RegistrationRefusal(f"{target!r} is not an active registration")

    return check


__all__ = [
    "ACCEPTED_REGISTRATION_SCHEMA_VERSIONS",
    "CURRENT_REGISTRATION_SCHEMA_VERSION",
    "DIRECTIONS",
    "LEGACY_REGISTRATION_SCHEMA_VERSION",
    "MAX_ROUND",
    "RECORD_ID_PREFIX",
    "REGISTRATIONS_FILENAME",
    "REQUIRED_SELECT_FIELDS",
    "REVERSAL_REASONS",
    "ROUTES",
    "TYPE_SOURCES",
    "CitationContext",
    "ClassificationRefusal",
    "DerivedRegistration",
    "PayloadAddress",
    "RegisterEvent",
    "RegistrationRecord",
    "RegistrationRefusal",
    "ReverseEvent",
    "StoredResponse",
    "SupersedeEvent",
    "active_registrations",
    "arxiv_id_from_doi",
    "classify_s2_paper",
    "classify_work",
    "correct_candidate_doi",
    "derive_registration",
    "load_registration_events",
    "matching_s2_papers",
    "matching_works",
    "read_response",
    "register_candidate",
    "registration_log",
    "reverse_registration",
    "s2_paper_for_work",
    "supersede_registration",
    "type_fallback_needed",
    "work_arxiv_id",
]
