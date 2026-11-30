"""#493: a project's Search view (COMPLETE or STANDARD), where it is kept, and what it refuses.

The setting is the ``view`` key of an own ``[search]`` table in ``project.toml``; a project with
no table is COMPLETE. It is fixed once a search run is sealed.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import respx
from typer.testing import CliRunner

from prismabib import source_mode as sm
from prismabib.capture.search_run import run_search
from prismabib.cli import app
from prismabib.config import Settings
from prismabib.errors import AuthError, ConfigError
from prismabib.project import Project
from prismabib.query import build_query_for_project
from prismabib.search_view import search_view

pytestmark = pytest.mark.integration

runner = CliRunner()
_SCOPUS = "sentinel-scopus-key"
_OPENALEX = "sentinel-openalex-key"
_QUERY = 'TITLE-ABS-KEY("carbon")'


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No real ``.env`` and no real key can reach a test."""
    monkeypatch.chdir(tmp_path)
    for name in ("SCOPUS_API_KEY", "OPENALEX_API_KEY", "SCOPUS_INSTTOKEN"):
        monkeypatch.delenv(name, raising=False)


def _project(
    tmp_path: Path, view: str | None = None, mode: str | None = "scopus+openalex"
) -> Project:
    return Project.init(
        "demo",
        title="Demo",
        root=tmp_path,
        source_mode=mode,  # type: ignore[arg-type]
        actor="tester",
        search_view=view,  # type: ignore[arg-type]
    )


def _set_view_by_hand(project: Project, text: str) -> None:
    path = project.root / "project.toml"
    path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")


def _run(project: Project, name: str, *, view: str | None, sealed: bool) -> None:
    run = project.raw_dir / name
    run.mkdir(parents=True)
    (run / ("manifest.json" if sealed else "cursor.json")).write_text(
        json.dumps({"view": view}), encoding="utf-8"
    )


def _settings(*, openalex: bool = True) -> Settings:
    return Settings(scopus_api_key=_SCOPUS, openalex_api_key=_OPENALEX if openalex else None)


# -- the view used, per setting and per sealed run ---------------------------------------------


@pytest.mark.parametrize("setting", [None, "COMPLETE", "STANDARD"])
@pytest.mark.parametrize("sealed", [None, "COMPLETE", "STANDARD"])
def test_search_view__each_setting_with_and_without_a_sealed_run(
    tmp_path: Path, setting: str | None, sealed: str | None
) -> None:
    project = _project(tmp_path, setting)
    if sealed is not None:
        _run(project, "20260101T000000Z-aaaaaaaa", view=sealed, sealed=True)
    expected = setting or "COMPLETE"
    if sealed is None or sealed == expected:
        assert search_view(project) == expected
    else:
        with pytest.raises(ConfigError, match="sealed"):
            search_view(project)


