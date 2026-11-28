"""Pins of one COMPLETE project's outputs, taken before the Search view work (spec #490, ticket #492).

Four outputs of the same synthetic project are pinned, each in its own snapshot so that a change
to one names itself: the Layer 1 table checksums, ``numbers.json`` (without its ``methods.*``
snippets), the methods snippets, and the flow diagram. The project holds two sealed search runs
that overlap, an Abstract Retrieval run with a refused and a not-found record, two OpenAlex runs,
Scopus cascade runs of both levels (STANDARD and META), a Registered record, an abstract conflict
and a subject-area restriction. Every body is synthetic. Regenerate only on a deliberate change:
``python -m tests.golden.report.test_complete_project``.
"""

from __future__ import annotations

import json
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from prismabib.capture.candidates import CandidateLog
from prismabib.capture.manifest import AbstractUnavailable
from prismabib.prisma.flow import compute_flow_counts_with_orphans
from prismabib.project import Project
from prismabib.report.flow_diagram import flow_diagram_svg
from prismabib.report.numbers import numbers_map
from prismabib.store.checksums import table_checksums
from prismabib.store.db import connect
from prismabib.store.load import build_store
from tests.integration.capture.test_registrations import DOI_ONE, TITLE_ONE, Env
from tests.prisma_helpers import CriteriaSpec, write_criteria
from tests.store_helpers import (
    make_abstract_entry,
    make_entry,
    make_openalex_work,
    scopus_affiliation,
    write_sealed_abstract_run,
    write_sealed_cascade_run,
    write_sealed_openalex_run,
    write_sealed_run,
)

_SNAPSHOTS = Path(__file__).parent / "__snapshots__"
_TABLES_PATH = _SNAPSHOTS / "complete_table_checksums.json"
_NUMBERS_PATH = _SNAPSHOTS / "complete_numbers.json"
_METHODS_PATH = _SNAPSHOTS / "complete_methods.json"
_FLOW_PATH = _SNAPSHOTS / "complete_flow_diagram.svg"

_ID_PREFIX = "2-s2.0-8000000000"


def _eid(n: int) -> str:
    return f"{_ID_PREFIX}{n:02d}"


def _doi(n: int) -> str:
    return f"10.1000/pin{n}"


def _entry(n: int, **kwargs: Any) -> dict[str, Any]:
    return make_entry(eid=_eid(n), title=f"Pinned Study {n}", **kwargs)


def _search_entries() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    first = [
        _entry(  # complete in Scopus: its abstract disagrees with OpenAlex's (a field conflict)
            1,
            cover_date="2020-03-01",
            doi=_doi(1),
            description="Scopus abstract one",
            authkeywords="Graphs | Vision",  # pragma: allowlist secret
            author=[{"authid": "A1", "surname": "Smith", "given-name": "Ann"}],
            affiliation=[
                {"afid": "60001", "affilname": "MIT", "affiliation-country": "United States"}
            ],
        ),
        _entry(2, cover_date="2021-03-01", doi=_doi(2), description=None),
        _entry(3, cover_date="2022-03-01", description=None),  # no DOI: Abstract Retrieval 404
        _entry(4, cover_date="2021-05-01", doi=_doi(4), description=None),  # refused (403)
        _entry(6, cover_date="2019-03-01", doi=_doi(6), description=None),  # cascade STANDARD
        _entry(7, cover_date="2018-03-01", description=None),  # no DOI: cascade META by id
    ]
    second = [
        _entry(1, cover_date="2020-03-01", doi=_doi(1), description="Scopus abstract one"),
        _entry(8, cover_date="2017-03-01", doi=_doi(8)),
    ]
    return first, second


def _body(view: str, n: int, *affiliations: dict[str, str]) -> dict[str, Any]:
    if view == "STANDARD":
        entry: dict[str, Any] = {"dc:identifier": f"SCOPUS_ID:{_eid(n).split('-')[-1]}"}
        entry["prism:doi"] = _doi(n)
        entry["affiliation"] = list(affiliations)
        return {"search-results": {"entry": [entry]}}
    coredata = {"dc:identifier": f"SCOPUS_ID:{_eid(n).split('-')[-1]}"}
    return {
        "abstracts-retrieval-response": {"coredata": coredata, "affiliation": list(affiliations)}
    }


