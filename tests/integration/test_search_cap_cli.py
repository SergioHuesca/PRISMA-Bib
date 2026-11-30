"""#499: the request cap and the weekly quota stop a STANDARD search, which keeps its work.

The real ``prismabib search`` runs against the fake service of ``tests/paging_service.py``, which
counts every request it answers (retries included). Synthetic data only. How many counting
requests the split of ``_SPREAD`` takes depends on the year (the split runs to next year), so
:func:`_calibrate` asks a dry run instead of hard-coding it.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

import httpx
import pytest
import respx
import typer.main
from typer.testing import CliRunner

from prismabib.cli import app
from prismabib.project import Project
from prismabib.query import build_query_for_project
from prismabib.sources.ratelimit import RateLimiter
from prismabib.sources.scopus import ScopusClient
from tests.paging_service import FakeScopus

pytestmark = pytest.mark.integration

runner = CliRunner()
_URL = ScopusClient.SEARCH_ENDPOINT
_KEY = "test-scopus-key"
_ONE_PART = {2020: 60}  # one part: 1 counting request, 3 pages per pass
_SPREAD = dict.fromkeys(range(1990, 2025), 40)  # 1,400 records over several parts
_QUOTA = httpx.Response(
    429, headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "99999999999"}
)


class _Plan(NamedTuple):
    counting: int  # counting requests of the whole split
    parts: int
    per_pass: int  # page requests of one pass


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SCOPUS_API_KEY", _KEY)
    monkeypatch.setenv("OPENALEX_API_KEY", "test-openalex-key")
    monkeypatch.delenv("SCOPUS_INSTTOKEN", raising=False)
    fast = lambda *_a, **_k: RateLimiter(rate=10_000.0)  # noqa: E731
    monkeypatch.setattr("prismabib.capture.search_standard.RateLimiter", fast)
    monkeypatch.setattr("prismabib.sources.scopus.RateLimiter", fast)
    monkeypatch.setattr("tenacity.nap.time.sleep", lambda _s: None)


def _project(tmp_path: Path, view: str = "STANDARD") -> Project:
    project = Project.init(
        "demo",
        title="Demo",
        root=tmp_path,
        source_mode="scopus+openalex",
        actor="tester",
        search_view=view,  # type: ignore[arg-type]
    )
    toml = project.root / "project.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8").replace("terms = []", 'terms = ["carbon"]', 1),
        encoding="utf-8",
    )
    return project


def _search(tmp_path: Path, *args: str) -> object:
    return runner.invoke(
        app, ["search", "demo", "--root", str(tmp_path), *args], terminal_width=200
    )


def _cap(tmp_path: Path, cap: int, *args: str) -> object:
    return _search(tmp_path, "--scopus-budget", str(cap), *args)


def _counts(service: FakeScopus, since: int = 0) -> list[str]:
    return [r.query for r in service.requests[since:] if r.start is None]


def _pages(
    service: FakeScopus, since: int = 0, until: int | None = None
) -> list[tuple[int | None, str | None]]:
    return [(r.start, r.sort) for r in service.requests[since:until] if r.start is not None]


def _kept(project: Project) -> list[Path]:
    return sorted(p for p in project.raw_dir.glob("*") if p.is_file())


def _runs(project: Project) -> list[Path]:
    return [p for p in project.raw_dir.glob("*") if p.is_dir()]


def _out(result: object) -> str:
    return result.output  # type: ignore[attr-defined,no-any-return]


def _code(result: object) -> int:
    return result.exit_code  # type: ignore[attr-defined,no-any-return]


def _tree(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _calibrate(tmp_path: Path, service: FakeScopus) -> _Plan:
    """The plan of the service's data, by a dry run (inside ``respx.mock``); forgets its requests."""
    out = _out(_search(tmp_path, "--dry-run"))
    plan = _Plan(
        len(_counts(service)),
        int(re.search(r"Parts: (\d+)", out)[1]),  # type: ignore[index]
        int(re.search(r"Requests per pass: (\d+)", out)[1]),  # type: ignore[index]
    )
    service.requests.clear()
    return plan


