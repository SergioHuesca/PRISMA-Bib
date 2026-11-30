"""#501: a STANDARD search from the capture screen, over a fake Scopus service (synthetic data).

The Query form is not touched here; the project is saved with terms and 1990-2024. Keys are long and
distinctive (redaction is global).
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest
import respx

pytest.importorskip("panel")

import panel as pn

from prismabib.capture.layout import is_sealed
from prismabib.gui import capture_layer as cl
from prismabib.gui import service, tasks
from prismabib.gui.capture import build_capture
from prismabib.gui.capture_layer import CaptureState as S
from prismabib.gui.query_form_model import QueryInputs
from prismabib.gui.size_check import build_size_check
from prismabib.project import Project
from prismabib.query import build_query_for_project
from prismabib.sources.ratelimit import RateLimiter
from prismabib.sources.scopus import ScopusClient
from prismabib.user_settings import USER_FILE_OVERRIDE_VAR, write_user_settings
from tests.integration.gui.helpers import returns_while_held, wait_for
from tests.integration.gui.helpers import text as _text
from tests.paging_service import FakeScopus, Request, eid

pytestmark = pytest.mark.integration

_URL = ScopusClient.SEARCH_ENDPOINT
_SCOPUS = "gui-standard-search-scopus-key-5d1e9a07"  # pragma: allowlist secret
_OPENALEX = "gui-standard-search-openalex-key-8b2c4f63"  # pragma: allowlist secret
_ONE_PART = {2020: 60}  # three pages of 25, 25 and 10
_BIG = dict.fromkeys(range(1990, 2025), 200)  # 7,000 records: beyond the measured size
_QUOTA = httpx.Response(
    429, headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "99999999999"}
)


@pytest.fixture(autouse=True)
def _env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    user_file = tmp_path / "settings.env"
    monkeypatch.setenv(USER_FILE_OVERRIDE_VAR, str(user_file))
    for var in ("SCOPUS_API_KEY", "OPENALEX_API_KEY", "SCOPUS_INSTTOKEN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)
    write_user_settings({"SCOPUS_API_KEY": _SCOPUS, "OPENALEX_API_KEY": _OPENALEX}, user_file)
    monkeypatch.setattr(
        "prismabib.capture.search_standard.RateLimiter", lambda: RateLimiter(rate=10_000.0)
    )
    tasks.reset_runners()
    yield
    tasks.reset_runners()


def _project(tmp_path: Path, *, standard: bool = True) -> Project:
    project = service.create_project(
        "demo",
        title="Demo",
        root=tmp_path / "p",
        source_mode="scopus+openalex",
        reviewer="A",
        search_view="STANDARD" if standard else None,
    )
    with service.Session(project) as session:
        service.save_query(session, QueryInputs(terms=["carbon"], year_start=1990, year_end=2024))
    return project


def _start(project: Project) -> None:
    cl.note_size_check(project, build_query_for_project(project))
    with service.Session(project) as session:
        cl.start_capture(session, confirmed=True)


def _finish(project: Project) -> cl.CaptureStatus:
    tasks.runner_for(project).join(30)
    return cl.capture_status(project)


def _hold_at_page(service_: FakeScopus, page: int) -> tuple[threading.Event, threading.Event]:
    """Make ``service_`` wait once ``page`` pages were asked; returns ``(arrived, release)``."""
    arrived, release = threading.Event(), threading.Event()

    def on_page(_request: Request) -> None:
        if len(service_.pages) == page:
            arrived.set()
            assert release.wait(10)

    service_.on_page = on_page
    return arrived, release


def _screen(project: Project) -> str:
    return _text(build_capture(project))


def test_progress__shows_distinct_records_against_the_total_while_it_runs(tmp_path: Path) -> None:
    project, fake = _project(tmp_path), FakeScopus(dict(_ONE_PART))
    arrived, release = _hold_at_page(fake, 2)
    with respx.mock:
        fake.install(_URL)
        _start(project)
        assert arrived.wait(10)
        status = wait_for(lambda: cl.capture_status(project), lambda s: s.records_seen >= 25)
        shown = returns_while_held(lambda: _screen(project), release)
        _finish(project)

    assert (status.state, status.records_seen, status.total_results) == (S.RUNNING, 25, 60)
    assert "Records seen: 25 of 60" in shown


def test_progress__a_repeated_entry__is_not_counted_twice(tmp_path: Path) -> None:
    project = _project(tmp_path)
    fake = FakeScopus(dict(_ONE_PART), repeat={None: {eid(2020, 0)}})
    seen: list[int] = []
    with respx.mock:
        fake.install(_URL)
        _start(project)
        wait_for(
            lambda: seen.append(cl.capture_status(project).records_seen) or seen,
            lambda _s: not tasks.runner_for(project).status().running,
        )
    assert max(seen) <= 60


def test_incomplete__ends_as_an_error_listing_the_missing_records_and_stays_resumable(
    tmp_path: Path,
) -> None:
    project, fake = _project(tmp_path), FakeScopus(dict(_ONE_PART), drop={eid(2020, 3)})
    with respx.mock:
        fake.install(_URL)
        _start(project)
        status = _finish(project)
        fake.drop = ()
        _start(project)
        done = _finish(project)

    assert status.state is S.UNSEALED
    assert "Missing records by part" in status.message and "1 of 60" in status.message
    assert "Correct the entry" not in status.message
    assert done.state is S.SEALED
    assert status.run_id is not None and is_sealed(project.raw_dir / status.run_id)


def test_discarded__says_why_after_the_run_that_found_it_and_after_a_reopen(
    tmp_path: Path,
) -> None:
    project, fake = _project(tmp_path), FakeScopus(dict(_ONE_PART))
    arrived, release = _hold_at_page(fake, 1)
    with respx.mock:
        fake.install(_URL)
        _start(project)
        assert arrived.wait(10)
        cl.cancel_capture(project)
        release.set()
        assert _finish(project).state is S.UNSEALED
        fake.per_year[2020] = 61  # the recount finds a different total
        _start(project)
        found = _finish(project)

    assert found.state is S.DISCARDED and "61" in found.message
    tasks.reset_runners()  # the app was restarted: only the disk is left
    reopened = cl.capture_status(project)
    assert reopened.state is S.DISCARDED and "61" in reopened.message


def test_weekly_quota__while_counting__says_counting_is_unfinished_not_that_pages_were_read(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    fake = FakeScopus(dict(_BIG), respond=lambda n: _QUOTA if n == 2 else None)
    with respx.mock:
        fake.install(_URL)
        _start(project)
        status = _finish(project)
    shown = _screen(project)

    assert status.state is S.QUOTA_WAIT and fake.pages == []
    assert "Counting is unfinished" in status.message
    assert "pages already fetched" not in shown
    assert "Counting is unfinished" in shown


def test_cancel__leaves_a_resumable_run_and_the_next_start_repeats_no_read(tmp_path: Path) -> None:
    project, fake = _project(tmp_path), FakeScopus(dict(_ONE_PART))
    arrived, release = _hold_at_page(fake, 2)
    with respx.mock:
        fake.install(_URL)
        _start(project)
        assert arrived.wait(10)
        cl.cancel_capture(project)
        release.set()
        stopped = _finish(project)
        read = [(r.query, r.start, r.sort) for r in fake.pages]
        _start(project)
        done = _finish(project)

    assert stopped.state is S.UNSEALED and stopped.pages_done >= 1
    assert done.state is S.SEALED
    again = [(r.query, r.start, r.sort) for r in fake.pages]
    assert len(set(again)) == len(again) and again[: len(read)] == read


def test_beyond_the_measured_size__is_marked_on_the_search_screen_while_running_and_after(
    tmp_path: Path,
) -> None:
    project, fake = _project(tmp_path), FakeScopus(dict(_BIG))
    arrived, release = _hold_at_page(fake, 2)
    with respx.mock:
        fake.install(_URL)
        _start(project)
        assert arrived.wait(10)
        wait_for(lambda: cl.capture_status(project), lambda s: s.records_seen > 0)
        running = returns_while_held(lambda: _screen(project), release)
        cl.cancel_capture(project)
        _finish(project)
    unsealed = _screen(project)

    assert "beyond the measured size of 6,602" in running
    assert "beyond the measured size of 6,602" in unsealed  # from the stored plan


def test_beyond_the_measured_size__a_complete_screen_does_not_show_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, standard=False)
    monkeypatch.setattr(
        cl, "capture_status", lambda p: cl.CaptureStatus(S.UNSEALED, "r", 3, 300, 7_000)
    )

    assert "beyond the measured size" not in _screen(project)


def test_screen__a_standard_project__offers_no_cap_and_no_dry_run(tmp_path: Path) -> None:
    view = build_capture(_project(tmp_path))
    visible = [
        str(w.name).lower()
        for w in view.select(pn.widgets.Widget)
        if getattr(w, "visible", True) and not w.disabled
    ]

    assert not any(re.search(r"budget|\bcap\b|dry", name) for name in visible)


def _scopus(total: int) -> httpx.MockTransport:
    body = {"search-results": {"opensearch:totalResults": str(total), "entry": []}}
    return httpx.MockTransport(lambda r: httpx.Response(200, json=body))


@pytest.mark.parametrize(("standard", "says"), [(True, True), (False, False)])
def test_size_check__says_the_figure_leaves_out_counting_only_for_standard(
    tmp_path: Path, standard: bool, says: bool
) -> None:
    project = _project(tmp_path, standard=standard)
    view = build_size_check(project, transport=_scopus(7_000))
    next(b for b in view.select(pn.widgets.Button) if b.name.startswith("Check")).clicks += 1
    shown = _text(view)

    assert ("leaves out the counting requests and the repeat passes" in shown) is says
    assert ("beyond the measured size" in shown) is says


def test_the_keys_are_in_no_stored_file(tmp_path: Path) -> None:
    project, fake = _project(tmp_path), FakeScopus(dict(_ONE_PART))
    with respx.mock:
        fake.install(_URL)
        _start(project)
        _finish(project)
    stored: Callable[[Path], bytes] = lambda p: p.read_bytes()  # noqa: E731
    leaks = [
        p
        for p in project.root.rglob("*")
        if p.is_file() and any(k.encode() in stored(p) for k in (_SCOPUS, _OPENALEX))
    ]

    assert leaks == []


def test_beyond_the_measured_size__a_sealed_run_still_shows_the_mark(tmp_path: Path) -> None:
    project, fake = _project(tmp_path), FakeScopus(dict(_BIG))
    with respx.mock:
        fake.install(_URL)
        _start(project)
        sealed = _finish(project)

    assert sealed.state is S.SEALED and sealed.standard_total == 7_000
    assert "beyond the measured size of 6,602" in _screen(project)


def test_beyond_the_measured_size__a_sealed_run_within_it_shows_no_mark(tmp_path: Path) -> None:
    project, fake = _project(tmp_path), FakeScopus(dict(_ONE_PART))
    with respx.mock:
        fake.install(_URL)
        _start(project)
        _finish(project)

    assert "beyond the measured size" not in _screen(project)
