"""#509: cancel at a request boundary and per-request progress of the RDF cascade (capture level).

The fake service counts the requests it saw; keys come from ``test_cascade_rdf`` (long, distinctive).
"""

from __future__ import annotations

import threading
from pathlib import Path

import httpx
import pytest

from prismabib.capture.layout import is_sealed
from prismabib.capture.progress import CascadeProgress
from prismabib.errors import CaptureCancelledError, EntitlementError
from tests.integration.capture.test_cascade_rdf import Fake, _capture, _cascade_dir
from tests.integration.capture.test_cascade_rdf_cap_resume import _IDS, _eids, _searched

pytestmark = pytest.mark.integration


def test_capture_rdf_cascade__progress__is_reported_after_each_request(tmp_path: Path) -> None:
    project, seen = _searched(tmp_path), []

    _capture(project, Fake(), _IDS[:3], on_progress=seen.append)

    assert seen == [CascadeProgress(1, 3), CascadeProgress(2, 3), CascadeProgress(3, 3)]


def test_capture_rdf_cascade__cancel_set_during_a_request__stops_before_the_next_one(
    tmp_path: Path,
) -> None:
    project, cancel, fake = _searched(tmp_path), threading.Event(), Fake()

    def stop_after_two(progress: CascadeProgress) -> None:
        if progress.requests_done == 2:
            cancel.set()

    with pytest.raises(CaptureCancelledError):
        _capture(project, fake, _IDS, cancel=cancel, on_progress=stop_after_two)

    assert _eids(fake) == _IDS[:2]
    (run_dir,) = _cascade_dir(project).iterdir()
    assert not is_sealed(run_dir) and (run_dir / "progress.json").is_file()


def test_capture_rdf_cascade__after_a_cancel__the_next_call_continues_the_same_run(
    tmp_path: Path,
) -> None:
    project, cancel = _searched(tmp_path), threading.Event()
    with pytest.raises(CaptureCancelledError):
        _capture(project, Fake(), _IDS, cancel=cancel, on_progress=lambda _: cancel.set())
    again = Fake()

    manifest = _capture(project, again, _IDS[1:])

    assert manifest is not None
    assert _eids(again) == _IDS[1:]
    assert len(list(_cascade_dir(project).iterdir())) == 1
    assert [r.identifiers for r in manifest.requests] == [[i] for i in _IDS]


def test_capture_rdf_cascade__the_404_stop__carries_the_flag_that_shows_its_message(
    tmp_path: Path,
) -> None:
    project = _searched(tmp_path)
    fake = Fake(lambda r: httpx.Response(404, json={}))

    with pytest.raises(EntitlementError) as stop:
        _capture(project, fake, [f"9000000{n:05d}" for n in range(10)])

    assert stop.value.cascade_request  # type: ignore[attr-defined]
