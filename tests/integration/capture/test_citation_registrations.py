"""Integration tests for citation-search registrations (ADR 0050; spec #543, tickets #544-#547).

Real filesystem and DuckDB, no network: OpenAlex runs are hand-built from the synthetic
``tests/fixtures/openalex/work_registration.json``, and Semantic Scholar responses are captured
through an ``httpx.MockTransport``.

The corpus: three Scopus records and a criteria file restricting subject areas to COMP and
document types to article, conference paper and book chapter.

- ``SEED`` (COMP, article): the included study citation searching starts from.
- ``SUBJECT_OUT`` (SOCI): removed by the automated set under subject area only; it holds the
  paper of work W2.
- ``IN_A`` (COMP, book chapter): passes A; it holds the paper of work W3.
- ``YEAR_OUT`` (1990) and ``LETTER`` (a letter): removed by year and by document type.
"""

from __future__ import annotations

import copy
import csv
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from prismabib.capture.candidates import CandidateEvent, CandidateLog, CandidateRow
from prismabib.capture.citation_batch import register_batch
from prismabib.capture.layout import SEMANTIC_SCHOLAR_DIRNAME
from prismabib.capture.registrations import (
    CitationContext,
    RegisterEvent,
    RegistrationRefusal,
    load_registration_events,
    register_candidate,
    registration_log,
)
from prismabib.capture.semantic_scholar import capture_semantic_scholar, sealed_manifests
from prismabib.config import Settings
from prismabib.errors import LogError, UpstreamError, ValidationError
from prismabib.openalex_map import (
    MAP_SHA256,
    MAP_V1_SHA256,
    ClassificationRefusal,
)
from prismabib.prisma import engine
from prismabib.prisma.flow import compute_flow_counts
from prismabib.prisma.log import DecisionLog
from prismabib.project import Project
from prismabib.report.flow_diagram import flow_diagram_svg
from prismabib.report.numbers import numbers_map
from prismabib.report.tables import records_provenance_table
from prismabib.screening.queue import ScreeningQueue
from prismabib.screening.ui import load_records, record_view_model
from prismabib.sources import semantic_scholar as s2
from prismabib.stage import PrismaStage
from prismabib.store.db import connect
from prismabib.store.load import build_store
from tests.prisma_helpers import CriteriaSpec, write_criteria
from tests.store_helpers import make_entry, write_sealed_openalex_run, write_sealed_run

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "openalex" / "work_registration.json"
SELECT = (
    "id,doi,title,publication_year,abstract_inverted_index,authorships,topics,"
    "type,primary_location,primary_topic"
)
SEARCH_RUN = "20250101T000000Z-11111111"
OA_RUN = "20260101T000000Z-aaaaaaaa"
PAYLOAD = f"openalex/{OA_RUN}/response-0000.jsonl"
TITLE_PAYLOAD = f"openalex/{OA_RUN}/response-0001.jsonl"
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
PASTED = datetime(2026, 12, 13, tzinfo=UTC)
SEED = "scopus:2-s2.0-700000000001"
SUBJECT_OUT = "scopus:2-s2.0-700000000002"
IN_A = "scopus:2-s2.0-700000000003"
YEAR_OUT = "scopus:2-s2.0-700000000004"
LETTER = "scopus:2-s2.0-700000000005"
CRITERIA = CriteriaSpec(subject_areas=("COMP",), doc_types_include=("ar", "cp", "ch"))
PREPRINT_TITLE = "A Synthetic Preprint On Pose Estimation"
S2_KEY = "s2-test-key-0123456789"  # pragma: allowlist secret


def _ids() -> Callable[[], str]:
    counter = iter(range(1, 10_000))
    return lambda: f"01TESTCIT{next(counter):017d}"


def _work(
    base: int,
    *,
    wid: str,
    doi: str | None,
    title: str,
    year: int,
    work_type: str,
    source: dict[str, Any] | None = None,
    subfield: str = "1702",
) -> dict[str, Any]:
    work = copy.deepcopy(json.loads(FIXTURE.read_text(encoding="utf-8"))["results"][base])
    work.update(
        id=f"https://openalex.org/{wid}",
        doi=f"https://doi.org/{doi}" if doi else None,
        title=title,
        display_name=title,
        publication_year=year,
        type=work_type,
    )
    if source is not None:
        work["primary_location"]["source"] = source
    work["primary_topic"]["subfield"]["id"] = f"https://openalex.org/subfields/{subfield}"
    return work


_REPOSITORY = {"display_name": "Synthetic University Repository", "type": "repository"}
_ARXIV = {"display_name": "arXiv (Cornell University)", "type": "repository"}


def _works() -> list[dict[str, Any]]:
    """W1-W3 are the fixture's; W5-W9 are the citation-search shapes."""
    base = copy.deepcopy(json.loads(FIXTURE.read_text(encoding="utf-8"))["results"])
    return [
        *base,
        _work(0, wid="W5", doi="10.9999/synthetic.thesis", title="A Synthetic Thesis",
              year=2021, work_type="dissertation", source=_REPOSITORY),
        _work(0, wid="W6", doi="10.9999/synthetic.report", title="A Synthetic Report",
              year=2021, work_type="report", source=_REPOSITORY),
        _work(0, wid="W7", doi="10.9999/synthetic.old", title="An Old Synthetic Article",
              year=1990, work_type="article"),
        _work(0, wid="W8", doi="10.9999/synthetic.letter", title="A Synthetic Letter",
              year=2020, work_type="letter"),
        _work(0, wid="W9", doi="10.48550/arxiv.2201.00001", title="A Synthetic Arxiv Preprint",
              year=2022, work_type="preprint", source=_ARXIV, subfield="3612"),
    ]  # fmt: skip


