"""Integration tests for the citation-search follow-up (ADR 0051; spec #550, tickets #551-#553).

Real filesystem and DuckDB, no network: OpenAlex runs are hand-built from the synthetic
``tests/fixtures/openalex/work_registration.json`` (as in ``test_citation_registrations``), and
Semantic Scholar and OpenAlex answers come from ``httpx.MockTransport`` stand-ins.

- #551: a citation-route work with no usable OpenAlex ``type`` is classified by the type
  fallback: (a) Semantic Scholar, (b) the OpenAlex source type, (c) ``type_crossref``.
- #552: ``manual-entry`` adds a missing abstract, authors or affiliations to a registered record.
- #553: a reviewer corrects the stored DOI of a candidate.
"""

from __future__ import annotations

import copy
import csv
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from prismabib.capture import registrations as registrations_module
from prismabib.capture.candidates import CandidateLog, DoiCorrectionEvent
from prismabib.capture.citation_batch import register_batch
from prismabib.capture.manual import ManualEntryRefusal, add_manual_entry, reverse_manual_entry
from prismabib.capture.registrations import (
    PayloadAddress,
    RegisterEvent,
    RegistrationRefusal,
    correct_candidate_doi,
    load_registration_events,
    registration_log,
    reverse_registration,
    s2_paper_for_work,
    work_arxiv_id,
)
from prismabib.cli import app
from prismabib.config import Settings
from prismabib.errors import ValidationError
from prismabib.openalex_map import MAP_SHA256, MAP_V2_SHA256, ClassificationRefusal
from prismabib.project import Project
from prismabib.report.export import export_project
from prismabib.sources.openalex import _SELECT
from prismabib.store.load import build_store
from tests.integration.capture.test_citation_registrations import (
    CRITERIA,
    NOW,
    SEARCH_RUN,
    SEED,
    SELECT,
    Env,
    _back,
    _build,
    _capture_s2,
    _fwd,
    _ids,
    _include,
    _no_network,
    _openalex_holds_nothing,
    _refused,
    _s2_paper,
    _s2_transport,
    _scopus_entries,
    _work,
    _write_batch,
    _write_openalex,
)
from tests.prisma_helpers import write_criteria
from tests.store_helpers import write_sealed_openalex_run, write_sealed_run

runner = CliRunner()


@pytest.fixture
def env(tmp_path: Path) -> Env:
    """The corpus of ``test_citation_registrations`` (its fixture, rebuilt here)."""
    project = Project.init("cit", title="Citation search", root=tmp_path)
    write_criteria(project, CRITERIA)
    write_sealed_run(
        project.raw_dir, SEARCH_RUN, _scopus_entries(), started_at=datetime(2025, 1, 1, tzinfo=UTC)
    )
    _write_openalex(project)
    build_store(project, rebuild=True)
    _include(project, SEED)
    return Env(project, CandidateLog(project.root / "decisions" / "candidates.jsonl"))


FALLBACK_RUN = "20260201T000000Z-bbbbbbbb"
FALLBACK_PAYLOAD = f"openalex/{FALLBACK_RUN}/response-0000.jsonl"
NO_TYPE_DOI = "10.9999/notype.one"
NO_TYPE_TITLE = "A Synthetic Work Without A Type"


def _no_type(
    *,
    wid: str = "W20",
    doi: str | None = NO_TYPE_DOI,
    title: str = NO_TYPE_TITLE,
    source: dict[str, Any] | None = None,
    locations: list[dict[str, Any]] | None = None,
    type_crossref: str | None = None,
    work_type: Any = None,
) -> dict[str, Any]:
    """A 2024 work OpenAlex holds with ``type: null`` (or ``work_type``)."""
    work = _work(
        0,
        wid=wid,
        doi=doi,
        title=title,
        year=2024,
        work_type="article",
        source=source or {"display_name": "Journal of Untyped Things", "type": "journal"},
    )
    work["type"] = work_type
    work["locations"] = [work["primary_location"]] if locations is None else locations
    work["type_crossref"] = type_crossref
    return work


def _write_fallback_run(env: Env, works: list[dict[str, Any]], *, api_view: str = _SELECT) -> None:
    dois = [w["doi"].removeprefix("https://doi.org/").lower() for w in works if w.get("doi")]
    write_sealed_openalex_run(
        env.project.raw_dir,
        FALLBACK_RUN,
        [{"lookup": "doi_batch", "identifiers": dois, "works": works}],
        api_view=api_view,
    )


def _registered(env: Env, cid: str, **kwargs: Any) -> RegisterEvent:
    return env.register(cid, citation=_back(), payload_file=FALLBACK_PAYLOAD, **kwargs)


def _dumped(env: Env) -> dict[str, Any]:
    lines = env.project.registrations_path.read_text(encoding="utf-8").splitlines()
    return json.loads(lines[-1])


# -- #551: the type fallback ---------------------------------------------------------------------


@pytest.mark.integration
def test_manual_registration__work_with_no_type__is_still_refused(env: Env) -> None:
    """Guard: the manual route has no fallback."""
    _write_fallback_run(env, [_no_type()])
    cid = env.candidate(NO_TYPE_TITLE, 2024, NO_TYPE_DOI)

    _refused(
        env,
        ClassificationRefusal,
        r"^type None is not in classification map version 1$",
        lambda: env.register(cid, payload_file=FALLBACK_PAYLOAD),
    )


@pytest.mark.integration
def test_citation_registration__mapped_type__writes_no_type_fields(env: Env) -> None:
    """Guard: a work OpenAlex types is classified as before, and the event has no new key."""
    env.register(
        env.candidate("A Synthetic Thesis", 2021, "10.9999/synthetic.thesis"), citation=_back()
    )

    assert "type_source" not in _dumped(env) and "type_payload_ref" not in _dumped(env)


