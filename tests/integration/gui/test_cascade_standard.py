"""#509: a STANDARD project's cascade from the Flow screen: saved keys, progress, cancel, summary.

Abstract Retrieval is a respx route answering with the #502 fixtures; OpenAlex is not the subject
here, so its capture is replaced by a no-op. Keys are long and distinctive (redaction is global).
"""

from __future__ import annotations

import re
import threading
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
import respx

pytest.importorskip("panel")

import panel as pn

from prismabib.capture import cascade_commands
from prismabib.capture.layout import is_sealed
from prismabib.capture.progress import CascadeProgress
from prismabib.gui import flow_layer as fl
from prismabib.gui import service, tasks
from prismabib.gui.flow import build_flow
from prismabib.project import Project
from prismabib.user_settings import USER_FILE_OVERRIDE_VAR, write_user_settings
from tests.integration.capture.test_cascade_rdf import (
    _FIXTURES,
    _WITH_DOI,
    _as,
    _eid_of,
    _entries,
    _project,
    _search_run,
)
from tests.integration.gui.helpers import returns_while_held, wait_for

pytestmark = pytest.mark.integration

_KEY = "gui-cascade-saved-scopus-key-3e8d71c4"  # pragma: allowlist secret
_ABSTRACT = re.compile(r"https://api\.elsevier\.com/content/abstract/eid/.+")
_BROKEN = (_FIXTURES / "synthetic_malformed.rdf").read_bytes()
_IDS = [f"90000000000{n}" for n in (1, 2, 3)]


@pytest.fixture(autouse=True)
def _env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    user_file = tmp_path / "settings.env"
    monkeypatch.setenv(USER_FILE_OVERRIDE_VAR, str(user_file))
    monkeypatch.delenv("SCOPUS_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)
    write_user_settings({"SCOPUS_API_KEY": _KEY}, user_file)
    monkeypatch.setattr(cascade_commands, "capture_openalex", lambda *a, **k: None)
    tasks.reset_runners()
    yield
    tasks.reset_runners()


class Abstract:
    """Abstract Retrieval stand-in: answers by request number; can hold the second request."""

    def __init__(
        self,
        statuses: dict[int, int] | None = None,
        *,
        bodies: dict[int, bytes] | None = None,
        hold: bool = False,
    ) -> None:
        self.statuses, self.bodies, self.hold = statuses or {}, bodies or {}, hold
        self.eids: list[str] = []
        self.arrived, self.release = threading.Event(), threading.Event()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        index = len(self.eids)
        self.eids.append(_eid_of(request).removeprefix("2-s2.0-"))
        if self.hold and index == 1:
            self.arrived.set()
            assert self.release.wait(10)
        if index in self.bodies:
            return httpx.Response(200, content=self.bodies[index])
        status = self.statuses.get(index, 200)
        if status == 200:
            return httpx.Response(200, content=_as(_WITH_DOI, _eid_of(request)))
        return httpx.Response(status, json={"service-error": {"status": {"statusText": "no"}}})


def _searched(tmp_path: Path) -> Project:
    project = _project(tmp_path)
    _search_run(project, _entries(1, 2, 3))
    return project


def _button(view: pn.viewable.Viewable, name: str) -> pn.widgets.Button:
    return next(b for b in view.select(pn.widgets.Button) if b.name == name)


def _text(view: pn.viewable.Viewable) -> str:
    return "\n".join(
        str(getattr(o, "object", "") or "") for o in view.select(pn.pane.base.PaneBase)
    )


def _run(project: Project) -> None:
    _button(build_flow(project), "Run the cascade").clicks += 1
    tasks.runner_for(project).join(60)


def _raw_dirs(project: Project) -> list[Path]:
    return sorted((project.raw_dir / "scopus-cascade").iterdir())


def test_start_cascade__standard__passes_the_saved_keys_and_the_cancel_and_progress_hooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, calls = _searched(tmp_path), []
    monkeypatch.setattr(fl, "run_cascade", lambda p, **kw: calls.append(kw) or [])

    _run(project)

    (kw,) = calls
    assert kw["settings"].scopus_api_key.get_secret_value() == _KEY
    assert isinstance(kw["cancel"], threading.Event) and callable(kw["on_progress"])


def test_cascade__standard__shows_progress_per_request_and_cancel_leaves_a_resumable_run(
    tmp_path: Path,
) -> None:
    project, fake = _searched(tmp_path), Abstract(hold=True)
    with respx.mock(assert_all_called=False) as mock:
        mock.route(url__regex=_ABSTRACT).mock(side_effect=fake)
        _button(build_flow(project), "Run the cascade").clicks += 1
        wait_for(
            lambda: fl.cascade_status(project),
            lambda s: s.running and s.progress == CascadeProgress(1, 3),
        )
        shown = returns_while_held(lambda: _text(build_flow(project)), fake.release)
        assert "Request 1 of 3" in shown

        fl.cancel_cascade(project)
        fake.release.set()
        tasks.runner_for(project).join(60)

    assert fl.cascade_status(project).outcome == "cancelled"
    assert len(fake.eids) == 2  # stopped at the next request boundary, not after the report line
    (run_dir,) = _raw_dirs(project)
    assert not is_sealed(run_dir) and (run_dir / "progress.json").is_file()
    text = _text(build_flow(project))
    assert "unsealed" in text and "next run continues it" in text
    assert "the store may not have been rebuilt" not in text.lower()

    again = Abstract()
    with respx.mock(assert_all_called=False) as mock:
        mock.route(url__regex=_ABSTRACT).mock(side_effect=again)
        _run(project)

    assert again.eids == _IDS[2:]  # only the record not yet answered
    assert [is_sealed(d) for d in _raw_dirs(project)] == [True]


def test_cascade__standard__the_summary_gives_each_records_result(tmp_path: Path) -> None:
    project = _searched(tmp_path)
    fake = Abstract({1: 403}, bodies={2: _BROKEN})
    with respx.mock(assert_all_called=False) as mock:
        mock.route(url__regex=_ABSTRACT).mock(side_effect=fake)
        _run(project)
    text = _text(build_flow(project))

    assert "Scopus record 900000000001: answered" in text
    assert "Scopus record 900000000002: refused" in text
    assert "Scopus record 900000000003: malformed" in text


def test_cascade__standard__a_first_request_refusal_shows_the_librarys_message(
    tmp_path: Path,
) -> None:
    project = _searched(tmp_path)
    with respx.mock(assert_all_called=False) as mock:
        mock.route(url__regex=_ABSTRACT).mock(side_effect=Abstract({0: 401}))
        _run(project)

    error = fl.cascade_status(project).error
    assert error is not None
    text = _text(build_flow(project))
    assert str(error) in text
    assert service.translate(error).sentence in text


def test_cascade__standard__the_key_is_in_no_project_file_and_no_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    project = _searched(tmp_path)
    with respx.mock(assert_all_called=False) as mock:
        mock.route(url__regex=_ABSTRACT).mock(side_effect=Abstract())
        _run(project)

    assert fl.cascade_status(project).outcome == "done"
    assert _KEY not in caplog.text
    for path in project.root.rglob("*"):
        if path.is_file():
            assert _KEY.encode() not in path.read_bytes(), path


def test_cascade_note__standard__says_what_the_step_asks_scopus_for(tmp_path: Path) -> None:
    text = _text(build_flow(_searched(tmp_path)))

    assert "It asks Scopus for nothing" not in text
    assert "Abstract Retrieval" in text