def _doi_less_preprint() -> dict[str, Any]:
    """W4: a preprint with no DOI, outside COMP (Physical Therapy), only on arXiv."""
    return _work(
        0, wid="W4", doi=None, title=PREPRINT_TITLE, year=2022, work_type="preprint",
        source=_ARXIV, subfield="3612",
    )  # fmt: skip


@dataclass
class Env:
    project: Project
    candidates: CandidateLog
    ids: Callable[[], str] = field(default_factory=_ids)

    def candidate(self, title: str, year: int, doi: str | None = None) -> str:
        event = CandidateEvent.from_row(
            CandidateRow(title=title, year=year, doi=doi), reviewer="sh", pasted_at=PASTED
        )
        self.candidates.add(event)
        return event.candidate_id

    def register(
        self, candidate_id: str, *, citation: CitationContext | None = None, **overrides: Any
    ) -> RegisterEvent:
        kwargs: dict[str, Any] = {
            "candidate_id": candidate_id,
            "reviewer": "sh",
            "payload_file": PAYLOAD,
            "match_rule": "doi",
            "now": lambda: NOW,
            "new_id": self.ids,
            "citation": citation,
        }
        kwargs.update(overrides)
        return register_candidate(self.project, self.candidates, **kwargs)

    def snapshot(self) -> tuple[bytes | None, bytes | None]:
        log = registration_log(self.project.registrations_path)
        log_bytes = log.path.read_bytes() if log.path.exists() else None
        sidecar = log.checksum_path.read_bytes() if log.checksum_path.exists() else None
        return log_bytes, sidecar

    def rows(self, sql: str, *params: Any) -> list[tuple[Any, ...]]:
        connection = connect(self.project, read_only=True)
        try:
            return connection.execute(sql, list(params)).fetchall()
        finally:
            connection.close()


def _back(seed: str = SEED, round_: int = 1) -> CitationContext:
    return CitationContext(direction="backward", seed_record_id=seed, round=round_)


def _fwd(seed: str = SEED, round_: int = 1) -> CitationContext:
    return CitationContext(direction="forward", seed_record_id=seed, round=round_)


def _scopus_entries() -> list[dict[str, Any]]:
    def entry(
        n: int, title: str, cover: str, doi: str | None, code: str, subtype: str
    ) -> dict[str, Any]:
        e = make_entry(
            eid=f"2-s2.0-70000000000{n}",
            title=title,
            cover_date=cover,
            doi=doi,
            subtype_description=subtype,
        )
        e["subject-area"] = [{"@code": code}]
        return e

    return [
        entry(1, "Seed Study", "2020-01-01", "10.1/seed", "1702", "Article"),
        entry(2, "A Synthetic Conference Paper", "2020-06-01", "10.9999/synthetic.reg.two", "3312",
              "Conference Paper"),
        entry(3, "A Synthetic Book Chapter", "2019-06-01", "10.9999/synthetic.reg.three", "1702",
              "Book Chapter"),
        entry(4, "An Old Synthetic Article", "1990-06-01", "10.9999/synthetic.old", "1702",
              "Article"),
        entry(5, "A Synthetic Letter", "2020-06-01", "10.9999/synthetic.letter", "1702", "Letter"),
    ]  # fmt: skip


def _write_openalex(project: Project, works: list[dict[str, Any]] | None = None) -> None:
    works = _works() if works is None else works
    dois = [w["doi"].removeprefix("https://doi.org/").lower() for w in works if w.get("doi")]
    write_sealed_openalex_run(
        project.raw_dir,
        OA_RUN,
        [
            {"lookup": "doi_batch", "identifiers": dois, "works": works},
            {
                "lookup": "title_search",
                "identifiers": [{"title": PREPRINT_TITLE, "year": 2022}],
                "works": [_doi_less_preprint()],
            },
        ],
        api_view=SELECT,
    )


def _include(project: Project, record_id: str) -> None:
    log = DecisionLog(project)
    for stage in (PrismaStage.TITLE_ABSTRACT, PrismaStage.FULLTEXT):
        log.append(stage=stage, record_id=record_id, reviewer="sh", decision="include")


@pytest.fixture
def env(tmp_path: Path) -> Env:
    project = Project.init("cit", title="Citation search", root=tmp_path)
    write_criteria(project, CRITERIA)
    write_sealed_run(
        project.raw_dir, SEARCH_RUN, _scopus_entries(), started_at=datetime(2025, 1, 1, tzinfo=UTC)
    )
    _write_openalex(project)
    build_store(project, rebuild=True)
    _include(project, SEED)
    return Env(project, CandidateLog(project.root / "decisions" / "candidates.jsonl"))


def _refused(env: Env, exc: type[Exception], match: str, call: Callable[[], Any]) -> None:
    before = env.snapshot()
    with pytest.raises(exc, match=match):
        call()
    assert env.snapshot() == before


def _build(env: Env) -> None:
    build_store(env.project, rebuild=True)


# -- #544: route, map version 2, DOI-less works, seed and duplicates -----------------------------


@pytest.mark.integration
def test_setup__automated_set__files_each_scopus_record_under_its_reason(env: Env) -> None:
    """The corpus the other tests rely on: the reason each Scopus record is removed under."""
    assert engine.automated_exclusion_reasons(env.project) == {
        SUBJECT_OUT: "subject_area",
        YEAR_OUT: "year",
        LETTER: "doc_type",
    }
    assert engine.corpus(env.project) == {SEED}


@pytest.mark.integration
def test_manual_registration__preprint__is_still_refused_under_map_version_1(env: Env) -> None:
    cid = env.candidate("A Synthetic Arxiv Preprint", 2022, "10.48550/arxiv.2201.00001")

    _refused(
        env,
        ClassificationRefusal,
        r"^type 'preprint' is not in classification map version 1$",
        lambda: env.register(cid),
    )


