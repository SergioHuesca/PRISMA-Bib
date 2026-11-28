"""#500: numbers and methods text of a STANDARD project, from the paging records (synthetic data).

Each test names the defect it fails on.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from prismabib.errors import StoreError
from prismabib.project import Project
from prismabib.report.fill import fill_manuscript
from prismabib.report.numbers import numbers_map
from prismabib.store.load import build_store
from tests.store_helpers import make_entry, scopus_affiliation, write_sealed_run

pytestmark = pytest.mark.integration

RUN_A, RUN_A2, RUN_B = (f"2026010{n}T000000Z-{c * 8}" for n, c in ((1, "a"), (2, "b"), (3, "c")))
VIEW_KEY = "methods.search_view_sentence"
FOUND_KEY = "methods.standard_search_sentence"


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def _paging_record(parts: int, passes: int, *, beyond: bool = False) -> dict[str, Any]:
    body: dict[str, Any] = {
        "version": 1,
        "view": "STANDARD",
        "beyond_measured_size": beyond,
        "outcome": "sealed",
        "parts": [{"label": f"p{i}", "total": 1, "distinct": 1} for i in range(parts)],
        "passes": [{"part": 0, "pass": i + 1} for i in range(passes)],
    }
    return {**body, "digest": hashlib.sha256(_canonical(body)).hexdigest()}


def _run(
    project: Project,
    run_id: str,
    query: str,
    *,
    parts: int = 1,
    passes: int = 1,
    beyond: bool = False,
    view: str = "STANDARD",
) -> Path:
    entry = make_entry(
        eid=f"2-s2.0-{run_id[:8]}1",
        affiliation=[scopus_affiliation("University of Lima", "Lima", "Peru")],
    )
    run = write_sealed_run(
        project.raw_dir,
        run_id,
        [entry],
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        query=query,
        view=view,
    )
    if view == "STANDARD":
        record = _paging_record(parts, passes, beyond=beyond)
        (run / "paging-record.json").write_text(json.dumps(record), encoding="utf-8")
    return run


def _standard_project(tmp_path: Path) -> Project:
    return Project.init(
        "std",
        title="Std",
        root=tmp_path,
        source_mode="scopus+openalex",
        actor="tester",
        search_view="STANDARD",
    )


def _numbers(project: Project) -> dict[str, Any]:
    build_store(project, rebuild=True)
    return numbers_map(project)


def test_numbers__standard_project__states_the_view_and_sums_the_earliest_run_of_each_query(
    tmp_path: Path,
) -> None:
    """Fails if a later run of the same query is summed, or a distinct query is left out."""
    project = _standard_project(tmp_path)
    _run(project, RUN_A, "q one", parts=3, passes=4)
    _run(project, RUN_A2, "q one", parts=9, passes=9)  # a later run of the same query
    _run(project, RUN_B, "q two", parts=2, passes=2)
    numbers = _numbers(project)
    view = numbers[VIEW_KEY]
    assert "Search view" in view and "STANDARD" in view
    assert "5 parts" in view and "6 passes" in view
    assert "distinct records equal" in view
    assert "beyond the measured size" not in view
    found = numbers[FOUND_KEY]
    assert "Scopus STANDARD" in found
    assert "OpenAlex or manual entry" in found
    assert "per record entry" in found
    assert "COMPLETE" not in numbers["methods.cascade_sentence"]
    assert "Scopus search" in numbers["methods.cascade_sentence"]


def test_numbers__standard_run_beyond_the_measured_size__says_so(tmp_path: Path) -> None:
    """Fails if the size bound is left out of the methods text when it was exceeded."""
    project = _standard_project(tmp_path)
    _run(project, RUN_A, "q one", beyond=True)
    assert "beyond the measured size of 6,602" in _numbers(project)[VIEW_KEY]


def test_numbers__missing_paging_record__is_refused_naming_the_run(tmp_path: Path) -> None:
    """Fails if a STANDARD run without its paging record is reported anyway."""
    project = _standard_project(tmp_path)
    run = _run(project, RUN_A, "q one")
    build_store(project, rebuild=True)
    (run / "paging-record.json").unlink()
    with pytest.raises(StoreError, match=RUN_A):
        numbers_map(project)


def test_numbers__altered_paging_record__is_refused_on_its_digest(tmp_path: Path) -> None:
    """Fails if a paging record whose content changed after sealing is trusted."""
    project = _standard_project(tmp_path)
    run = _run(project, RUN_A, "q one", parts=2)
    build_store(project, rebuild=True)
    path = run / "paging-record.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    record["parts"] = record["parts"][:1]
    path.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(StoreError, match="digest"):
        numbers_map(project)


def test_numbers__complete_project__has_no_standard_keys_and_reads_no_paging_file(
    tmp_path: Path,
) -> None:
    """Fails if a COMPLETE project gains a key or needs a paging record."""
    project = Project.init("cmp", title="Cmp", root=tmp_path)
    _run(project, RUN_A, "q one", view="COMPLETE")
    numbers = _numbers(project)
    assert VIEW_KEY not in numbers and FOUND_KEY not in numbers
    assert "COMPLETE" in numbers["methods.cascade_sentence"]


def test_fill__manuscript_that_does_not_cite_the_standard_keys__still_fills() -> None:
    """Fails if the new keys were not under the optional ``methods.`` prefix."""
    numbers = {"corpus.size": 3, VIEW_KEY: "a sentence", FOUND_KEY: "another"}
    assert fill_manuscript("{{corpus.size}} records", numbers) == "3 records"
