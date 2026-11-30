"""What New Project and the stepper decide, without widgets (ticket #324)."""

from __future__ import annotations

from pathlib import Path

import pytest

from prismabib.errors import ValidationError
from prismabib.gui import service
from prismabib.gui.new_project_model import (
    derive_slug,
    folder_refusal,
    mode_for_choice,
    stepper_rows,
    view_for_choice,
    view_offered,
)
from prismabib.project import Project
from prismabib.user_settings import USER_FILE_OVERRIDE_VAR


@pytest.fixture(autouse=True)
def _user_file(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(USER_FILE_OVERRIDE_VAR, str(tmp_path_factory.mktemp("u") / "settings.env"))


@pytest.mark.parametrize(
    ("name", "slug"),
    [
        ("Baseball CV 2026", "baseball-cv-2026"),
        ("  Café -- Étude!  ", "cafe-etude"),
        ("../../evil", "evil"),
        ("a/b\\c", "a-b-c"),
    ],
)
def test_derive_slug__name__is_a_safe_folder_name(name: str, slug: str) -> None:
    assert derive_slug(name) == slug


@pytest.mark.parametrize("name", ["", "   ", "!!!"])
def test_derive_slug__nothing_usable__refused(name: str) -> None:
    with pytest.raises(ValidationError):
        derive_slug(name)


def test_folder_refusal__existing_folder__asks_for_another_name(tmp_path: Path) -> None:
    (tmp_path / "demo").mkdir()
    refusal = folder_refusal("Demo", tmp_path)
    assert refusal is not None and "demo" in refusal and "another name" in refusal
    assert folder_refusal("Other", tmp_path) is None


@pytest.mark.parametrize(
    ("choice", "fill", "mode"),
    [
        ("Yes", True, "scopus+openalex"),
        ("Yes", False, "scopus"),
        ("No", True, "openalex"),
        ("Not sure", False, "openalex"),
    ],
)
def test_mode_for_choice__answer__matches_the_cli_rule(choice: str, fill: bool, mode: str) -> None:
    assert mode_for_choice(choice, fill_gaps=fill) == mode


def test_mode_for_choice__no_answer__refused() -> None:
    with pytest.raises(ValidationError):
        mode_for_choice(None, fill_gaps=True)


def test_stepper_rows__new_project__resumes_at_the_query(tmp_path: Path) -> None:
    project = service.create_project(
        "demo", title="Demo", root=tmp_path, source_mode="openalex", reviewer="Ada"
    )
    rows = stepper_rows(project)
    assert [r.key for r in rows] == list(service.STEPS)
    assert [r.key for r in rows if r.current] == ["query"]
    assert [r.key for r in rows if r.done] == ["source_mode"]


@pytest.mark.parametrize(
    ("mode", "choice", "expected"),
    [
        ("scopus+openalex", "STANDARD", "STANDARD"),
        ("scopus+openalex", "COMPLETE", None),
        ("scopus+openalex", None, None),
        ("scopus", "STANDARD", None),
        ("openalex", "STANDARD", None),
    ],
)
def test_view_for_choice__only_standard_with_both_sources_is_written(
    mode: str, choice: str | None, expected: str | None
) -> None:
    assert view_for_choice(mode, choice) == expected  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("answer", "fill", "offered"),
    [("Yes", True, True), ("Yes", False, False), ("No", True, False), (None, True, False)],
)
def test_view_offered__only_when_the_answer_gives_scopus_plus_openalex(
    answer: str | None, fill: bool, offered: bool
) -> None:
    assert view_offered(answer, fill_gaps=fill) is offered


def _both_sources(tmp_path: Path, view: str | None = None) -> Project:
    return service.create_project(
        "demo",
        title="Demo",
        root=tmp_path,
        source_mode="scopus+openalex",
        reviewer="Ada",
        search_view=view,  # type: ignore[arg-type]
    )


@pytest.mark.parametrize("view", [None, "STANDARD"])
def test_stepper_rows__source_step__names_the_search_view(tmp_path: Path, view: str | None) -> None:
    project = _both_sources(tmp_path, view)
    detail = stepper_rows(project)[0].detail
    assert f"Search view: {view or 'COMPLETE'}." in detail
    assert "fixed" not in detail
    assert service.locks(project)["search_view"] is None


def test_stepper_rows__a_sealed_search__fixes_the_search_view_with_a_reason(
    tmp_path: Path,
) -> None:
    project = _both_sources(tmp_path)
    run = project.raw_dir / "20260101T000000Z-aaaaaaaa"
    run.mkdir(parents=True)
    (run / "manifest.json").write_text('{"view": "COMPLETE"}', encoding="utf-8")
    reason = service.locks(project)["search_view"]
    assert reason is not None and "sealed" in reason
    assert reason in stepper_rows(project)[0].detail


def test_stepper_rows__invalid_search_view__shows_the_refusal_instead_of_failing(
    tmp_path: Path,
) -> None:
    project = _both_sources(tmp_path)
    toml = project.root / "project.toml"
    toml.write_text(toml.read_text(encoding="utf-8") + '\n[search]\nview = "FULL"\n', "utf-8")
    assert "FULL" in stepper_rows(project)[0].detail