@pytest.mark.integration
def test_manual_registration__written_line__is_byte_for_byte_the_version_1_form(env: Env) -> None:
    cid = env.candidate("A Synthetic Registered Article", 2021, "10.9999/synthetic.reg.one")

    event = env.register(cid)

    (line,) = env.project.registrations_path.read_text(encoding="utf-8").splitlines()
    assert list(json.loads(line)) == [
        "event_id", "schema_version", "ts", "project", "reviewer", "action", "record_id",
        "candidate_id", "match_rule", "source_level", "source_payload_ref",
        "source_payload_sha256", "doi", "subject_map_version", "subject_map_sha256",
    ]  # fmt: skip
    assert json.loads(line)["schema_version"] == 1
    assert (event.subject_map_version, event.subject_map_sha256) == ("1", MAP_V1_SHA256)
    assert json.loads(line)["source_payload_ref"] == {
        "file": PAYLOAD,
        "line": 0,
        "openalex_id": "https://openalex.org/W2000000001",
    }


@pytest.mark.integration
@pytest.mark.parametrize(
    ("title", "year", "doi", "doc_type"),
    [
        ("A Synthetic Arxiv Preprint", 2022, "10.48550/arxiv.2201.00001", "preprint"),
        ("A Synthetic Thesis", 2021, "10.9999/synthetic.thesis", "dissertation"),
        ("A Synthetic Report", 2021, "10.9999/synthetic.report", "report"),
    ],
)
def test_citation_registration__preprint_dissertation_report__register(
    env: Env, title: str, year: int, doi: str, doc_type: str
) -> None:
    event = env.register(env.candidate(title, year, doi), citation=_back())

    dumped = json.loads(env.project.registrations_path.read_text(encoding="utf-8"))
    assert dumped["schema_version"] == 2
    assert (dumped["route"], dumped["direction"], dumped["seed_record_id"], dumped["round"]) == (
        "citation_search", "backward", SEED, 1,
    )  # fmt: skip
    assert (event.subject_map_version, event.subject_map_sha256) == ("2", MAP_SHA256)
    assert "source" not in dumped and "scopus_excluded_duplicate" not in dumped
    _build(env)
    assert env.rows(
        "SELECT doc_type, route, direction, seed_record_id, round, source FROM registered_records"
    ) == [(doc_type, "citation_search", "backward", SEED, 1, "openalex")]


@pytest.mark.integration
def test_citation_registration__doi_less_work__registers_on_title_year(env: Env) -> None:
    event = env.register(
        env.candidate(PREPRINT_TITLE, 2022),
        citation=_fwd(),
        payload_file=TITLE_PAYLOAD,
        match_rule="title_year",
    )

    assert event.doi is None
    assert event.source_payload_ref.openalex_id == "https://openalex.org/W4"
    assert "doi" not in json.loads(env.project.registrations_path.read_text(encoding="utf-8"))
    _build(env)
    assert env.rows("SELECT doi, openalex_id, doc_type FROM registered_records") == [
        (None, "https://openalex.org/W4", "preprint")
    ]


@pytest.mark.integration
def test_citation_registration__same_openalex_id_twice__second_is_refused(env: Env) -> None:
    env.register(
        env.candidate(PREPRINT_TITLE, 2022),
        citation=_fwd(),
        payload_file=TITLE_PAYLOAD,
        match_rule="title_year",
    )
    near = env.candidate(PREPRINT_TITLE, 2023)  # another candidate, the same OpenAlex work

    _refused(
        env,
        RegistrationRefusal,
        "the paper already has an active registration",
        lambda: env.register(
            near,
            citation=_back(),
            payload_file=TITLE_PAYLOAD,
            match_rule="near_confirmed",
            confirmed_near=True,
        ),
    )


@pytest.mark.integration
def test_manual_registration__doi_less_work__is_refused(env: Env) -> None:
    cid = env.candidate(PREPRINT_TITLE, 2022)

    _refused(
        env,
        RegistrationRefusal,
        "the source work has no DOI",
        lambda: env.register(cid, payload_file=TITLE_PAYLOAD, match_rule="title_year"),
    )


@pytest.mark.integration
def test_citation_registration__seed_outside_the_included_set__is_refused(env: Env) -> None:
    cid = env.candidate("A Synthetic Thesis", 2021, "10.9999/synthetic.thesis")

    _refused(
        env,
        RegistrationRefusal,
        f"seed '{IN_A}' is not in the included set",
        lambda: env.register(cid, citation=_back(seed=IN_A)),
    )


@pytest.mark.integration
def test_citation_registration__round_2_from_a_scopus_seed__is_refused(env: Env) -> None:
    cid = env.candidate("A Synthetic Thesis", 2021, "10.9999/synthetic.thesis")

    _refused(
        env,
        RegistrationRefusal,
        "round 2 needs a seed that citation search registered",
        lambda: env.register(cid, citation=_back(round_=2)),
    )


@pytest.mark.integration
def test_citation_registration__round_2_from_an_included_citation_record__registers(
    env: Env,
) -> None:
    first = env.register(
        env.candidate("A Synthetic Thesis", 2021, "10.9999/synthetic.thesis"), citation=_back()
    )
    _build(env)
    _include(env.project, first.record_id)

    second = env.register(
        env.candidate("A Synthetic Report", 2021, "10.9999/synthetic.report"),
        citation=_fwd(seed=first.record_id, round_=2),
    )

    assert (second.seed_record_id, second.round) == (first.record_id, 2)


@pytest.mark.integration
@pytest.mark.parametrize("bad", ["sideways", ""])
def test_citation_registration__unknown_direction__is_refused(env: Env, bad: str) -> None:
    cid = env.candidate("A Synthetic Thesis", 2021, "10.9999/synthetic.thesis")

    _refused(
        env,
        RegistrationRefusal,
        "is not one of backward, forward",
        lambda: env.register(cid, citation=replace(_back(), direction=bad)),
    )


