"""#503: the COMPLETE dry run prints its plan per level and writes nothing (unchanged wording)."""

from __future__ import annotations

from pathlib import Path

import pytest

from prismabib.capture.cascade_commands import run_cascade
from prismabib.project import Project

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)


def test_dry_run__without_opt_in__skips_the_scopus_levels(tmp_path: Path) -> None:
    project = Project.init("c", title="C", root=tmp_path)
    lines: list[str] = []

    result = run_cascade(project, dry_run=True, emit=lines.append)

    assert result == lines
    assert lines[:3] == [
        "level 2: skipped (no --opt-in)",
        "level 3: skipped",
        "openalex: 0 DOIs, 0 titles planned",
    ]
    assert not (project.raw_dir / "scopus-cascade").exists()


def test_dry_run__with_opt_in__plans_the_scopus_levels(tmp_path: Path) -> None:
    project = Project.init("c", title="C", root=tmp_path)
    lines: list[str] = []

    run_cascade(project, opt_in=True, scopus_budget=5, dry_run=True, emit=lines.append)

    assert lines[:2] == ["level 2: 0 DOIs planned", "level 3: up to 0 Scopus ids planned"]
