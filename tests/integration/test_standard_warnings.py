"""#508: the screening warnings of a STANDARD project, through the real CLI and store."""

from __future__ import annotations

from pathlib import Path

import pytest

from prismabib.capture.manual import add_manual_entry
from prismabib.project import Project
from prismabib.screening.standard_warnings import ScreeningWarnings, screening_warnings
from prismabib.store.db import connect
from tests.integration.test_standard_cascade import (
    Services,
    _cascade,
    _cli,
    _isolated,  # noqa: F401  (autouse fixture of the module it comes from)
    _searched,
)
from tests.store_helpers import insert_registered_record

pytestmark = pytest.mark.integration

_NOT_PROCESSED = "5 records have not been processed by the cascade"
_NO_ABSTRACT = "5 records have no abstract"


def _built(tmp_path: Path, *, cascade: bool) -> Project:
    project = _searched(tmp_path)
    if cascade:
        code, out = _cascade(tmp_path, Services())
        assert code == 0, out
    return project


def test_build__standard_before_the_cascade__warns_of_both_counts(tmp_path: Path) -> None:
    _built(tmp_path, cascade=False)

    code, out = _cli(tmp_path, "build")

    assert code == 0, out
    assert _NOT_PROCESSED in out
    assert _NO_ABSTRACT in out


def test_build__standard_after_the_cascade__warns_only_of_the_missing_abstracts(
    tmp_path: Path,
) -> None:
    _built(tmp_path, cascade=True)

    code, out = _cli(tmp_path, "build", "--rebuild")

    assert code == 0, out
    assert "not been processed" not in out
    assert _NO_ABSTRACT in out


def test_flow__standard__prints_both_warnings(tmp_path: Path) -> None:
    _built(tmp_path, cascade=False)
    _cli(tmp_path, "build")

    code, out = _cli(tmp_path, "flow")

    assert code == 0, out
    assert _NOT_PROCESSED in out
    assert _NO_ABSTRACT in out


def test_screening_warnings__a_manual_abstract__lowers_the_count_after_a_rebuild(
    tmp_path: Path,
) -> None:
    project = _built(tmp_path, cascade=True)
    _cli(tmp_path, "build")
    connection = connect(project, read_only=True)
    record_id = connection.execute("SELECT min(record_id) FROM records").fetchone()[0]
    connection.close()
    add_manual_entry(
        project,
        record_id=record_id,
        field="abstract",
        value="An abstract typed by the reviewer.",
        reviewer="tester",
    )

    _cli(tmp_path, "build", "--rebuild")

    assert screening_warnings(project) == ScreeningWarnings(not_processed=0, no_abstract=4)


def test_screening_warnings__a_registered_record__is_never_not_processed(tmp_path: Path) -> None:
    project = _built(tmp_path, cascade=True)
    _cli(tmp_path, "build")
    connection = connect(project, read_only=False)
    insert_registered_record(connection, "registered:ev-1", abstract=None)
    connection.close()

    assert screening_warnings(project) == ScreeningWarnings(not_processed=0, no_abstract=6)