@pytest.mark.integration
@pytest.mark.parametrize("bad", [0, 4])
def test_citation_registration__round_outside_1_to_3__is_refused(env: Env, bad: int) -> None:
    cid = env.candidate("A Synthetic Thesis", 2021, "10.9999/synthetic.thesis")

    _refused(
        env,
        RegistrationRefusal,
        f"round {bad} is not 1 to 3",
        lambda: env.register(cid, citation=_back(round_=bad)),
    )


@pytest.mark.integration
def test_citation_registration__duplicate_of_a_subject_area_exclusion__registers_and_is_kept(
    env: Env,
) -> None:
    event = env.register(
        env.candidate("A Synthetic Conference Paper", 2020, "10.9999/synthetic.reg.two"),
        citation=_back(),
    )

    assert event.scopus_excluded_duplicate == SUBJECT_OUT
    _build(env)
    # The supersede step skipped it: no supersede event, and the record is loaded.
    assert [type(e).__name__ for e in load_registration_events(env.project.registrations_path)] == [
        "RegisterEvent"
    ]
    assert env.rows("SELECT record_id FROM registered_records") == [(event.record_id,)]
    # The Scopus record stays excluded under subject area in the database arm.
    assert engine.automated_exclusion_reasons(env.project)[SUBJECT_OUT] == "subject_area"
    assert event.record_id in engine.automated_set(env.project)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("title", "year", "doi", "message"),
    [
        ("A Synthetic Book Chapter", 2019, "10.9999/synthetic.reg.three",
         f"already a Scopus record \\({IN_A}\\)"),
        # The year test refuses it before the duplicate test can (the resolved year is 1990).
        ("An Old Synthetic Article", 1990, "10.9999/synthetic.old",
         "resolved paper's year 1990 is outside"),
        ("A Synthetic Letter", 2020, "10.9999/synthetic.letter",
         f"already a Scopus record \\({LETTER}\\)"),
    ],
    ids=["in-A", "excluded-by-year", "excluded-by-doc-type"],
)  # fmt: skip
def test_citation_registration__duplicate_of_any_other_scopus_record__is_refused(
    env: Env, title: str, year: int, doi: str, message: str
) -> None:
    cid = env.candidate(title, year, doi)

    _refused(env, RegistrationRefusal, message, lambda: env.register(cid, citation=_back()))


@pytest.mark.integration
def test_manual_registration__duplicate_of_a_subject_area_exclusion__is_still_refused(
    env: Env,
) -> None:
    cid = env.candidate("A Synthetic Conference Paper", 2020, "10.9999/synthetic.reg.two")

    _refused(
        env,
        RegistrationRefusal,
        f"already a Scopus record \\({SUBJECT_OUT}\\)",
        lambda: env.register(cid),
    )


@pytest.mark.integration
def test_version_1_event__loads_after_the_re_pin(env: Env) -> None:
    manual = env.register(
        env.candidate("A Synthetic Registered Article", 2021, "10.9999/synthetic.reg.one")
    )
    cited = env.register(
        env.candidate("A Synthetic Thesis", 2021, "10.9999/synthetic.thesis"), citation=_back()
    )

    _build(env)

    assert [
        e.subject_map_version for e in load_registration_events(env.project.registrations_path)
    ] == [
        "1",
        "2",
    ]
    assert sorted(r[0] for r in env.rows("SELECT record_id FROM registered_records")) == sorted(
        [manual.record_id, cited.record_id]
    )


@pytest.mark.integration
def test_loader__manual_event_naming_map_version_2__fails_the_build(env: Env) -> None:
    event = env.register(
        env.candidate("A Synthetic Registered Article", 2021, "10.9999/synthetic.reg.one")
    )
    forged = event.model_copy(update={"subject_map_version": "2", "subject_map_sha256": MAP_SHA256})
    path = env.project.registrations_path
    path.write_text(forged.model_dump_json() + "\n", encoding="utf-8")
    registration_log(path).checksum_path.write_text(
        hashlib.sha256(path.read_bytes()).hexdigest() + "\n", encoding="utf-8"
    )

    with pytest.raises(LogError, match="for a manual_search registration from openalex"):
        _build(env)


# -- #545: the automated set, the queue, counts, numbers and the diagram ----------------------


@pytest.mark.integration
def test_citation_record__outside_subject_and_doc_type__reaches_a_and_the_queue(env: Env) -> None:
    event = env.register(
        env.candidate(PREPRINT_TITLE, 2022),
        citation=_back(),
        payload_file=TITLE_PAYLOAD,
        match_rule="title_year",
    )
    _build(env)

    assert event.record_id in engine.automated_set(env.project)
    assert event.record_id in engine.language_set(env.project)
    queue = ScreeningQueue(env.project, PrismaStage.TITLE_ABSTRACT, "kp")
    assert event.record_id in queue.order
    model = record_view_model(load_records(env.project, [event.record_id])[event.record_id])
    assert model["title"] == PREPRINT_TITLE  # blind mode (the default) shows it like any record
    assert "venue" not in model