@pytest.mark.integration
def test_type_fallback__semantic_scholar_journal_article__registers_as_article(env: Env) -> None:
    _write_fallback_run(env, [_no_type()])
    paper = _s2_paper(
        paperId="s2typed01",
        externalIds={"DOI": NO_TYPE_DOI},
        title=NO_TYPE_TITLE,
        year=2024,
        publicationTypes=["JournalArticle"],
    )
    type_payload = _capture_s2(env, paper, doi=NO_TYPE_DOI)
    cid = env.candidate(NO_TYPE_TITLE, 2024, NO_TYPE_DOI)

    event = _registered(env, cid, type_payload_file=type_payload)

    assert (event.subject_map_version, event.subject_map_sha256) == ("3", MAP_SHA256)
    dumped = _dumped(env)
    assert dumped["type_source"] == "semantic_scholar"
    assert dumped["type_payload_ref"] == {
        "file": type_payload, "line": 0, "semantic_scholar_id": "s2typed01",
    }  # fmt: skip
    _build(env)
    assert env.rows("SELECT doc_type, venue_name, source FROM registered_records") == [
        ("article", "Journal of Untyped Things", "openalex")  # only the type is borrowed
    ]


@pytest.mark.integration
def test_type_fallback__semantic_scholar_types__conference_is_preferred(env: Env) -> None:
    _write_fallback_run(env, [_no_type()])
    paper = _s2_paper(
        paperId="s2typed02",
        externalIds={"DOI": NO_TYPE_DOI},
        title=NO_TYPE_TITLE,
        year=2024,
        publicationTypes=["JournalArticle", "Book", "Conference"],
    )
    type_payload = _capture_s2(env, paper, doi=NO_TYPE_DOI)

    _registered(
        env, env.candidate(NO_TYPE_TITLE, 2024, NO_TYPE_DOI), type_payload_file=type_payload
    )

    _build(env)
    assert env.rows("SELECT doc_type FROM registered_records") == [("conference paper",)]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("doi", "source", "doc_type"),
    [
        (NO_TYPE_DOI, {"display_name": "J Untyped", "type": "journal"}, "article"),
        (NO_TYPE_DOI, {"display_name": "Conf Untyped", "type": "conference"}, "conference paper"),
        ("10.48550/arxiv.2401.00009", {"display_name": "arXiv", "type": "repository"}, "preprint"),
    ],
)
def test_type_fallback__no_semantic_scholar_type__source_type_gives_the_doc_type(
    env: Env, doi: str, source: dict[str, Any], doc_type: str
) -> None:
    _write_fallback_run(env, [_no_type(doi=doi, source=source)])
    paper = _s2_paper(
        paperId="s2untyped", externalIds={"DOI": doi}, title=NO_TYPE_TITLE, year=2024,
        publicationTypes=["Book"],
    )  # fmt: skip
    type_payload = _capture_s2(env, paper, doi=doi)

    _registered(env, env.candidate(NO_TYPE_TITLE, 2024, doi), type_payload_file=type_payload)

    dumped = _dumped(env)
    assert dumped["type_source"] == "openalex_source_type"
    assert "type_payload_ref" not in dumped
    _build(env)
    assert env.rows("SELECT doc_type FROM registered_records") == [(doc_type,)]


@pytest.mark.integration
def test_type_fallback__no_primary_source__first_location_with_a_source_and_its_arxiv_id(
    env: Env,
) -> None:
    """Amendment 2: the source and the arXiv id come from ``locations`` (PubPub on arXiv)."""
    pubpub = {"is_oa": True, "landing_page_url": "https://example.invalid/pub", "source": None}
    arxiv = {
        "is_oa": True,
        "landing_page_url": "https://arxiv.org/abs/2405.01234v2",
        "source": {"display_name": "arXiv (Cornell University)", "type": "repository"},
    }
    work = _no_type(doi="10.21428/d82e957c.0001", locations=[pubpub, arxiv])
    work["primary_location"] = pubpub
    _write_fallback_run(env, [work])

    assert work_arxiv_id(work) == "2405.01234"
    _registered(env, env.candidate(NO_TYPE_TITLE, 2024, "10.21428/d82e957c.0001"))

    assert _dumped(env)["type_source"] == "openalex_source_type"
    _build(env)
    assert env.rows("SELECT doc_type, venue_type, venue_name FROM registered_records") == [
        ("preprint", "other", "arXiv (Cornell University)")
    ]


@pytest.mark.integration
def test_type_fallback__type_crossref__is_the_last_step(env: Env) -> None:
    """Amendment 3: ``proceedings-article`` gives a conference paper."""
    work = _no_type(
        source={"display_name": "ACM Digital Library", "type": "other"},
        type_crossref="proceedings-article",
    )
    _write_fallback_run(env, [work])

    _registered(env, env.candidate(NO_TYPE_TITLE, 2024, NO_TYPE_DOI))

    assert _dumped(env)["type_source"] == "openalex_type_crossref"
    _build(env)
    assert env.rows("SELECT doc_type FROM registered_records") == [("conference paper",)]


@pytest.mark.integration
def test_type_fallback__nothing_applies__refusal_names_every_attempt(env: Env) -> None:
    work = _no_type(
        work_type="libguides",
        source={"display_name": "Some Platform", "type": "metadata"},
        type_crossref="other",
    )
    _write_fallback_run(env, [work])
    cid = env.candidate(NO_TYPE_TITLE, 2024, NO_TYPE_DOI)

    _refused(
        env,
        ClassificationRefusal,
        r"^type 'libguides' is not in classification map version 3; Semantic Scholar holds no "
        r"paper with the work's DOI or arXiv id; OpenAlex source type 'metadata' \(without an "
        r"arXiv id\) is not in the source-type fallback; OpenAlex type_crossref 'other' is not "
        r"in the type_crossref fallback \(classification map version 3\)$",
        lambda: _registered(env, cid),
    )


