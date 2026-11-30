"""#503: which ``cascade`` flag combinations are refused, in a COMPLETE and in a STANDARD project."""

from __future__ import annotations

from pathlib import Path

import pytest

from prismabib.capture.cascade_commands import _check_flags
from prismabib.errors import ValidationError
from prismabib.project import Project

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)


@pytest.mark.parametrize(
    ("opt_in", "budget", "message"),
    [
        (True, None, "--opt-in needs an explicit --scopus-budget"),
        (False, 5, "--scopus-budget only applies with --opt-in"),
        (True, 0, "--scopus-budget must be at least 1"),
    ],
)
def test_check_flags__complete_project__keeps_its_rules(
    tmp_path: Path, opt_in: bool, budget: int | None, message: str
) -> None:
    project = Project.init("c", title="C", root=tmp_path)

    with pytest.raises(ValidationError, match=message):
        _check_flags(project, opt_in, budget)


def test_check_flags__complete_project__accepts_opt_in_with_a_budget(tmp_path: Path) -> None:
    _check_flags(Project.init("c", title="C", root=tmp_path), True, 5)
    _check_flags(Project.init("d", title="D", root=tmp_path), False, None)


def test_check_flags__standard_project__refuses_opt_in_as_not_needed(tmp_path: Path) -> None:
    project = Project.init("s", title="S", root=tmp_path, search_view="STANDARD")

    with pytest.raises(ValidationError, match="not needed"):
        _check_flags(project, True, 5)


def test_check_flags__standard_project__takes_a_budget_without_opt_in(tmp_path: Path) -> None:
    project = Project.init("s", title="S", root=tmp_path, search_view="STANDARD")

    _check_flags(project, False, 5)
    _check_flags(project, False, None)
    with pytest.raises(ValidationError, match="at least 1"):
        _check_flags(project, False, 0)