@pytest.mark.integration
def test_citation_records__never_counted_in_excluded_automated(env: Env) -> None:
    before = compute_flow_counts(env.project)
    env.register(
        env.candidate(PREPRINT_TITLE, 2022),
        citation=_back(),
        payload_file=TITLE_PAYLOAD,
        match_rule="title_year",
    )
    env.register(
        env.candidate("A Synthetic Arxiv Preprint", 2022, "10.48550/arxiv.2201.00001"),
        citation=_fwd(),
    )
    env.register(
        env.candidate("A Synthetic Conference Paper", 2020, "10.9999/synthetic.reg.two"),
        citation=_fwd(),
    )
    _build(env)

    after = compute_flow_counts(env.project)
    after.assert_consistent()
    assert (
        after.registered,
        after.registered_citation_backward,
        after.registered_citation_forward,
    ) == (3, 1, 2)
    assert after.excluded_automated == before.excluded_automated == 3
    assert after.excluded_automated_by_reason == before.excluded_automated_by_reason == {
        "year": 1, "subject_area": 1, "doc_type": 1, "venue": 0,
    }  # fmt: skip
    assert after.after_automated == before.after_automated + 3
    numbers = numbers_map(env.project)
    assert (
        numbers["flow.registered_citation_backward"],
        numbers["flow.registered_citation_forward"],
    ) == (1, 2)
    assert numbers["methods.registered_sentence"].endswith(
        "of which 3 are registrations: 1 from backward citation searching and 2 from forward "
        "citation searching (ADR 0029, ADR 0050)."
    )


@pytest.mark.integration
def test_citation_record__failing_the_year_after_a_criteria_change__fails_equation_5(
    env: Env,
) -> None:
    env.register(
        env.candidate("A Synthetic Thesis", 2021, "10.9999/synthetic.thesis"), citation=_back()
    )
    _build(env)
    write_criteria(env.project, replace(CRITERIA, year_start=2000, year_end=2020))

    counts = compute_flow_counts(env.project)

    assert counts.excluded_automated_by_reason["year"] == 1  # YEAR_OUT only
    with pytest.raises(ValidationError, match=r"sum\(excluded_automated_by_reason\.values\(\)\)"):
        counts.assert_consistent()


@pytest.mark.integration
def test_flow_diagram__citation_registrations__lists_backward_forward_and_manual(env: Env) -> None:
    env.register(env.candidate("A Synthetic Registered Article", 2021, "10.9999/synthetic.reg.one"))
    env.register(
        env.candidate("A Synthetic Thesis", 2021, "10.9999/synthetic.thesis"), citation=_back()
    )
    _build(env)

    svg = flow_diagram_svg(compute_flow_counts(env.project), title="T")

    assert "Records identified from other methods (n = 2)" in svg
    assert "citation searching, backward (n = 1)" in svg
    assert "citation searching, forward (n = 0)" in svg
    assert "reviewer registrations from a manual Google Scholar search (n = 1)" in svg


@pytest.mark.integration
def test_exports__citation_registration__records_csv_gains_the_five_columns(env: Env) -> None:
    connection = connect(env.project, read_only=True)
    try:
        without = records_provenance_table(connection)
    finally:
        connection.close()
    assert without.columns[-1] == "keywords_payload_ref"
    event = env.register(
        env.candidate("A Synthetic Thesis", 2021, "10.9999/synthetic.thesis"), citation=_back()
    )
    _build(env)

    connection = connect(env.project, read_only=True)
    try:
        table = records_provenance_table(connection)
    finally:
        connection.close()

    assert table.columns[-5:] == ("route", "direction", "seed_record_id", "round", "source")
    row = next(r for r in table.rows if r[0] == event.record_id)
    assert row[-5:] == ("citation_search", "backward", SEED, 1, "openalex")
    scopus = next(r for r in table.rows if r[0] == SEED)
    assert scopus[-5:] == ("", "", "", "", "")


# -- #546: Semantic Scholar as the fallback source -----------------------------------------------


def _s2_paper(**overrides: Any) -> dict[str, Any]:
    paper: dict[str, Any] = {
        "paperId": "s2paper0001",
        "externalIds": {"ArXiv": "2302.00002", "DOI": "10.48550/arXiv.2302.00002"},
        "title": "A Workshop Paper Only Semantic Scholar Holds",
        "year": 2023,
        "publicationDate": "2023-02-01",
        "abstract": "We chase citations.",
        "publicationTypes": None,
        "journal": None,
        "venue": "",
        "publicationVenue": None,
        "authors": [{"authorId": "1", "name": "Ann Lee"}, {"authorId": "2", "name": "Bo Chen"}],
    }
    paper.update(overrides)
    return paper


def _s2_transport(
    papers: dict[str, dict[str, Any]], seen: list[httpx.Request] | None = None
) -> httpx.MockTransport:
    """A Semantic Scholar stand-in: ``papers`` by DOI (lower case) or by title."""

    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        path = request.url.path
        if path.endswith("/paper/search/match"):
            paper = papers.get(request.url.params["query"])
            if paper is None:
                return httpx.Response(404, json={"error": "Title match not found"})
            return httpx.Response(200, json={"data": [{**paper, "matchScore": 99.0}]})
        key = path.split("/paper/DOI:", 1)[-1].lower()
        paper = papers.get(key)
        return httpx.Response(200, json=paper) if paper else httpx.Response(404, json={})

    return httpx.MockTransport(handler)


def _capture_s2(
    env: Env, paper: dict[str, Any], *, doi: str | None = None, title: str | None = None
) -> str:
    key = doi.lower() if doi else title
    assert key is not None
    manifest = capture_semantic_scholar(
        env.project,
        dois=[doi] if doi else [],
        titles=[(title, paper["year"])] if title else [],
        settings=Settings(semantic_scholar_api_key=S2_KEY),
        transport=_s2_transport({key: paper}),
        sleep=lambda _s: None,
    )
    assert manifest is not None
    return f"{SEMANTIC_SCHOLAR_DIRNAME}/{manifest.run_id}/{manifest.requests[0].file}"