@pytest.mark.integration
def test_type_fallback__type_payload_on_the_manual_route__is_refused(env: Env) -> None:
    _write_fallback_run(env, [_no_type()])
    cid = env.candidate(NO_TYPE_TITLE, 2024, NO_TYPE_DOI)

    _refused(
        env,
        RegistrationRefusal,
        "applies only to a citation_search registration from OpenAlex",
        lambda: env.register(
            cid, payload_file=FALLBACK_PAYLOAD, type_payload_file="semanticscholar/x/y.jsonl"
        ),
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"type_source": "openalex_source_type"}, "allowed only on citation_search"),
        (
            {"route": "citation_search", "direction": "backward", "seed_record_id": SEED,
             "round": 1, "schema_version": 2, "type_source": "semantic_scholar"},
            "type_payload_ref is required",
        ),
        (
            {"route": "citation_search", "direction": "backward", "seed_record_id": SEED,
             "round": 1, "schema_version": 2, "type_source": "openalex_source_type",
             "subject_map_version": "2", "subject_map_sha256": MAP_V2_SHA256},
            "needs classification map version 3",
        ),
        (
            {"route": "citation_search", "direction": "backward", "seed_record_id": SEED,
             "round": 1, "schema_version": 2, "type_source": "semantic_scholar",
             "type_payload_ref": PayloadAddress(file="f", openalex_id="W1")},
            "must name a Semantic Scholar paperId",
        ),
    ],
)  # fmt: skip
def test_register_event__type_fields__rules(overrides: dict[str, Any], message: str) -> None:
    fields: dict[str, Any] = {
        "event_id": "E1", "ts": NOW, "project": "p", "reviewer": "sh", "record_id": "registered:E1",
        "candidate_id": "c", "match_rule": "doi", "source_level": 4,
        "source_payload_ref": PayloadAddress(file="f", openalex_id="W1"),
        "source_payload_sha256": "0" * 64, "doi": "10.1/x",
        "subject_map_version": "3", "subject_map_sha256": MAP_SHA256,
    }  # fmt: skip
    fields.update(overrides)

    with pytest.raises(ValueError, match=message):
        RegisterEvent(**fields)


@pytest.mark.integration
def test_version_2_citation_event__still_loads_after_the_re_pin(env: Env) -> None:
    event = env.register(
        env.candidate("A Synthetic Thesis", 2021, "10.9999/synthetic.thesis"), citation=_back()
    )
    v2 = event.model_copy(update={"subject_map_version": "2", "subject_map_sha256": MAP_V2_SHA256})
    path = env.project.registrations_path
    path.write_text(v2.model_dump_json(exclude_defaults=False) + "\n", encoding="utf-8")
    registration_log(path).checksum_path.write_text(
        hashlib.sha256(path.read_bytes()).hexdigest() + "\n", encoding="utf-8"
    )

    _build(env)

    assert env.rows("SELECT record_id, doc_type FROM registered_records") == [
        (event.record_id, "dissertation")
    ]


@pytest.mark.integration
def test_loader__type_source_the_body_does_not_give__fails_the_build(env: Env) -> None:
    _write_fallback_run(env, [_no_type()])
    event = _registered(env, env.candidate(NO_TYPE_TITLE, 2024, NO_TYPE_DOI))
    forged = event.model_copy(update={"type_source": "openalex_type_crossref"})
    path = env.project.registrations_path
    path.write_text(forged.model_dump_json() + "\n", encoding="utf-8")
    registration_log(path).checksum_path.write_text(
        hashlib.sha256(path.read_bytes()).hexdigest() + "\n", encoding="utf-8"
    )

    with pytest.raises(Exception, match="records type_source openalex_type_crossref"):
        _build(env)


def _openalex_answers(
    works: list[dict[str, Any]], seen: list[httpx.Request]
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"meta": {"count": len(works)}, "results": works})

    return httpx.MockTransport(handler)


