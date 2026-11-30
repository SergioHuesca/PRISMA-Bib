"""Scopus capture as the screen sees it: start, cancel, discard, state.

Starting needs an explicit confirmation that follows a size check of the query as it is now.
The capture runs on the Project's task runner (:mod:`prismabib.gui.tasks`). Nothing here deletes
or overwrites a Sealed run: the only writes are ``run_search`` (which seals a new run or
resumes an unsealed one) and the library's ``discard_run`` (which marks an unsealed run).
"""

from __future__ import annotations

import threading
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import Any, Final

from prismabib.capture.discard import discard_run
from prismabib.capture.layout import CACHE_DIRNAME, NON_RUN_DIRNAMES, is_sealed
from prismabib.capture.progress import CaptureProgress
from prismabib.capture.search_run import run_search
from prismabib.capture.search_standard import read_paging_record
from prismabib.capture.writer import (  # pyright: ignore[reportPrivateUsage]
    _CURSOR_FILENAME,
    _load_cursor_state,
)
from prismabib.errors import StoreError, ValidationError
from prismabib.gui import keys_model as km
from prismabib.gui import tasks
from prismabib.gui.service import ErrorClass, Session, translate, write_operation
from prismabib.project import Project
from prismabib.query import build_query_for_project
from prismabib.search_view import is_standard
from prismabib.user_settings import load_settings

TASK_NAME: Final = "The Scopus capture"
OPENALEX_TASK_NAME: Final = "The OpenAlex capture"
#: The tasks the capture screen's Cancel may stop.
CAPTURE_TASK_NAMES: Final = frozenset({TASK_NAME, OPENALEX_TASK_NAME})


class CaptureState(StrEnum):
    NOT_STARTED = "not started"
    RUNNING = "running"
    CANCELLING = "cancelling"
    UNSEALED = "unsealed"
    DISCARDED = "discarded"
    SEALED = "sealed"
    NETWORK_STOPPED = "network stopped"
    QUOTA_WAIT = "quota wait"


#: The text each state is shown with.
STATE_TEXT: Final[dict[CaptureState, str]] = {
    CaptureState.NOT_STARTED: "Not started. Check the size of the search, then confirm to capture.",
    CaptureState.RUNNING: "Running. You can close the browser; the capture keeps going.",
    CaptureState.CANCELLING: "Cancelling. It stops after the page being fetched is saved.",
    CaptureState.UNSEALED: (
        "Unsealed and resumable. The pages already fetched are kept; capture again to continue."
    ),
    CaptureState.DISCARDED: "Discarded. Its pages stay on disk as an audit trail.",
    CaptureState.SEALED: "Sealed. The capture is finished and can no longer be changed.",
    CaptureState.NETWORK_STOPPED: (
        "Stopped by a network failure. The pages already fetched are kept."
    ),
    CaptureState.QUOTA_WAIT: "Waiting for the Scopus quota to reset. The pages already fetched are kept.",
}


#: A STANDARD search can stop while counting, before any page: these two say nothing about pages.
_STANDARD_TEXT: Final[dict[CaptureState, str]] = {
    CaptureState.NETWORK_STOPPED: (
        "Stopped by a network failure. What was fetched is kept; capture again to continue."
    ),
    CaptureState.QUOTA_WAIT: (
        "Waiting for the Scopus quota to reset. What was kept, and whether counting is "
        "unfinished, is stated below."
    ),
}


def standard_state_text() -> dict[CaptureState, str]:
    """:data:`STATE_TEXT` with the states a stop while counting makes untrue reworded."""
    return STATE_TEXT | _STANDARD_TEXT


def state_texts(project: Project) -> dict[CaptureState, str]:
    """The state texts of a Scopus project's capture screen, by its Search view."""
    return standard_state_text() if is_standard(project) else STATE_TEXT


@dataclass(frozen=True)
class CaptureStatus:
    """What the capture screen shows. ``message`` is a sentence and next step after a failure.

    ``standard_total`` is a STANDARD search's whole-query total (running or stored with the run);
    ``None`` for a COMPLETE search, which has no mark for the measured size.
    """

    state: CaptureState
    run_id: str | None = None
    pages_done: int = 0
    records_seen: int = 0
    total_results: int | None = None
    message: str = ""
    standard_total: int | None = None


_checked: dict[Path, str] = {}


def note_size_check(project: Project, query: str | None) -> None:
    """Record that ``query`` was size-checked and may be captured (``None`` withdraws it)."""
    key = project.root.resolve()
    if query is None:
        _checked.pop(key, None)
    else:
        _checked[key] = query


def disk_status(runs: Iterable[tuple[bool, CaptureStatus | None]]) -> CaptureStatus:
    """The state of a Project's runs on disk, one ``(is sealed, unsealed run's status)`` each.

    Precedence: an unsealed run (resumable) over a Sealed one over a discarded one over none.
    Both captures (Scopus and OpenAlex) classify their runs through this.
    """
    unsealed: CaptureStatus | None = None
    discarded: CaptureStatus | None = None
    sealed = False
    for is_sealed_run, found in runs:
        if is_sealed_run:
            sealed = True
        elif found is not None:
            if found.state is CaptureState.DISCARDED:
                discarded = found
            else:
                unsealed = found
    if unsealed:
        return unsealed
    if sealed:
        return CaptureStatus(CaptureState.SEALED)
    return discarded or CaptureStatus(CaptureState.NOT_STARTED)