@pytest.mark.integration
def test_s2_registration__candidate_absent_from_openalex__registers_from_the_sealed_response(
    env: Env,
) -> None:
    doi = "10.48550/arxiv.2302.00002"
    payload = _capture_s2(env, _s2_paper(), doi=doi)
    cid = env.candidate("A Workshop Paper Only Semantic Scholar Holds", 2023, doi)

    event = env.register(cid, citation=_fwd(), payload_file=payload)

    dumped = json.loads(env.project.registrations_path.read_text(encoding="utf-8"))
    assert dumped["source"] == "semantic_scholar"
    assert dumped["source_payload_ref"] == {
        "file": payload, "line": 0, "semantic_scholar_id": "s2paper0001",
    }  # fmt: skip
    assert (event.subject_map_version, event.subject_map_sha256) == (
        s2.S2_MAP_VERSION, s2.S2_MAP_SHA256,
    )  # fmt: skip
    _build(env)
    assert env.rows(
        "SELECT doc_type, venue_type, venue_name, abstract, source, semantic_scholar_id, "
        "openalex_id, authors_json, affiliations_json FROM registered_records"
    ) == [
        ("preprint", "other", "arXiv", "We chase citations.", "semantic_scholar", "s2paper0001",
         None, '["Ann Lee","Bo Chen"]', None),
    ]  # fmt: skip
    assert env.rows(
        "SELECT abstract_source, authors_source, affiliations_source FROM records_all "
        "WHERE record_id = ?",
        event.record_id,
    ) == [("semantic_scholar", "semantic_scholar", "unavailable")]
    assert event.record_id in engine.automated_set(env.project)  # no subject area, no language


@pytest.mark.integration
@pytest.mark.parametrize(
    ("overrides", "doc_type", "venue"),
    [
        ({"publicationTypes": ["JournalArticle", "Review"], "journal": {"name": "J Rev"}},
         "review", "J Rev"),
        ({"publicationTypes": ["Conference"], "venue": "CVPR Workshops"},
         "conference paper", "CVPR Workshops"),
        ({"publicationTypes": ["JournalArticle"], "publicationVenue": {"name": "PV"}},
         "article", "PV"),
    ],
)  # fmt: skip
def test_classify_s2_paper__table__gives_doc_type_and_venue(
    overrides: dict[str, Any], doc_type: str, venue: str
) -> None:
    from prismabib.capture.registrations import classify_s2_paper

    derived = classify_s2_paper(_s2_paper(**overrides))

    assert (derived.doc_type, derived.venue_name) == (doc_type, venue)
    assert derived.subject_code is None


@pytest.mark.integration
def test_s2_registration__manual_route__is_refused(env: Env) -> None:
    doi = "10.48550/arxiv.2302.00002"
    payload = _capture_s2(env, _s2_paper(), doi=doi)
    cid = env.candidate("A Workshop Paper Only Semantic Scholar Holds", 2023, doi)

    _refused(
        env,
        RegistrationRefusal,
        "can back a citation_search registration only",
        lambda: env.register(cid, payload_file=payload),
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"externalIds": {"DOI": "10.1/x"}, "publicationTypes": ["Dataset"], "venue": "V"},
         ClassificationRefusal),
        ({"externalIds": {"DOI": "10.1/x"}, "publicationTypes": ["JournalArticle"]},
         RegistrationRefusal),
    ],
    ids=["unmapped-type", "no-venue-no-arxiv"],
)  # fmt: skip
def test_s2_registration__unmapped_type_or_no_venue__is_refused(
    env: Env, overrides: dict[str, Any], message: type[Exception]
) -> None:
    payload = _capture_s2(env, _s2_paper(**overrides), doi="10.1/x")
    cid = env.candidate("A Workshop Paper Only Semantic Scholar Holds", 2023, "10.1/x")

    _refused(env, message, ".", lambda: env.register(cid, citation=_fwd(), payload_file=payload))


@pytest.mark.integration
@pytest.mark.parametrize(
    ("overrides", "title", "year", "holder"),
    [
        ({"externalIds": {"DOI": "10.9999/synthetic.reg.three"}, "publicationTypes": ["JournalArticle"],
          "venue": "V", "title": "A Synthetic Book Chapter", "year": 2019},
         "A Synthetic Book Chapter", 2019, "a Scopus record"),
    ],
)  # fmt: skip
def test_s2_registration__doi_of_a_scopus_record__is_refused(
    env: Env, overrides: dict[str, Any], title: str, year: int, holder: str
) -> None:
    payload = _capture_s2(env, _s2_paper(**overrides), title=title)
    cid = env.candidate(title, year)

    _refused(
        env,
        RegistrationRefusal,
        holder,
        lambda: env.register(cid, citation=_fwd(), payload_file=payload, match_rule="title_year"),
    )


@pytest.mark.integration
def test_s2_registration__arxiv_id_of_an_active_openalex_registration__is_refused(env: Env) -> None:
    env.register(
        env.candidate("A Synthetic Arxiv Preprint", 2022, "10.48550/arxiv.2201.00001"),
        citation=_back(),
    )
    # The same arXiv paper, under another title, with only its arXiv id (no DOI).
    paper = _s2_paper(externalIds={"ArXiv": "2201.00001"}, title="Renamed Preprint", year=2022)
    payload = _capture_s2(env, paper, title="Renamed Preprint")
    cid = env.candidate("Renamed Preprint", 2022)

    _refused(
        env,
        RegistrationRefusal,
        "the paper already has an active registration",
        lambda: env.register(cid, citation=_fwd(), payload_file=payload, match_rule="title_year"),
    )