def test_search_view__no_table__is_complete_and_the_file_has_no_search_table(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    assert search_view(project) == "COMPLETE"
    assert "[search]" not in (project.root / "project.toml").read_text(encoding="utf-8")


def test_search_view__unsealed_run_of_another_view__edit_takes_effect(tmp_path: Path) -> None:
    project = _project(tmp_path, "STANDARD")
    _run(project, "20260101T000000Z-aaaaaaaa", view="COMPLETE", sealed=False)
    assert search_view(project) == "STANDARD"


@pytest.mark.parametrize("bad", ['"standard"', '"FULL"', "3", '""'])
def test_search_view__invalid_value__is_refused(tmp_path: Path, bad: str) -> None:
    project = _project(tmp_path)
    _set_view_by_hand(project, f"\n[search]\nview = {bad}\n")
    with pytest.raises(ConfigError, match="COMPLETE"):
        search_view(project)


def test_search_view__table_without_view__is_refused(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _set_view_by_hand(project, "\n[search]\n")
    with pytest.raises(ConfigError, match="view"):
        search_view(project)


# -- the setting survives a source-mode change ---------------------------------------------------


def test_sources_set__source_mode_change__keeps_the_search_view_table(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _set_view_by_hand(project, '\n[search]\nview = "COMPLETE"\n')
    sm.set_mode(project, "scopus", actor="tester")
    assert sm.table_mode(project) == "scopus"
    assert search_view(project) == "COMPLETE"
    assert '[search]\nview = "COMPLETE"' in (project.root / "project.toml").read_text("utf-8")


# -- a STANDARD project keeps the one source mode it can use -------------------------------------


@pytest.mark.parametrize("target", ["scopus", "openalex"])
def test_sources_set__standard_project__refuses_any_other_mode(tmp_path: Path, target: str) -> None:
    project = _project(tmp_path, "STANDARD")
    before = (project.root / "project.toml").read_bytes()
    with pytest.raises(ConfigError, match="STANDARD"):
        sm.set_mode(project, target, actor="tester")
    assert (project.root / "project.toml").read_bytes() == before
    assert sm.checked_mode(project) == "scopus+openalex"


def test_sources_set__standard_project__same_mode_is_a_no_op(tmp_path: Path) -> None:
    project = _project(tmp_path, "STANDARD")
    assert sm.set_mode(project, "scopus+openalex", actor="tester") is None


def test_sources_set__complete_project__still_changes_mode(tmp_path: Path) -> None:
    project = _project(tmp_path, "COMPLETE")
    assert sm.set_mode(project, "scopus", actor="tester") is not None


@pytest.mark.parametrize("mode", ["scopus", "openalex"])
def test_init__standard_with_another_mode__refuses_and_writes_nothing(
    tmp_path: Path, mode: str
) -> None:
    with pytest.raises(ConfigError, match="scopus\\+openalex"):
        _project(tmp_path, "STANDARD", mode)
    assert not (tmp_path / "demo").exists()


def test_init__complete_or_absent__writes_identical_project_toml(tmp_path: Path) -> None:
    plain = _project(tmp_path / "a")
    complete = _project(tmp_path / "b", "COMPLETE")
    standard = _project(tmp_path / "c", "STANDARD")
    text = (plain.root / "project.toml").read_text(encoding="utf-8")
    assert (complete.root / "project.toml").read_text(encoding="utf-8") == text
    assert (standard.root / "project.toml").read_text(encoding="utf-8") == (
        text + '\n[search]\nview = "STANDARD"\n'
    )


# -- the search: refused before any request ------------------------------------------------------


def _assert_nothing_sent(project: Project, route: respx.Route) -> None:
    assert route.call_count == 0
    assert not project.raw_dir.exists() or not any(project.raw_dir.iterdir())


@respx.mock
def test_run_search__standard_without_openalex_key__refused_before_any_request(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path, "STANDARD")
    route = respx.route().respond(500)
    try:
        with pytest.raises(ConfigError, match="OPENALEX_API_KEY"):
            run_search(project, query=_QUERY, settings=_settings(openalex=False))
    finally:  # also when the refusal is gone and the request raised something else
        assert route.call_count == 0, "a request was sent"
    _assert_nothing_sent(project, route)


@respx.mock
def test_run_search__standard_in_mode_scopus__refused_before_any_request(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path, None, "scopus")
    _set_view_by_hand(project, '\n[search]\nview = "STANDARD"\n')
    route = respx.route().respond(500)
    try:
        with pytest.raises(ConfigError, match=r"scopus\+openalex"):
            run_search(project, query=_QUERY, settings=_settings())
    finally:  # also when the refusal is gone and the request raised something else
        assert route.call_count == 0, "a request was sent"
    _assert_nothing_sent(project, route)


@respx.mock
@pytest.mark.parametrize("mode", [None, "scopus+openalex"])
def test_run_search__standard_passes_setup__goes_on_to_count_in_the_standard_view(
    tmp_path: Path, mode: str | None
) -> None:
    """No source setting counts as scopus+openalex; the first request is a STANDARD count (#496)."""
    project = _project(tmp_path, "STANDARD", mode)
    route = respx.route().respond(401, json={"service-error": {"status": {"statusText": "no"}}})
    with pytest.raises(AuthError, match="Search view setting"):
        run_search(project, query=_QUERY, settings=_settings())
    assert [c.request.url.params["view"] for c in route.calls] == ["STANDARD"]
    assert not project.raw_dir.exists() or not any(project.raw_dir.iterdir())


@respx.mock
def test_run_search__sealed_run_of_the_other_view__is_refused(tmp_path: Path) -> None:
    project = _project(tmp_path, "STANDARD")
    _run(project, "20260101T000000Z-aaaaaaaa", view="COMPLETE", sealed=True)
    route = respx.route().respond(500)
    with pytest.raises(ConfigError, match="sealed"):
        run_search(project, query=_QUERY, settings=_settings())
    assert route.call_count == 0


# -- the CLI ---------------------------------------------------------------------------------------


def _init(tmp_path: Path, *extra: str) -> object:
    return runner.invoke(
        app,
        [
            *[
                "init",
                "demo",
                "--root",
                str(
                    tmp_path,
                ),
                "--sources",
                "scopus+openalex",
            ],
            *["--actor", "t", *extra],
        ],
    )


def test_cli_init__search_view_standard__is_written_and_printed(tmp_path: Path) -> None:
    result = _init(tmp_path, "--search-view", "STANDARD")
    assert result.exit_code == 0, result.output  # type: ignore[attr-defined]
    assert "Search view: STANDARD" in result.output  # type: ignore[attr-defined]
    assert search_view(Project(slug="demo", root=tmp_path / "demo")) == "STANDARD"


def test_cli_init__search_view_omitted__prints_no_search_view_line(tmp_path: Path) -> None:
    result = _init(tmp_path)
    assert result.exit_code == 0, result.output  # type: ignore[attr-defined]
    assert "Search view" not in result.output  # type: ignore[attr-defined]


def test_cli_init__standard_with_mode_scopus__exit_1_and_nothing_written(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            *["init", "demo", "--root", str(tmp_path), "--sources", "scopus", "--actor", "t"],
            *["--search-view", "STANDARD"],
        ],
    )
    assert result.exit_code == 1
    assert not (tmp_path / "demo").exists()


def test_cli_init__existing_project_with_another_view__is_refused(tmp_path: Path) -> None:
    _init(tmp_path)
    result = _init(tmp_path, "--search-view", "STANDARD")
    assert result.exit_code == 1  # type: ignore[attr-defined]
    assert "STANDARD" in result.output  # type: ignore[attr-defined]


@pytest.mark.parametrize("view", [None, "STANDARD"])
def test_cli_sources_and_doctor__show_the_search_view(tmp_path: Path, view: str | None) -> None:
    _project(tmp_path, view)
    shown = view or "COMPLETE"
    for command in (["sources", "demo"], ["doctor", "demo"]):
        result = runner.invoke(app, [*command, "--root", str(tmp_path)])
        assert result.exit_code == 0, result.output
        assert f"Search view: {shown}" in result.output


@pytest.mark.parametrize("command", ["sources", "doctor", "search"])
def test_cli__invalid_search_view__every_command_that_reads_it_refuses(
    tmp_path: Path, command: str
) -> None:
    project = _project(tmp_path)
    _set_view_by_hand(project, '\n[search]\nview = "FULL"\n')
    result = runner.invoke(app, [command, "demo", "--root", str(tmp_path)])
    assert result.exit_code == 1
    assert "FULL" in result.output


@pytest.mark.parametrize("command", ["sources", "doctor", "search"])
def test_cli__view_differs_from_a_sealed_run__every_command_that_reads_it_refuses(
    tmp_path: Path, command: str
) -> None:
    project = _project(tmp_path, "STANDARD")
    _run(project, "20260101T000000Z-aaaaaaaa", view="COMPLETE", sealed=True)
    result = runner.invoke(app, [command, "demo", "--root", str(tmp_path)])
    assert result.exit_code == 1
    assert "sealed" in result.output


@pytest.mark.parametrize("unfinished_view", ["COMPLETE"])
def test_cli_search__refused_standard_search__prints_no_capturing_banner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unfinished_view: str | None
) -> None:
    """The refusal of an other-view unfinished run comes before the banner."""
    monkeypatch.setenv("SCOPUS_API_KEY", _SCOPUS)
    monkeypatch.setenv("OPENALEX_API_KEY", _OPENALEX)
    project = _project(tmp_path, "STANDARD")
    toml = project.root / "project.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8").replace("terms = []", 'terms = ["carbon"]', 1),
        encoding="utf-8",
    )
    if unfinished_view:
        run = project.raw_dir / "20260101T000000Z-aaaaaaaa"
        run.mkdir(parents=True)
        (run / "page-0000.jsonl").write_text("{}\n", encoding="utf-8")
        (run / "cursor.json").write_text(
            json.dumps(
                {
                    "query": build_query_for_project(project),
                    "view": unfinished_view,
                    "endpoint": "https://api.elsevier.com/content/search/scopus",
                    "started_at": "2026-11-01T00:00:00Z",
                    "payload_files": ["page-0000.jsonl"],
                }
            ),
            encoding="utf-8",
        )
    with respx.mock:  # the route must live inside the mock, or it leaks into later tests
        route = respx.route().respond(500)
        result = runner.invoke(app, ["search", "demo", "--root", str(tmp_path)])
    assert result.exit_code == 1
    assert "Capturing Scopus" not in result.output
    assert route.call_count == 0
