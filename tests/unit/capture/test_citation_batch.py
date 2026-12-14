"""Pure parts of ``prismabib register-batch`` (ADR 0050): the file reader and the near-match test."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from prismabib.capture import citation_batch
from prismabib.capture.candidates import CandidateEvent, CandidateRow, CandidateView
from prismabib.errors import ValidationError

pytestmark = pytest.mark.unit

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "openalex" / "work_registration.json"
TS = datetime(2026, 12, 14, tzinfo=UTC)


def _work() -> dict[str, Any]:
    results: list[dict[str, Any]] = json.loads(FIXTURE.read_text(encoding="utf-8"))["results"]
    return copy.deepcopy(results[0])


def _candidate(title: str, year: int) -> CandidateView:
    event = CandidateEvent.from_row(
        CandidateRow(title=title, year=year), reviewer="r", pasted_at=TS
    )
    return CandidateView(event=event, doi=None)


def test_near__same_title_in_another_year__is_a_near_match() -> None:
    work = _work()
    near = _candidate(work["title"], work["publication_year"] + 1)

    assert citation_batch._near(near, [("openalex/r/response-0000.jsonl", [work])])


def test_near__the_exact_match__is_not_a_near_match() -> None:
    work = _work()
    exact = _candidate(work["title"], work["publication_year"])

    assert not citation_batch._near(exact, [("openalex/r/response-0000.jsonl", [work])])


def test_near__an_unrelated_title__is_not_a_near_match() -> None:
    work = _work()
    far = _candidate("An entirely different paper about something else", work["publication_year"])

    assert not citation_batch._near(far, [("openalex/r/response-0000.jsonl", [work])])
    assert not citation_batch._near(far, [])


def test_read_candidate_file__missing_column__is_refused_naming_it(tmp_path: Path) -> None:
    path = tmp_path / "c.csv"
    path.write_text("title,year,direction,round\nA,2020,backward,1\n", encoding="utf-8")

    with pytest.raises(ValidationError, match="seed_record_id"):
        citation_batch.read_candidate_file(path)


def test_read_candidate_file__rows__keep_their_file_line(tmp_path: Path) -> None:
    path = tmp_path / "c.csv"
    path.write_text(
        "title,year,seed_record_id,direction,round,doi\n"
        "A paper,2020,scopus:1,backward,1,10.1/X\n"
        "Another paper,2021,scopus:1,forward,2,\n",
        encoding="utf-8",
    )

    header, rows = citation_batch.read_candidate_file(path)

    assert header[:5] == list(citation_batch.REQUIRED_COLUMNS)
    assert [row.line for row in rows] == [2, 3]
    assert rows[0].direction == "backward"
    assert rows[1].round == 2