def build_complete_project(base: Path) -> Project:
    """Build the pinned COMPLETE project under ``base`` and load its store."""
    project = Project.init("complete-pin", title="Complete pin", root=base)
    write_criteria(project, CriteriaSpec(subject_areas=("COMP",)))
    first, second = _search_entries()
    write_sealed_run(
        project.raw_dir,
        "20250101T000000Z-11111111",
        first,
        started_at=datetime(2025, 1, 1, tzinfo=UTC),
        query='TITLE-ABS-KEY("pin one")',
        total_results=len(first),
    )
    write_sealed_run(
        project.raw_dir,
        "20250102T000000Z-22222222",
        second,
        started_at=datetime(2025, 1, 2, tzinfo=UTC),
        query='TITLE-ABS-KEY("pin two")',
        total_results=len(second),
    )
    area = [{"@code": "1700", "@abbrev": "COMP", "$": "Computer Science"}]
    other = [{"@code": "2202", "@abbrev": "ENGI", "$": "Aerospace Engineering"}]
    write_sealed_abstract_run(
        project.raw_dir,
        "20250103T000000Z-33333333",
        [
            make_abstract_entry(eid=_eid(1), subject_areas=area),
            make_abstract_entry(eid=_eid(2), subject_areas=other),
            make_abstract_entry(eid=_eid(6), subject_areas=area),
            make_abstract_entry(eid=_eid(7), subject_areas=area),
            make_abstract_entry(eid=_eid(8), subject_areas=area),
        ],
        started_at=datetime(2025, 1, 3, tzinfo=UTC),
        unavailable=[
            AbstractUnavailable(record_id=f"scopus:{_eid(3)}", http_status=404, reason="not_found"),
            AbstractUnavailable(
                record_id=f"scopus:{_eid(4)}", http_status=403, reason="not_entitled"
            ),
        ],
    )
    for run_id, works in (
        (
            "20250104T000000Z-aaaaaaaa",
            [
                make_openalex_work(
                    openalex_id="https://openalex.org/W1",
                    doi=_doi(1),
                    title="Pinned Study 1",
                    year=2020,
                    abstract_words=["Other", "words"],
                )
            ],
        ),
        (
            "20250105T000000Z-bbbbbbbb",
            [
                make_openalex_work(
                    openalex_id="https://openalex.org/W2",
                    doi=_doi(2),
                    title="Pinned Study 2",
                    year=2021,
                    abstract_words=["An", "abstract"],
                    authors=["Carla Diaz"],
                    institutions=[("Seoul National University", "KR")],
                    topics=["T"],
                )
            ],
        ),
    ):
        dois = [w["doi"].removeprefix("https://doi.org/") for w in works]
        write_sealed_openalex_run(
            project.raw_dir,
            run_id,
            [{"lookup": "doi_batch", "identifiers": dois, "works": works}],
        )
    mit = scopus_affiliation("MIT", "Cambridge", "United States")
    kaist = scopus_affiliation("KAIST", "Daejeon", "South Korea")
    write_sealed_cascade_run(
        project.raw_dir,
        "20260101T000000Z-cccccccc",
        [{"view": "STANDARD", "identifiers": [_doi(6)], "body": _body("STANDARD", 6, mit)}],
    )
    write_sealed_cascade_run(
        project.raw_dir,
        "20260102T000000Z-dddddddd",
        [
            {
                "view": "META",
                "identifiers": [_eid(7).split("-")[-1]],
                "body": _body("META", 7, kaist),
            }
        ],
    )
    env = Env(project, CandidateLog(project.root / "decisions" / "candidates.jsonl"))
    env.write_run()
    env.register(env.candidate(TITLE_ONE, 2021, DOI_ONE))
    build_store(project, rebuild=True)
    return project


def _outputs(base: Path) -> dict[str, Any]:
    project = build_complete_project(base)
    connection = connect(project, read_only=True)
    try:
        tables = table_checksums(connection)
    finally:
        connection.close()
    numbers = numbers_map(project)
    counts, orphans = compute_flow_counts_with_orphans(project)
    return {
        "tables": {"table_checksums": tables},
        "numbers": {k: v for k, v in numbers.items() if not k.startswith("methods.")},
        "methods": {k: v for k, v in numbers.items() if k.startswith("methods.")},
        "flow": flow_diagram_svg(
            counts, title=project.title, orphaned_decisions=len(orphans), mode=project.source_mode
        ),
    }


def _json(value: Any) -> str:
    return json.dumps(value, indent=2, sort_keys=True) + "\n"


@pytest.fixture(scope="module")
def outputs(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    return _outputs(tmp_path_factory.mktemp("complete"))


@pytest.mark.golden
def test_complete_project__table_checksums__match_golden(outputs: dict[str, Any]) -> None:
    assert _json(outputs["tables"]) == _TABLES_PATH.read_text(encoding="utf-8")


@pytest.mark.golden
def test_complete_project__numbers__match_golden(outputs: dict[str, Any]) -> None:
    assert _json(outputs["numbers"]) == _NUMBERS_PATH.read_text(encoding="utf-8")


@pytest.mark.golden
def test_complete_project__methods_text__matches_golden(outputs: dict[str, Any]) -> None:
    assert _json(outputs["methods"]) == _METHODS_PATH.read_text(encoding="utf-8")


@pytest.mark.golden
def test_complete_project__flow_diagram__matches_golden(outputs: dict[str, Any]) -> None:
    assert outputs["flow"] == _FLOW_PATH.read_text(encoding="utf-8")


if __name__ == "__main__":  # pragma: no cover - the reviewed way to write the snapshots
    with tempfile.TemporaryDirectory() as tmp:
        result = _outputs(Path(tmp))
    for path, text in (
        (_TABLES_PATH, _json(result["tables"])),
        (_NUMBERS_PATH, _json(result["numbers"])),
        (_METHODS_PATH, _json(result["methods"])),
        (_FLOW_PATH, result["flow"]),
    ):
        path.write_text(text, encoding="utf-8", newline="\n")
    sys.stdout.write("written\n")