@pytest.mark.integration
def test_register_batch__no_type_works__fallback_through_semantic_scholar_and_arxiv_lookup(
    env: Env, tmp_path: Path
) -> None:
    """A body captured before ``locations`` is asked again; S2 is asked by DOI and by arXiv id."""
    plain = _no_type()
    arxiv = {
        "is_oa": True,
        "landing_page_url": "https://arxiv.org/abs/2408.16638",
        "source": {"display_name": "arXiv (Cornell University)", "type": "repository"},
    }
    acm_doi = "10.1145/synthetic.mmsports"
    acm = _no_type(
        wid="W21", doi=acm_doi, title="A Synthetic Sports Workshop Paper",
        source={"display_name": "ACM", "type": "other"},
    )  # fmt: skip
    acm["locations"] = [acm["primary_location"], arxiv]
    stale = copy.deepcopy(acm)
    del stale["locations"], stale["type_crossref"]
    _write_fallback_run(env, [plain, stale], api_view=SELECT)  # the select before ADR 0051
    papers = {
        NO_TYPE_DOI: _s2_paper(
            paperId="s2plain", externalIds={"DOI": NO_TYPE_DOI}, title=NO_TYPE_TITLE, year=2024,
            publicationTypes=["JournalArticle"],
        ),
    }  # fmt: skip
    by_arxiv = _s2_paper(
        paperId="s2acm", externalIds={"ArXiv": "2408.16638"}, title=acm["title"], year=2024,
        publicationTypes=["JournalArticle", "Book"],
    )  # fmt: skip
    s2_seen: list[httpx.Request] = []
    base = _s2_transport(papers, s2_seen)

    def s2(request: httpx.Request) -> httpx.Response:
        if "/paper/ARXIV:" in request.url.path:
            s2_seen.append(request)
            return httpx.Response(200, json=by_arxiv)
        return base.handle_request(request)

    oa_seen: list[httpx.Request] = []
    rows = [
        {"title": NO_TYPE_TITLE, "year": "2024", "doi": NO_TYPE_DOI, "seed_record_id": SEED,
         "direction": "backward", "round": "1"},
        {"title": acm["title"], "year": "2024", "doi": acm_doi, "seed_record_id": SEED,
         "direction": "forward", "round": "1"},
    ]  # fmt: skip

    result = register_batch(
        env.project,
        _write_batch(tmp_path / "chased.csv", rows),
        reviewer="sh",
        settings=Settings(),
        openalex_transport=_openalex_answers([plain, acm], oa_seen),
        s2_transport=httpx.MockTransport(s2),
        sleep=lambda _s: None,
        now=lambda: NOW,
        new_id=_ids(),
    )

    assert result.refused == []
    # Both bodies predate `locations`: one refresh request asks for both again.
    assert len(oa_seen) == 1
    assert sorted(r.url.path.split("/paper/", 1)[-1] for r in s2_seen) == sorted(
        ["DOI:10.9999/notype.one", "DOI:10.1145/synthetic.mmsports", "ARXIV:2408.16638"]
    )
    events = load_registration_events(env.project.registrations_path)
    assert [(e.doi, e.type_source) for e in events] == [
        (NO_TYPE_DOI, "semantic_scholar"),
        (acm_doi, "semantic_scholar"),
    ]
    _build(env)
    assert sorted(env.rows("SELECT doi, doc_type FROM registered_records")) == [
        (acm_doi, "article"),
        (NO_TYPE_DOI, "article"),
    ]


@pytest.mark.integration
def test_register_batch__no_type_and_nothing_applies__refused_file_names_the_attempts(
    env: Env, tmp_path: Path
) -> None:
    work = _no_type(source={"display_name": "Platform", "type": "metadata"})
    _write_fallback_run(env, [work])
    rows = [
        {"title": NO_TYPE_TITLE, "year": "2024", "doi": NO_TYPE_DOI, "seed_record_id": SEED,
         "direction": "backward", "round": "1"},
    ]  # fmt: skip

    result = register_batch(
        env.project,
        _write_batch(tmp_path / "chased.csv", rows),
        reviewer="sh",
        settings=Settings(),
        openalex_transport=httpx.MockTransport(_openalex_holds_nothing),
        s2_transport=_s2_transport({}),
        sleep=lambda _s: None,
        now=lambda: NOW,
        new_id=_ids(),
    )

    assert result.registered == []
    with (tmp_path / "chased.csv.refused.csv").open(encoding="utf-8") as handle:
        (refused,) = list(csv.DictReader(handle))
    assert refused["reason"] == (
        "type None is not in classification map version 3; Semantic Scholar holds no paper "
        "with the work's DOI or arXiv id; OpenAlex source type 'metadata' (without an arXiv "
        "id) is not in the source-type fallback; OpenAlex type_crossref None is not in the "
        "type_crossref fallback (classification map version 3)"
    )


# -- #552: manual entry on registered records ----------------------------------------------------


def _abstractless(env: Env) -> RegisterEvent:
    """A citation registration whose OpenAlex body has no abstract (and no authors)."""
    work = _no_type(work_type="article")
    work["abstract_inverted_index"] = None
    _write_fallback_run(env, [work])
    event = _registered(env, env.candidate(NO_TYPE_TITLE, 2024, NO_TYPE_DOI))
    _build(env)
    return event


def _provenance(env: Env, record_id: str, field: str) -> tuple[Any, ...]:
    (row,) = env.rows(
        f"SELECT {field}_source, {field}_level, {field}_outcome, {field}_payload_ref "
        "FROM records_all WHERE record_id = ?",
        record_id,
    )
    return row


@pytest.mark.integration
def test_manual_entry__registered_record_without_abstract__is_folded_at_level_5(env: Env) -> None:
    event = _abstractless(env)
    assert env.rows(
        "SELECT abstract_outcome, authors_outcome, affiliations_outcome FROM registered_records"
    ) == [("unavailable", "unavailable", "unavailable")]

    entry = add_manual_entry(
        env.project,
        record_id=event.record_id,
        field="abstract",
        value="An abstract found in an open repository.",
        reviewer="sh",
    )
    _build(env)

    ref = f"decisions/manual_entries.jsonl#{entry.event_id}"
    assert _provenance(env, event.record_id, "abstract") == ("manual", 5, "value", ref)
    assert env.rows("SELECT abstract FROM records_all WHERE record_id = ?", event.record_id) == [
        ("An abstract found in an open repository.",)
    ]
    exported = export_project(env.project)
    with (exported.root / "records.csv").open(encoding="utf-8") as handle:
        row = next(r for r in csv.DictReader(handle) if r["record_id"] == event.record_id)
    assert (row["abstract_source"], row["abstract_level"]) == ("manual", "5")

    with pytest.raises(ManualEntryRefusal, match="is not unavailable in the store"):
        add_manual_entry(
            env.project, record_id=event.record_id, field="abstract", value="x", reviewer="sh"
        )
    reverse_manual_entry(env.project, reverses=entry.event_id, reviewer="sh", reason="wrong_value")
    _build(env)
    assert _provenance(env, event.record_id, "abstract") == ("unavailable", 0, "unavailable", None)


