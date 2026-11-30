"""#497: a STANDARD search repeats passes in alternating sort orders until a part is complete.

Synthetic records; the fake service at the HTTP boundary loses and repeats records per sort order.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import respx

from prismabib.capture.layout import RUN_MANIFEST_FILENAME
from prismabib.capture.manifest import RunManifest
from prismabib.capture.search_standard import (
    PAGING_RECORD_FILENAME,
    IncompleteSearchError,
    capture_standard_search,
)
from prismabib.config import Settings
from prismabib.project import Project
from prismabib.sources.ratelimit import RateLimiter
from prismabib.sources.scopus import ScopusClient
from tests.paging_service import FakeScopus, eid

pytestmark = pytest.mark.integration

_URL = ScopusClient.SEARCH_ENDPOINT
_LOAD = "+orig-load-date"
_ONE_PART = {2020: 60}


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)


def _project(tmp_path: Path) -> Project:
    return Project.init(
        "demo",
        title="Demo",
        root=tmp_path,
        source_mode="scopus+openalex",
        actor="tester",
        search_view="STANDARD",
    )


def _run(project: Project) -> RunManifest:
    return capture_standard_search(
        project,
        query='TITLE-ABS-KEY("carbon")',
        settings=Settings(scopus_api_key="test-scopus-key", openalex_api_key="test-openalex-key"),
        rate_limiter=RateLimiter(rate=10_000.0),
    )


def _record(project: Project) -> dict[str, object]:
    (run_dir,) = [d for d in project.raw_dir.iterdir() if d.is_dir()]
    return json.loads((run_dir / PAGING_RECORD_FILENAME).read_text(encoding="utf-8"))


def test_search__a_record_lost_in_one_order__is_recovered_by_a_second_pass(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    service = FakeScopus(_ONE_PART, lose={None: {eid(2020, 3)}})
    with respx.mock:
        service.install(_URL)
        manifest = _run(project)
    assert manifest.total_results == 60
    record = _record(project)
    assert [(p["pass"], p["sort"], p["distinct"]) for p in record["passes"]] == [  # type: ignore[attr-defined]
        (1, None, 59),
        (2, _LOAD, 60),
    ]
    assert [r.sort for r in service.pages if r.start == 0][1:] == [_LOAD]


def test_search__a_repeated_entry__is_counted_and_never_identified(tmp_path: Path) -> None:
    project = _project(tmp_path)
    # A repeat in the default order pushes the last record off the end of the pass.
    service = FakeScopus(_ONE_PART, repeat={None: {eid(2020, 5)}})
    with respx.mock:
        service.install(_URL)
        manifest = _run(project)
    record = _record(project)
    assert manifest.total_results == 60  # the repeat is not added to what was identified
    assert record["parts"][0]["distinct"] == 60  # type: ignore[index]
    assert record["repeated_entries"] >= 1  # type: ignore[operator]
    assert all("repeated" in p for p in record["passes"])  # type: ignore[attr-defined]


def test_search__a_record_lost_in_every_pass__stops_at_five_and_reports_the_missing(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    service = FakeScopus(_ONE_PART, drop={eid(2020, 3), eid(2020, 4)})
    with respx.mock:
        service.install(_URL)
        with pytest.raises(IncompleteSearchError, match="2 of 60"):
            _run(project)
    first_pages = [r.sort for r in service.pages if r.start == 0]
    assert first_pages == [None, _LOAD, None, _LOAD, None]
    (run_dir,) = [d for d in project.raw_dir.iterdir() if d.is_dir()]
    assert not (run_dir / RUN_MANIFEST_FILENAME).exists()
    record = json.loads((run_dir / PAGING_RECORD_FILENAME).read_text(encoding="utf-8"))
    assert record["outcome"] == "incomplete"  # #498: the outcome is recorded in an unsealed run