@pytest.mark.integration
def test_s2_capture__api_key__is_sent_as_a_header_and_never_stored(env: Env) -> None:
    seen: list[httpx.Request] = []
    manifest = capture_semantic_scholar(
        env.project,
        dois=["10.48550/arxiv.2302.00002"],
        settings=Settings(semantic_scholar_api_key=S2_KEY),
        transport=_s2_transport({"10.48550/arxiv.2302.00002": _s2_paper()}, seen),
        sleep=lambda _s: None,
    )
    assert manifest is not None and manifest.api_key_used
    assert seen[0].headers["x-api-key"] == S2_KEY
    assert S2_KEY not in str(seen[0].url)
    run_dir = env.project.raw_dir / SEMANTIC_SCHOLAR_DIRNAME / manifest.run_id
    for path in run_dir.iterdir():
        assert S2_KEY.encode() not in path.read_bytes()
    env.register(
        env.candidate(
            "A Workshop Paper Only Semantic Scholar Holds", 2023, "10.48550/arxiv.2302.00002"
        ),
        citation=_fwd(),
        payload_file=f"{SEMANTIC_SCHOLAR_DIRNAME}/{manifest.run_id}/response-0000.jsonl",
    )
    assert S2_KEY.encode() not in env.project.registrations_path.read_bytes()


@pytest.mark.integration
def test_s2_capture__key_echoed_in_a_body__is_not_written(env: Env) -> None:
    from prismabib.capture.semantic_scholar import S2KeyInBodyError

    transport = httpx.MockTransport(lambda _r: httpx.Response(200, json={"echo": S2_KEY}))
    with pytest.raises(S2KeyInBodyError, match=r"response-0000\.jsonl"):
        capture_semantic_scholar(
            env.project,
            dois=["10.1/x"],
            settings=Settings(semantic_scholar_api_key=S2_KEY),
            transport=transport,
            sleep=lambda _s: None,
        )
    (run_dir,) = (env.project.raw_dir / SEMANTIC_SCHOLAR_DIRNAME).iterdir()
    assert list(run_dir.iterdir()) == []  # nothing written, never sealed


# -- #547: register-batch ------------------------------------------------------------------------


def _write_batch(path: Path, rows: list[dict[str, str]]) -> Path:
    columns = ["title", "year", "doi", "seed_record_id", "direction", "round"]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    return path


def _five_rows() -> list[dict[str, str]]:
    def row(title: str, year: int, doi: str, direction: str = "backward") -> dict[str, str]:
        return {"title": title, "year": str(year), "doi": doi, "seed_record_id": SEED,
                "direction": direction, "round": "1"}  # fmt: skip

    return [
        row("A Synthetic Thesis", 2021, "10.9999/synthetic.thesis"),
        row(PREPRINT_TITLE, 2022, "", "forward"),
        row("A Workshop Paper Only Semantic Scholar Holds", 2023, "10.48550/arxiv.2302.00002",
            "forward"),
        row("A Synthetic Book Chapter", 2019, "10.9999/synthetic.reg.three"),
        row("A Paper From 1985", 1985, "10.9999/synthetic.ancient"),
    ]  # fmt: skip


def _openalex_holds_nothing(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"meta": {"count": 0}, "results": []})


def _no_network(_request: httpx.Request) -> httpx.Response:  # pragma: no cover - must not run
    raise AssertionError("the batch sent a request")


@pytest.mark.integration
def test_register_batch__five_rows__writes_three_events_and_two_refused_rows(
    env: Env, tmp_path: Path
) -> None:
    path = _write_batch(tmp_path / "chased.csv", _five_rows())

    result = register_batch(
        env.project,
        path,
        reviewer="sh",
        settings=Settings(),
        openalex_transport=httpx.MockTransport(_openalex_holds_nothing),
        s2_transport=_s2_transport({"10.48550/arxiv.2302.00002": _s2_paper()}),
        sleep=lambda _s: None,
        now=lambda: NOW,
        new_id=_ids(),
    )

    events = load_registration_events(env.project.registrations_path)
    assert len(events) == len(result.registered) == 3
    assert [(e.source, e.direction, e.doi) for e in events] == [
        ("openalex", "backward", "10.9999/synthetic.thesis"),
        ("openalex", "forward", None),
        ("semantic_scholar", "forward", "10.48550/arxiv.2302.00002"),
    ]
    with (tmp_path / "chased.csv.refused.csv").open(encoding="utf-8") as handle:
        refused = list(csv.DictReader(handle))
    assert [(r["title"], r["reason"]) for r in refused] == [
        ("A Synthetic Book Chapter",
         f"the paper is already a Scopus record ({IN_A}); a registration would duplicate it"),
        ("A Paper From 1985",
         "year 1985 is outside the temporal window 2000-2030 of criteria.yaml"),
    ]  # fmt: skip


@pytest.mark.integration
def test_register_batch__dry_run__writes_nothing_and_sends_nothing(
    env: Env, tmp_path: Path
) -> None:
    rows = [*_five_rows(), {**_five_rows()[0], "title": "Unasked", "doi": "10.9999/unasked"}]
    path = _write_batch(tmp_path / "chased.csv", rows)
    raw_before = sorted(p.relative_to(env.project.root) for p in env.project.root.rglob("*"))

    result = register_batch(
        env.project,
        path,
        reviewer="sh",
        dry_run=True,
        openalex_transport=httpx.MockTransport(_no_network),
        s2_transport=httpx.MockTransport(_no_network),
    )

    assert (result.openalex_dois, result.openalex_titles) == (2, 0)  # the S2 DOI and 'unasked'
    assert [row.line for row, _ in result.refused] == [6]
    assert (
        sorted(p.relative_to(env.project.root) for p in env.project.root.rglob("*")) == raw_before
    )
    assert not (tmp_path / "chased.csv.refused.csv").exists()


@pytest.mark.integration
def test_register_batch__missing_column__refuses_the_whole_file(env: Env, tmp_path: Path) -> None:
    path = tmp_path / "bad.csv"
    path.write_text("title,year,doi\nA,2020,\n", encoding="utf-8")

    with pytest.raises(
        ValidationError, match="lacks the column\\(s\\) seed_record_id, direction, round"
    ):
        register_batch(env.project, path, reviewer="sh")


# -- review fixes: resolved year, round chain, two subject-only duplicates, upstream failures ----