@pytest.mark.integration
def test_manual_entry__registered_authors_and_affiliations__fill_the_json_columns(
    env: Env,
) -> None:
    event = _abstractless(env)

    add_manual_entry(
        env.project, record_id=event.record_id, field="authors", value="Lee, Ann\nChen, Bo",
        reviewer="sh",
    )  # fmt: skip
    add_manual_entry(
        env.project, record_id=event.record_id, field="affiliations",
        value="Uni A; Madrid; Spain", reviewer="sh",
    )  # fmt: skip
    _build(env)

    assert env.rows("SELECT authors_json, affiliations_json FROM registered_records") == [
        ('["Lee, Ann","Chen, Bo"]', '["Uni A"]')
    ]
    assert _provenance(env, event.record_id, "authors")[:3] == ("manual", 5, "value")


@pytest.mark.integration
def test_manual_entry__field_the_registered_record_has__is_refused(env: Env) -> None:
    event = env.register(
        env.candidate("A Synthetic Thesis", 2021, "10.9999/synthetic.thesis"), citation=_back()
    )
    _build(env)

    with pytest.raises(ManualEntryRefusal, match=r"abstract of .* is not unavailable"):
        add_manual_entry(
            env.project, record_id=event.record_id, field="abstract", value="x", reviewer="sh"
        )
    assert not env.project.manual_entries_path.exists()


@pytest.mark.integration
def test_manual_entry__on_a_reversed_registration__is_orphaned_and_not_folded(env: Env) -> None:
    event = _abstractless(env)
    add_manual_entry(
        env.project, record_id=event.record_id, field="abstract", value="Typed.", reviewer="sh"
    )
    reverse_registration(env.project, reverses=event.event_id, reviewer="sh", reason="not_eligible")

    stats = build_store(env.project, rebuild=True)

    assert stats.provenance_report["manual_orphaned"] == 1
    assert env.rows("SELECT count(*) FROM records_all WHERE record_id = ?", event.record_id) == [
        (0,)
    ]


@pytest.mark.integration
def test_manual_entry_cli__accepts_a_registered_record_id(env: Env) -> None:
    event = _abstractless(env)

    result = runner.invoke(
        app,
        [
            "manual-entry", "cit", event.record_id, "abstract", "--value", "Typed.",
            "--reviewer", "sh", "--root", str(env.project.root.parent),
        ],
    )  # fmt: skip

    assert result.exit_code == 0, result.output
    assert "scopus:, openalex: or registered:" in runner.invoke(
        app, ["manual-entry", "--help"]
    ).output.replace("\n", " ")


# -- #553: correcting a candidate's DOI ----------------------------------------------------------

WRONG_DOI = "10.9999/synthetic.thesis.wrong"
RIGHT_DOI = "10.9999/synthetic.thesis"


@pytest.mark.integration
def test_correct_doi__changes_the_effective_doi_and_the_batch_row_registers(
    env: Env, tmp_path: Path
) -> None:
    cid = env.candidate("A Synthetic Thesis", 2021, WRONG_DOI)
    rows = [
        {"title": "A Synthetic Thesis", "year": "2021", "doi": RIGHT_DOI, "seed_record_id": SEED,
         "direction": "backward", "round": "1"},
    ]  # fmt: skip

    event = correct_candidate_doi(
        env.project, env.candidates, candidate_id=cid, new_doi=RIGHT_DOI, reviewer="sh",
        reason="the reference list printed a wrong DOI", now=lambda: NOW,
    )  # fmt: skip
    result = register_batch(
        env.project,
        _write_batch(tmp_path / "chased.csv", rows),
        reviewer="sh",
        settings=Settings(),
        openalex_transport=httpx.MockTransport(_openalex_holds_nothing),
        s2_transport=_s2_transport({}),
        sleep=lambda _s: None,
        now=lambda: NOW,
        new_id=_ids(),
    )

    assert (event.old_doi, event.new_doi) == (WRONG_DOI, RIGHT_DOI)
    assert env.candidates.effective_doi(cid) == RIGHT_DOI
    assert result.refused == []
    (registered,) = load_registration_events(env.project.registrations_path)
    assert isinstance(registered, RegisterEvent)
    assert (registered.doi, registered.match_rule) == (RIGHT_DOI, "doi")


def _correction_files(env: Env) -> tuple[bytes | None, ...]:
    path = env.candidates.correction_path
    sidecar = path.with_name(path.name + ".sha256")
    return tuple(p.read_bytes() if p.exists() else None for p in (path, sidecar))


@pytest.mark.integration
@pytest.mark.parametrize(
    ("kwargs", "exc", "message"),
    [
        ({"new_doi": WRONG_DOI}, ValidationError, "different from the current one"),
        ({"old_doi": "10.9999/stale"}, ValidationError, "is now '10.9999/synthetic.thesis.wrong'"),
        ({"reason": "  "}, ValidationError, "must not be blank"),
        ({"reviewer": ""}, ValidationError, "must not be blank"),
    ],
)
def test_correct_doi__bad_input__is_refused_and_writes_nothing(
    env: Env, kwargs: dict[str, Any], exc: type[Exception], message: str
) -> None:
    cid = env.candidate("A Synthetic Thesis", 2021, WRONG_DOI)
    before = _correction_files(env)
    call: dict[str, Any] = {"new_doi": RIGHT_DOI, "reviewer": "sh", "reason": "wrong DOI"}
    call.update(kwargs)

    with pytest.raises(exc, match=message):
        correct_candidate_doi(env.project, env.candidates, candidate_id=cid, **call)

    assert _correction_files(env) == before
    assert env.candidates.effective_doi(cid) == WRONG_DOI