def test_cap__counts_counting_and_pages__stops_before_the_next_request_and_resumes(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    service = FakeScopus(dict(_ONE_PART))
    with respx.mock:
        service.install(_URL)
        stopped = _cap(tmp_path, 3)  # 1 count + 2 pages
        resumed = _search(tmp_path)
    assert _code(stopped) == 1, _out(stopped)
    assert "request cap of 3" in _out(stopped)
    assert "resume" in _out(stopped)
    assert _code(resumed) == 0, _out(resumed)
    assert _pages(service) == [(0, None), (25, None), (50, None)]  # no page was read twice
    assert len(list(project.raw_dir.glob("*/manifest.json"))) == 1
    assert _kept(project) == []  # the first page written removed the counts


def test_cap__every_response_counts__a_retried_request_overshoots_and_no_page_is_read(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    service = FakeScopus(dict(_ONE_PART))
    service.respond = lambda n: httpx.Response(429) if n <= 2 else None  # transient, then served
    with respx.mock:
        service.install(_URL)
        result = _cap(tmp_path, 3)
    assert len(service.requests) == 3  # the retried count: three responses, one logical request
    assert _pages(service) == []
    assert _code(result) == 1, _out(result)
    assert "3 request" in _out(result)
    assert "plan needs 3 page requests" in _out(result)
    assert _runs(project) == []  # no run directory before the first page can be read


def test_cap__counting_unfinished__says_so_keeps_counts_and_makes_no_run(tmp_path: Path) -> None:
    project = _project(tmp_path)
    service = FakeScopus(dict(_SPREAD))
    with respx.mock:
        service.install(_URL)
        result = _cap(tmp_path, 3)
    assert _code(result) == 1, _out(result)
    assert "Counting is unfinished" in _out(result)
    assert "3 request" in _out(result)
    assert "resume" in _out(result)
    assert _pages(service) == []
    assert _runs(project) == []
    kept = _kept(project)
    assert len(kept) == 1
    text = kept[0].read_text(encoding="utf-8")
    assert _KEY not in text
    assert text.count("PUBYEAR") >= 2  # the ranges counted so far, with their totals


def test_counts__next_call_counts_the_whole_query_and_reuses_the_rest_then_names_the_plan(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    service = FakeScopus(dict(_SPREAD))
    with respx.mock:
        service.install(_URL)
        plan = _calibrate(tmp_path, service)
        _cap(tmp_path, 3)
        first = _counts(service)
        second = _cap(tmp_path, plan.counting - 2)  # the whole query and the counts not yet kept
        asked = _counts(service, len(first))
    assert asked[0] == first[0]  # the whole query is asked first, again
    assert set(first[1:]) & set(asked) == set()  # the kept ranges are not asked again
    assert len(asked) == plan.counting - 2
    assert _code(second) == 1, _out(second)
    assert "Counting is complete" in _out(second)
    assert f"plan needs {plan.per_pass} page requests" in _out(second)
    assert len(_kept(project)) == 1
    assert _runs(project) == []


def test_counts__first_page_with_another_total__discards_the_run_and_the_next_call_counts_afresh(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    service = FakeScopus(dict(_SPREAD))
    with respx.mock:
        service.install(_URL)
        plan = _calibrate(tmp_path, service)
        _cap(tmp_path, plan.counting)  # counted, no page yet
        service.page_total_shift = 1
        discarded = _search(tmp_path)
        after = len(service.requests)
        service.page_total_shift = 0
        fresh = _cap(tmp_path, plan.counting)
        asked = _counts(service, after)
    assert _code(discarded) == 1, _out(discarded)
    assert "discarded" in _out(discarded)
    assert len(asked) == plan.counting  # the counts were removed, so every query is asked again
    assert _code(fresh) == 1
    assert f"plan needs {plan.per_pass}" in _out(fresh)
    assert len(_kept(project)) == 1  # kept again by the fresh counting


def test_counts__whole_query_changed__drops_the_kept_counts(tmp_path: Path) -> None:
    project = _project(tmp_path)
    service = FakeScopus(dict(_SPREAD))
    with respx.mock:
        service.install(_URL)
        plan = _calibrate(tmp_path, service)
        _cap(tmp_path, 3)
        first = _counts(service)
        service.per_year[2000] += 1  # the whole query is now 1,401
        _cap(tmp_path, plan.counting)  # stops after counting: the counts are kept again
        asked = _counts(service, len(first))
    assert set(first) <= set(asked)  # the kept ranges were counted again
    assert len(_kept(project)) == 1


def test_counts__parts_that_do_not_add_up__remove_the_counts(tmp_path: Path) -> None:
    project = _project(tmp_path)
    middle = f"({build_query_for_project(project)}) AND PUBYEAR > 1899 AND PUBYEAR < "
    service = FakeScopus(dict(_SPREAD), lies={f"{middle}{datetime.now(UTC).year + 2}": 1_399})
    with respx.mock:
        service.install(_URL)
        _cap(tmp_path, 3)  # keeps the whole query, the first edge and the middle (one short)
        assert len(_kept(project)) == 1
        result = _search(tmp_path)
    assert _code(result) == 1, _out(result)
    assert "add up" in _out(result)
    assert _kept(project) == []
    assert _runs(project) == []


@pytest.mark.parametrize("content", ["not json", '{"counts": 7}', '{"counts": {"q": "x"}}', ""])
def test_counts__unreadable_file__is_ignored_and_never_taken_for_a_run(
    tmp_path: Path, content: str
) -> None:
    project = _project(tmp_path)
    service = FakeScopus(dict(_ONE_PART))
    with respx.mock:
        service.install(_URL)
        _cap(tmp_path, 1)  # keeps a counts file
        (counts,) = _kept(project)
        counts.write_text(content, encoding="utf-8")
        result = _search(tmp_path)
    assert _code(result) == 0, _out(result)
    assert len(list(project.raw_dir.glob("*/manifest.json"))) == 1


def test_counts__a_search_with_nothing_found__seals_and_leaves_no_counts(tmp_path: Path) -> None:
    project = _project(tmp_path)
    service = FakeScopus({})
    with respx.mock:
        service.install(_URL)
        result = _search(tmp_path)
    assert _code(result) == 0, _out(result)
    assert _kept(project) == []


def test_counts__are_not_a_run_for_status_source_mode_or_the_gui(tmp_path: Path) -> None:
    from prismabib.gui.capture_layer import _scopus_runs
    from prismabib.source_mode import _scopus_search_runs

    project = _project(tmp_path)
    service = FakeScopus(dict(_SPREAD))
    with respx.mock:
        service.install(_URL)
        _cap(tmp_path, 3)
    assert len(_kept(project)) == 1
    assert _scopus_search_runs(project) == []
    assert list(_scopus_runs(project)) == []
    built = runner.invoke(app, ["build", "demo", "--root", str(tmp_path)])
    assert "Traceback" not in built.output


def test_dry_run__reads_kept_counts_but_writes_nothing(tmp_path: Path) -> None:
    project = _project(tmp_path)
    service = FakeScopus(dict(_SPREAD))
    with respx.mock:
        service.install(_URL)
        plan = _calibrate(tmp_path, service)
        _cap(tmp_path, 3)
        before, after = _tree(tmp_path), len(service.requests)
        result = _search(tmp_path, "--dry-run")
        asked = _counts(service, after)
    assert _code(result) == 0, _out(result)
    assert len(asked) == plan.counting - 2  # the kept ranges are not asked
    assert _tree(tmp_path) == before
    assert len(_kept(project)) == 1


def test_dry_run__stopped_by_the_cap__exits_non_zero_names_the_dry_run_and_writes_nothing(
    tmp_path: Path,
) -> None:
    _project(tmp_path)
    service = FakeScopus(dict(_SPREAD))
    before = _tree(tmp_path)
    with respx.mock:
        service.install(_URL)
        result = _cap(tmp_path, 2, "--dry-run")
    assert _code(result) == 1, _out(result)
    assert "dry run" in _out(result).lower()
    assert "resume" in _out(result)
    assert "Everything fetched so far is saved" not in _out(result)
    assert _tree(tmp_path) == before


def test_dry_run__stopped_by_the_weekly_quota__does_not_say_that_work_is_saved(
    tmp_path: Path,
) -> None:
    _project(tmp_path)
    service = FakeScopus(dict(_SPREAD), respond=lambda n: _QUOTA if n == 2 else None)
    before = _tree(tmp_path)
    with respx.mock:
        service.install(_URL)
        result = _search(tmp_path, "--dry-run")
    assert _code(result) == 1, _out(result)
    assert "weekly" in _out(result)
    assert "resume" in _out(result)
    assert "Everything fetched so far is saved" not in _out(result)
    assert _tree(tmp_path) == before


def _unfinished(tmp_path: Path, service: FakeScopus) -> tuple[Project, _Plan]:
    """A STANDARD run holding 2 pages of the search (inside ``respx.mock``)."""
    project = _project(tmp_path)
    service.install(_URL)
    plan = _calibrate(tmp_path, service)
    _cap(tmp_path, plan.counting + 2)
    return project, plan


def test_cap__resumed_run_below_parts_plus_two__sends_no_request_and_keeps_the_run(
    tmp_path: Path,
) -> None:
    service = FakeScopus(dict(_SPREAD))
    with respx.mock:
        project, plan = _unfinished(tmp_path, service)
        before = len(service.requests)
        result = _cap(tmp_path, plan.parts + 1)  # the whole query, every part, one page: parts + 2
    assert len(service.requests) == before
    assert _code(result) == 1, _out(result)
    assert f"smallest cap that can read a page is {plan.parts + 2}" in _out(result)
    assert (next(iter(_runs(project))) / "cursor.json").is_file()
    assert not list(project.raw_dir.glob("*/manifest.json"))


def test_quota__stops_the_recount__reads_no_page_and_the_next_call_recounts_in_full(
    tmp_path: Path,
) -> None:
    service = FakeScopus(dict(_SPREAD))
    with respx.mock:
        project, plan = _unfinished(tmp_path, service)
        before = len(service.requests)
        service.respond = lambda n: _QUOTA if n == before + 2 else None
        stopped = _search(tmp_path)
        service.respond = None
        mid = len(service.requests)
        resumed = _cap(tmp_path, plan.parts + 2)
    assert _pages(service, before, mid) == []
    assert _code(stopped) == 1, _out(stopped)
    assert "recount" in _out(stopped)
    assert "2 request" in _out(stopped)
    assert "no page was read" in _out(stopped)
    assert len(_counts(service, mid)) == plan.parts + 1  # the whole query and every part, in full
    assert "Resuming run" in _out(resumed)
    assert (next(iter(_runs(project))) / "cursor.json").is_file()


def test_quota__stops_reading__keeps_the_work_says_it_can_resume_and_repeats_no_read(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    service = FakeScopus(dict(_ONE_PART), respond=lambda n: _QUOTA if n == 3 else None)
    with respx.mock:
        service.install(_URL)
        stopped = _search(tmp_path)
        service.respond = None
        resumed = _search(tmp_path)
    assert _code(stopped) == 1, _out(stopped)
    assert "weekly" in _out(stopped)
    assert "resume" in _out(stopped)
    assert _code(resumed) == 0, _out(resumed)
    # offset 25 is asked twice: the first answer was the refusal, so no answered page is repeated
    assert _pages(service) == [(0, None), (25, None), (25, None), (50, None)]
    assert len(list(project.raw_dir.glob("*/manifest.json"))) == 1


def test_cap__cut_pass__continues_at_its_next_offset_with_the_same_sort_order(
    tmp_path: Path,
) -> None:
    lost = "2-s2.0-202000055"  # the last record, so the default order is one record short
    service = FakeScopus(dict(_ONE_PART), lose={None: [lost]})
    _project(tmp_path)
    with respx.mock:
        service.install(_URL)
        cut = _cap(tmp_path, 5)  # 1 count, 3 pages of pass 1, the first page of pass 2
        resumed = _search(tmp_path)
    assert _code(cut) == 1, _out(cut)
    assert _pages(service) == [
        (0, None),
        (25, None),
        (50, None),
        (0, "+orig-load-date"),
        (25, "+orig-load-date"),
        (50, "+orig-load-date"),
    ]
    assert _code(resumed) == 0, _out(resumed)


def test_cap__on_a_complete_search__is_refused_before_any_request(tmp_path: Path) -> None:
    _project(tmp_path, "COMPLETE")
    service = FakeScopus(dict(_ONE_PART))
    with respx.mock:
        service.install(_URL)
        result = _cap(tmp_path, 10)
    assert service.requests == []
    assert _code(result) == 1, _out(result)
    assert "COMPLETE" in _out(result)


def test_search_help__describes_the_cap_and_its_overshoot() -> None:
    # Declared params, not rendered help: rich colours split the option name on CI.
    params = typer.main.get_command(app).commands["search"].params  # type: ignore[attr-defined]
    option = next(p for p in params if "--scopus-budget" in p.opts)
    text = re.sub(r"\s+", " ", option.help or "")
    assert "at most 4" in text
    assert "retries" in text