@pytest.mark.integration
def test_citation_registration__resolved_year_outside_the_window__is_refused(env: Env) -> None:
    # The pasted year is inside the window; the work the DOI resolves to is from 1990.
    cid = env.candidate("An Old Synthetic Article", 2021, "10.9999/synthetic.old")

    _refused(
        env,
        RegistrationRefusal,
        "resolved paper's year 1990 is outside the temporal window",
        lambda: env.register(cid, citation=_back()),
    )


@pytest.mark.integration
def test_citation_registration__round_1_from_a_citation_seed__is_refused(env: Env) -> None:
    first = env.register(
        env.candidate("A Synthetic Thesis", 2021, "10.9999/synthetic.thesis"), citation=_back()
    )
    _build(env)
    _include(env.project, first.record_id)
    cid = env.candidate("A Synthetic Report", 2021, "10.9999/synthetic.report")

    _refused(
        env,
        RegistrationRefusal,
        "is a round 1 citation-search registration, so a paper found from it is round 2",
        lambda: env.register(cid, citation=_fwd(seed=first.record_id, round_=1)),
    )


@pytest.mark.integration
def test_citation_registration__round_3_from_a_round_1_seed__is_refused(env: Env) -> None:
    first = env.register(
        env.candidate("A Synthetic Thesis", 2021, "10.9999/synthetic.thesis"), citation=_back()
    )
    _build(env)
    _include(env.project, first.record_id)
    cid = env.candidate("A Synthetic Report", 2021, "10.9999/synthetic.report")

    _refused(
        env,
        RegistrationRefusal,
        "round 3 needs a seed that citation search registered in round 2",
        lambda: env.register(cid, citation=_fwd(seed=first.record_id, round_=3)),
    )


@pytest.mark.integration
def test_citation_registration__two_subject_only_duplicates__is_refused(env: Env) -> None:
    twin = make_entry(
        eid="2-s2.0-700000000006",
        title="A Synthetic Conference Paper",
        cover_date="2020-06-01",
        doi="10.9999/synthetic.reg.two",
        subtype_description="Conference Paper",
    )
    twin["subject-area"] = [{"@code": "3312"}]
    write_sealed_run(
        env.project.raw_dir,
        "20250102T000000Z-22222222",
        [twin],
        started_at=datetime(2025, 1, 2, tzinfo=UTC),
    )
    _build(env)
    _include(env.project, SEED)
    cid = env.candidate("A Synthetic Conference Paper", 2020, "10.9999/synthetic.reg.two")

    _refused(
        env,
        RegistrationRefusal,
        "already a Scopus record",
        lambda: env.register(cid, citation=_back()),
    )


def _always(status: int) -> httpx.MockTransport:
    return httpx.MockTransport(lambda _request: httpx.Response(status, json={}))


@pytest.mark.integration
def test_register_batch__semantic_scholar_down__openalex_rows_register_and_fallback_rows_refused(
    env: Env, tmp_path: Path
) -> None:
    rows = _five_rows()[:3]  # thesis and preprint from OpenAlex, the third needs the fallback
    path = _write_batch(tmp_path / "chased.csv", rows)

    result = register_batch(
        env.project,
        path,
        reviewer="sh",
        settings=Settings(),
        openalex_transport=httpx.MockTransport(_openalex_holds_nothing),
        s2_transport=_always(503),
        sleep=lambda _s: None,
        now=lambda: NOW,
        new_id=_ids(),
    )

    assert len(result.registered) == 2
    with (tmp_path / "chased.csv.refused.csv").open(encoding="utf-8") as handle:
        refused = list(csv.DictReader(handle))
    assert [r["title"] for r in refused] == ["A Workshop Paper Only Semantic Scholar Holds"]
    assert refused[0]["reason"].startswith("Semantic Scholar lookup failed: ")
    assert "HTTP 503" in refused[0]["reason"]


@pytest.mark.integration
def test_register_batch__doi_conflicting_with_an_earlier_paste__is_refused(
    env: Env, tmp_path: Path
) -> None:
    env.candidate("A Synthetic Thesis", 2021, "10.9999/synthetic.thesis")
    row = {**_five_rows()[0], "doi": "10.9999/synthetic.report"}
    path = _write_batch(tmp_path / "chased.csv", [row])

    result = register_batch(
        env.project,
        path,
        reviewer="sh",
        settings=Settings(),
        openalex_transport=httpx.MockTransport(_openalex_holds_nothing),
        s2_transport=httpx.MockTransport(_no_network),
        sleep=lambda _s: None,
        now=lambda: NOW,
        new_id=_ids(),
    )

    assert result.registered == []
    assert [reason for _row, reason in result.refused] == [
        "DOI conflict: the candidate was pasted before with a different DOI"
    ]


@pytest.mark.integration
def test_s2_capture__network_error__is_retried_then_refused_as_upstream(env: Env) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        raise httpx.ConnectTimeout("timed out", request=request)

    with pytest.raises(UpstreamError, match="a network error \\(ConnectTimeout\\)"):
        capture_semantic_scholar(
            env.project,
            dois=["10.48550/arxiv.2302.00002"],
            settings=Settings(),
            transport=httpx.MockTransport(handler),
            sleep=lambda _s: None,
        )
    assert len(calls) == 5  # one try and four retries


@pytest.mark.integration
def test_s2_sealed_manifests__unreadable_manifest__is_skipped(env: Env) -> None:
    run = env.project.raw_dir / SEMANTIC_SCHOLAR_DIRNAME / "20260101T000000Z-bad"
    run.mkdir(parents=True)
    (run / "manifest.json").write_text("{not json", encoding="utf-8")

    assert sealed_manifests(env.project.raw_dir / SEMANTIC_SCHOLAR_DIRNAME) == []