@pytest.mark.integration
def test_correct_doi__candidate_with_an_active_registration__is_refused(env: Env) -> None:
    cid = env.candidate("A Synthetic Thesis", 2021, RIGHT_DOI)
    env.register(cid, citation=_fwd())

    with pytest.raises(RegistrationRefusal, match="has an active registration"):
        correct_candidate_doi(
            env.project, env.candidates, candidate_id=cid, new_doi="10.9999/other",
            reviewer="sh", reason="r",
        )  # fmt: skip

    assert env.candidates.load_corrections() == []
    assert env.candidates.effective_doi(cid) == RIGHT_DOI


@pytest.mark.integration
def test_correct_doi__cli_and_export__record_old_and_new_doi(env: Env) -> None:
    cid = env.candidate("A Synthetic Thesis", 2021, WRONG_DOI)
    before = export_project(env.project)
    assert not (before.root / "candidate_doi_corrections.csv").exists()  # guard: no correction

    result = runner.invoke(
        app,
        [
            "candidates", "correct-doi", "cit", cid, "--doi", f"https://doi.org/{RIGHT_DOI}",
            "--reason", "wrong DOI in the reference list", "--reviewer", "sh",
            "--root", str(env.project.root.parent),
        ],
    )  # fmt: skip

    assert result.exit_code == 0, result.output
    assert f"{WRONG_DOI} -> {RIGHT_DOI}" in result.output
    (event,) = env.candidates.load_corrections()
    assert isinstance(event, DoiCorrectionEvent)
    exported = export_project(env.project)
    with (exported.root / "candidate_doi_corrections.csv").open(encoding="utf-8") as handle:
        (row,) = list(csv.DictReader(handle))
    assert (row["candidate_id"], row["old_doi"], row["new_doi"], row["reason"]) == (
        cid, WRONG_DOI, RIGHT_DOI, "wrong DOI in the reference list",
    )  # fmt: skip


@pytest.mark.integration
def test_correct_doi__unknown_or_doi_less_candidate__is_refused(env: Env) -> None:
    cid = env.candidate("A Synthetic Thesis", 2021)

    with pytest.raises(ValidationError, match="unknown candidate"):
        correct_candidate_doi(
            env.project, env.candidates, candidate_id="nope", new_doi=RIGHT_DOI, reviewer="sh",
            reason="r",
        )  # fmt: skip
    with pytest.raises(ValidationError, match="has no DOI to correct"):
        correct_candidate_doi(
            env.project, env.candidates, candidate_id=cid, new_doi=RIGHT_DOI, reviewer="sh",
            reason="r",
        )  # fmt: skip


# -- the edges of each path ------------------------------------------------------------------------


@pytest.mark.unit
def test_register_event__type_fallback_on_a_semantic_scholar_registration__is_refused() -> None:
    with pytest.raises(ValueError, match="applies only to a registration from OpenAlex"):
        RegisterEvent(
            event_id="E1", ts=NOW, project="p", reviewer="sh", record_id="registered:E1",
            candidate_id="c", match_rule="doi", source_level=4,
            source_payload_ref=PayloadAddress(file="f", semantic_scholar_id="S1"),
            source_payload_sha256="0" * 64, doi="10.1/x", subject_map_version="3",
            subject_map_sha256=MAP_SHA256, route="citation_search", direction="backward",
            seed_record_id=SEED, round=1, schema_version=2, source="semantic_scholar",
            type_source="openalex_source_type",
        )  # fmt: skip


@pytest.mark.integration
def test_type_fallback__unreadable_type_payload__is_refused(env: Env) -> None:
    _write_fallback_run(env, [_no_type()])
    cid = env.candidate(NO_TYPE_TITLE, 2024, NO_TYPE_DOI)

    _refused(
        env,
        RegistrationRefusal,
        "is missing from Layer 0",
        lambda: _registered(
            env,
            cid,
            type_payload_file="semanticscholar/20260101T000000Z-cccccccc/response-0000.jsonl",
        ),
    )


def _rewrite(env: Env, event: RegisterEvent) -> None:
    path = env.project.registrations_path
    path.write_text(event.model_dump_json() + "\n", encoding="utf-8")
    registration_log(path).checksum_path.write_text(
        hashlib.sha256(path.read_bytes()).hexdigest() + "\n", encoding="utf-8"
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    ("ref", "message"),
    [
        ("semanticscholar/20260101T000000Z-cccccccc/response-0000.jsonl", "missing from Layer 0"),
        (None, "holds no paper 'someone-else'"),
    ],
)
def test_loader__type_payload_ref_that_does_not_hold_the_paper__fails_the_build(
    env: Env, ref: str | None, message: str
) -> None:
    _write_fallback_run(env, [_no_type()])
    paper = _s2_paper(
        paperId="s2typed01", externalIds={"DOI": NO_TYPE_DOI}, title=NO_TYPE_TITLE, year=2024,
        publicationTypes=["JournalArticle"],
    )  # fmt: skip
    type_payload = _capture_s2(env, paper, doi=NO_TYPE_DOI)
    event = _registered(
        env, env.candidate(NO_TYPE_TITLE, 2024, NO_TYPE_DOI), type_payload_file=type_payload
    )
    address = PayloadAddress(file=ref or type_payload, semantic_scholar_id="someone-else")
    _rewrite(env, event.model_copy(update={"type_payload_ref": address}))

    with pytest.raises(Exception, match=message):
        _build(env)


@pytest.mark.integration
def test_correct_doi__log_level_unknown_candidate__is_refused_and_writes_nothing(env: Env) -> None:
    with pytest.raises(ValidationError, match="unknown candidate 'nope'"):
        env.candidates.correct_doi(
            candidate_id_="nope", old_doi=WRONG_DOI, new_doi=RIGHT_DOI, reviewer="sh",
            reason="r", corrected_at=NOW,
        )  # fmt: skip

    assert not env.candidates.correction_path.exists()


