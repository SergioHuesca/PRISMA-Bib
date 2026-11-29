"""#508: the Screening step of a STANDARD project shows what the cascade left undone, never blocks."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("panel")

import panel as pn

from prismabib.gui import screening_layer as sl
from prismabib.gui.screening import build_screening
from prismabib.project import Project
from prismabib.stage import PrismaStage
from prismabib.user_settings import USER_FILE_OVERRIDE_VAR
from tests.integration.gui.test_screening import make_project
from tests.integration.test_standard_cascade import (
    Services,
    _cascade,
    _cli,
    _isolated,  # noqa: F401  (autouse fixture of the module it comes from)
    _searched,
)
from tests.prisma_helpers import CriteriaSpec, write_criteria

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_isolated")]


def _standard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, cascade: bool) -> Project:
    monkeypatch.setenv(USER_FILE_OVERRIDE_VAR, str(tmp_path / "settings.env"))
    project = _searched(tmp_path)
    if cascade:
        code, out = _cascade(tmp_path, Services())
        assert code == 0, out
    write_criteria(project, CriteriaSpec())
    code, out = _cli(tmp_path, "build")
    assert code == 0, out
    return project


def _texts(step: pn.viewable.Viewable) -> str:
    return "\n".join(str(p.object) for p in step.select(pn.pane.Markdown))


def test_notice__standard_before_the_cascade__gives_both_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _standard(tmp_path, monkeypatch, cascade=False)

    text = sl.warnings_markdown(project)

    assert "Not processed by the cascade:** 5" in text
    assert "No abstract:** 5" in text


def test_notice__standard_after_the_cascade__still_gives_both_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _standard(tmp_path, monkeypatch, cascade=True)

    text = sl.warnings_markdown(project)

    assert "Not processed by the cascade:** 0" in text
    assert "No abstract:** 5" in text


def test_screening_step__standard__shows_the_notice_and_still_opens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _standard(tmp_path, monkeypatch, cascade=False)

    step = build_screening(project)

    assert "Not processed by the cascade:** 5" in _texts(step)
    assert sl.missing(project) == []
    assert sl.open_screening(project, PrismaStage.TITLE_ABSTRACT, "Ada") is not None


def test_notice__complete_project__is_empty_and_the_step_says_nothing_of_the_cascade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(USER_FILE_OVERRIDE_VAR, str(tmp_path / "settings.env"))
    project = make_project(tmp_path)

    assert sl.warnings_markdown(project) == ""
    assert "cascade" not in _texts(build_screening(project))