def _unsealed_status(run: Path) -> CaptureStatus | None:
    """The status of an unsealed run, or ``None`` when it has no readable sidecar or no page."""
    try:
        cursor = _load_cursor_state(run / _CURSOR_FILENAME)
    except (OSError, ValueError):
        return None
    if not cursor.payload_files:  # a run with no page is not shown (#494)
        return None
    if cursor.discarded:  # a STANDARD run keeps why (#498); a COMPLETE one has no reason
        return CaptureStatus(
            CaptureState.DISCARDED,
            run.name,
            len(cursor.payload_files),
            message=cursor.discard_reason or "",
            standard_total=cursor.total_results,
        )
    return CaptureStatus(
        CaptureState.UNSEALED,
        run.name,
        len(cursor.payload_files),
        standard_total=cursor.total_results,
    )


def _scopus_runs(project: Project) -> Iterator[tuple[bool, CaptureStatus | None]]:
    raw = project.raw_dir
    for run in sorted(raw.iterdir()) if raw.is_dir() else []:
        if not run.is_dir() or run.name in NON_RUN_DIRNAMES or run.name == CACHE_DIRNAME:
            continue
        if is_sealed(run):
            yield True, None
        elif (status := _unsealed_status(run)) is not None:
            yield False, status


def _sealed_standard_total(project: Project) -> int | None:
    """The total of a sealed STANDARD run, from its verified paging record; else ``None``."""
    raw = project.raw_dir
    for run in sorted(raw.iterdir()) if raw.is_dir() else []:
        if run.is_dir() and run.name not in NON_RUN_DIRNAMES and is_sealed(run):
            try:
                return int(read_paging_record(run)["total"])
            except StoreError:  # a COMPLETE run has no paging record
                continue
    return None


def _disk(project: Project) -> CaptureStatus:
    status = disk_status(_scopus_runs(project))
    if status.state is CaptureState.SEALED:
        return replace(status, standard_total=_sealed_standard_total(project))
    return status


def _progress_fields(seen: CaptureProgress | None) -> dict[str, Any]:
    """The status fields a progress report fills; a STANDARD one counts distinct records."""
    if seen is None:
        return {}
    return {
        "run_id": seen.run_id,
        "pages_done": seen.pages_done,
        "records_seen": seen.distinct if seen.standard else seen.records_seen,
        "total_results": seen.total_results,
        "standard_total": seen.total_results if seen.standard else None,
    }


def capture_status(project: Project) -> CaptureStatus:
    """The capture's state. While it runs this reads memory only, so it returns at once."""
    task = tasks.status_of(project, TASK_NAME)  # another task (a build) is not this screen's
    if task.name is None:
        return _disk(project)
    shown = _progress_fields(task.progress)
    if task.running:
        state = CaptureState.CANCELLING if task.cancelling else CaptureState.RUNNING
        return CaptureStatus(state, **shown)
    if task.outcome == "failed" and task.error is not None:
        message = translate(task.error)
        text = f"{message.sentence} {message.next_step}".strip()
        by_class = {
            ErrorClass.NETWORK: CaptureState.NETWORK_STOPPED,
            ErrorClass.QUOTA: CaptureState.QUOTA_WAIT,
        }
        if message.error_class in by_class:
            return CaptureStatus(by_class[message.error_class], message=text, **shown)
        return replace(_disk(project), message=text)
    return _disk(project)


@write_operation
def start_capture(session: Session, *, confirmed: bool, user_file: Path | None = None) -> None:
    """Start (or resume) the Scopus capture in the background.

    Raises:
        ProjectLockedError: If the session is read-only.
        ValidationError: Without the confirmation, without a size check of the current query,
            when the capture is Sealed already, or while a task is running.
    """
    project = session.require_writable()
    if not confirmed:
        raise ValidationError("Confirm that you want to capture before it starts.")
    if _checked.get(project.root.resolve()) != build_query_for_project(project):
        raise ValidationError("Check the size of the saved query first; it has changed or not run.")
    if _disk(project).state is CaptureState.SEALED:
        raise ValidationError("This capture is already Sealed; it cannot be run again.")
    settings = load_settings(km.project_env_file(project), user_file)

    def work(cancel: threading.Event, report: Any) -> object:
        return run_search(project, cancel=cancel, on_progress=report, settings=settings)

    tasks.runner_for(project).start(TASK_NAME, work)


def cancel_capture(project: Project) -> None:
    """Stop the running capture at its next page; the run stays unsealed and resumable.

    Only a capture is stopped: another task of the Project (a build, an export) is left running.
    """
    tasks.cancel_named(project, *CAPTURE_TASK_NAMES)


@write_operation
def discard_capture(session: Session, run_id: str, *, confirmed: bool) -> None:
    """Mark an unsealed run discarded after a confirmation; never touches a Sealed run."""
    project = session.require_writable()
    if not confirmed:
        raise ValidationError("Confirm that you want to discard this unsealed capture.")
    if tasks.runner_for(project).status().running:
        raise ValidationError("The capture is running. Cancel it before discarding.")
    discard_run(project, run_id)