@pytest.mark.integration
def test_manual_entry__store_built_before_adr_0051__says_to_rebuild(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    import duckdb

    from prismabib.capture import manual

    class _OldStore:
        def execute(self, *_args: Any) -> Any:
            raise duckdb.BinderException('Referenced column "abstract_outcome" not found')

        def close(self) -> None:
            pass

    monkeypatch.setattr(manual, "connect", lambda *_a, **_k: _OldStore())

    with pytest.raises(ManualEntryRefusal, match=r"run `prismabib build cit --rebuild` first"):
        add_manual_entry(
            env.project, record_id="registered:E1", field="abstract", value="x", reviewer="sh"
        )


@pytest.mark.integration
def test_manual_entry__registered_field_the_body_supplies__is_superseded_not_folded(
    env: Env,
) -> None:
    """A hand-written entry for a field the registration's body has (the writer refuses it)."""
    from prismabib.models import ManualEntry, ManualRecord, manual_entries_log

    event = env.register(
        env.candidate("A Synthetic Thesis", 2021, "10.9999/synthetic.thesis"), citation=_back()
    )
    entry = ManualEntry(
        event_id="01MANUAL000000000000000001", ts=NOW, project="cit", reviewer="sh",
        record_id=event.record_id, field="abstract", value="Typed over the body.",
    )  # fmt: skip
    manual_entries_log(env.project.manual_entries_path).write_event(ManualRecord(entry))

    stats = build_store(env.project, rebuild=True)

    assert stats.provenance_report["manual_superseded"] == 1
    assert _provenance(env, event.record_id, "abstract")[:3] == ("openalex", 4, "value")


@pytest.mark.integration
def test_s2_capture__arxiv_id_asked_once__a_second_plan_sends_nothing(env: Env) -> None:
    from prismabib.capture.semantic_scholar import (
        capture_semantic_scholar,
        plan_semantic_scholar,
    )

    assert plan_semantic_scholar(env.project, arxiv_ids=[" 2408.16638 "]) == [
        ("arxiv", "2408.16638", None)
    ]
    paper = _s2_paper(paperId="s2acm", externalIds={"ArXiv": "2408.16638"})

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/paper/ARXIV:2408.16638")
        return httpx.Response(200, json=paper)

    capture_semantic_scholar(
        env.project, arxiv_ids=["2408.16638"], settings=Settings(),
        transport=httpx.MockTransport(handler), sleep=lambda _s: None,
    )  # fmt: skip

    assert plan_semantic_scholar(env.project, arxiv_ids=["2408.16638"]) == []


@pytest.mark.unit
@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"schema_version": 2}, "unsupported schema_version 2"),
        ({"new_doi": " "}, "doi must not be blank"),
        ({"corrected_at": datetime(2026, 12, 15)}, "corrected_at must be timezone-aware"),  # noqa: DTZ001
    ],
)
def test_doi_correction_event__invalid_fields__are_refused(
    overrides: dict[str, Any], message: str
) -> None:
    fields: dict[str, Any] = {
        "candidate_id": "c", "old_doi": WRONG_DOI, "new_doi": RIGHT_DOI, "reviewer": "sh",
        "reason": "r", "corrected_at": NOW,
    }  # fmt: skip
    fields.update(overrides)

    with pytest.raises(ValueError, match=message):
        DoiCorrectionEvent(**fields)


@pytest.mark.integration
def test_correct_doi_cli__blank_doi__is_refused(env: Env) -> None:
    cid = env.candidate("A Synthetic Thesis", 2021, WRONG_DOI)

    result = runner.invoke(
        app,
        [
            "candidates", "correct-doi", "cit", cid, "--doi", " ", "--reason", "r",
            "--reviewer", "sh", "--root", str(env.project.root.parent),
        ],
    )  # fmt: skip

    assert result.exit_code != 0
    assert "--doi must not be blank" in result.output
    assert env.candidates.load_corrections() == []


# -- review fixes ----------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://arxiv.org/abs/2408.16638v2", "2408.16638"),
        ("https://arxiv.org/pdf/2408.16638.pdf", "2408.16638"),
        ("https://arxiv.org/abs/2408.16638?context=cs", "2408.16638"),
        ("https://arxiv.org/abs/2408.16638#section", "2408.16638"),
        ("http://arxiv.org/abs/hep-th/9901001v1", "hep-th/9901001"),
        ("https://arxiv.org/abs/math.GT/0309136", "math.gt/0309136"),
        ("https://arxiv.org/abs/2408.16638/extra", None),
        ("https://example.org/abs/2408.16638", None),
    ],
)
def test_work_arxiv_id__arxiv_addresses__new_and_old_style_ids(
    url: str, expected: str | None
) -> None:
    work = {"doi": None, "primary_location": {"landing_page_url": url}, "locations": []}

    assert work_arxiv_id(work) == expected


@pytest.mark.unit
def test_s2_paper_for_work__paper_without_a_paper_id__is_never_a_match() -> None:
    nameless = _s2_paper(paperId=None, externalIds={"DOI": NO_TYPE_DOI})
    named = _s2_paper(paperId="s2named", externalIds={"DOI": NO_TYPE_DOI})

    assert s2_paper_for_work(NO_TYPE_DOI, None, [nameless]) is None
    assert s2_paper_for_work(NO_TYPE_DOI, None, [nameless, named]) == named


def _row(title: str, doi: str | None) -> dict[str, str]:
    return {"title": title, "year": "2024", "doi": doi or "", "seed_record_id": SEED,
            "direction": "backward", "round": "1"}  # fmt: skip


def _batch(env: Env, tmp_path: Path, rows: list[dict[str, str]], **transports: Any) -> Any:
    return register_batch(
        env.project,
        _write_batch(tmp_path / "chased.csv", rows),
        reviewer="sh",
        settings=Settings(),
        sleep=lambda _s: None,
        now=lambda: NOW,
        new_id=_ids(),
        **transports,
    )


def _refused_rows(tmp_path: Path) -> list[dict[str, str]]:
    with (tmp_path / "chased.csv.refused.csv").open(encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


@pytest.mark.integration
def test_register_batch__stale_body_openalex_no_longer_returns__is_refused_not_registered(
    env: Env, tmp_path: Path
) -> None:
    stale = _no_type()
    del stale["locations"], stale["type_crossref"]
    _write_fallback_run(env, [stale], api_view=SELECT)
    oa_seen: list[httpx.Request] = []

    result = _batch(
        env, tmp_path, [_row(NO_TYPE_TITLE, NO_TYPE_DOI)],
        openalex_transport=_openalex_answers([], oa_seen),
        s2_transport=httpx.MockTransport(_no_network),
    )  # fmt: skip

    assert len(oa_seen) == 1  # asked again once
    assert result.registered == []
    (refused,) = _refused_rows(tmp_path)
    assert refused["reason"].startswith("the stored OpenAlex response predates the locations")
    assert not env.project.registrations_path.exists()


@pytest.mark.integration
def test_register_batch__typed_work_without_primary_source__is_asked_again_for_its_venue(
    env: Env, tmp_path: Path
) -> None:
    """A typed work needs no fallback, but its venue is read from ``locations`` under v3."""
    repo = {
        "is_oa": True,
        "landing_page_url": "https://zenodo.org/records/1",
        "source": {"display_name": "Zenodo", "type": "repository"},
    }
    fresh = _no_type(work_type="article")
    fresh["primary_location"]["source"] = None
    fresh["locations"] = [fresh["primary_location"], repo]
    stale = copy.deepcopy(fresh)
    del stale["locations"], stale["type_crossref"]
    _write_fallback_run(env, [stale], api_view=SELECT)
    oa_seen: list[httpx.Request] = []

    result = _batch(
        env, tmp_path, [_row(NO_TYPE_TITLE, NO_TYPE_DOI)],
        openalex_transport=_openalex_answers([fresh], oa_seen),
        s2_transport=httpx.MockTransport(_no_network),
    )  # fmt: skip

    assert len(oa_seen) == 1
    assert len(result.registered) == 1
    _build(env)
    assert env.rows("SELECT doc_type FROM registered_records") == [("article",)]
    (event,) = load_registration_events(env.project.registrations_path)
    assert isinstance(event, RegisterEvent)
    assert event.type_source == "openalex"


@pytest.mark.integration
def test_register_batch__semantic_scholar_down__no_type_row_it_was_not_asked_about_registers(
    env: Env, tmp_path: Path
) -> None:
    """S2 failing refuses the no-type row it was asked about; one with no DOI and no arXiv id
    asked nothing, so the source-type step still classifies it."""
    asked = _no_type()
    untitled = "A Synthetic Untyped Work With No DOI"
    unasked = _no_type(wid="W22", doi=None, title=untitled)
    _write_fallback_run(env, [asked, unasked])

    result = _batch(
        env, tmp_path, [_row(NO_TYPE_TITLE, NO_TYPE_DOI), _row(untitled, None)],
        openalex_transport=httpx.MockTransport(_openalex_holds_nothing),
        s2_transport=httpx.MockTransport(lambda _r: httpx.Response(503, json={})),
    )  # fmt: skip

    (refused,) = _refused_rows(tmp_path)
    assert refused["title"] == NO_TYPE_TITLE
    assert refused["reason"].startswith("Semantic Scholar lookup failed: ")
    (event,) = load_registration_events(env.project.registrations_path)
    assert isinstance(event, RegisterEvent)
    assert (event.doi, event.type_source) == (None, "openalex_source_type")
    assert len(result.registered) == 1


@pytest.mark.integration
def test_register_candidate__doi_corrected_between_resolve_and_write__is_refused(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The registration writer re-reads the effective DOI under the registration-log lock."""
    cid = env.candidate("A Synthetic Thesis", 2021, RIGHT_DOI)
    real = registrations_module._no_active_registration

    def correct_first(*args: Any, **kwargs: Any) -> Any:
        correct_candidate_doi(
            env.project, env.candidates, candidate_id=cid, new_doi="10.9999/other",
            reviewer="sh", reason="r", now=lambda: NOW,
        )  # fmt: skip
        return real(*args, **kwargs)

    monkeypatch.setattr(registrations_module, "_no_active_registration", correct_first)

    with pytest.raises(RegistrationRefusal, match="was corrected while it was being registered"):
        env.register(cid, citation=_fwd())

    assert not env.project.registrations_path.exists() or (
        load_registration_events(env.project.registrations_path) == []
    )


@pytest.mark.integration
def test_correct_doi__registration_log_exists__correction_holds_it_and_still_writes(
    env: Env,
) -> None:
    other = env.candidate("A Synthetic Thesis", 2021, RIGHT_DOI)
    env.register(other, citation=_fwd())
    cid = env.candidate("A Second Synthetic Thesis", 2022, WRONG_DOI)
    before = env.project.registrations_path.read_bytes()

    event = correct_candidate_doi(
        env.project, env.candidates, candidate_id=cid, new_doi="10.9999/second", reviewer="sh",
        reason="r", now=lambda: NOW,
    )  # fmt: skip

    assert event.new_doi == "10.9999/second"
    assert env.project.registrations_path.read_bytes() == before
