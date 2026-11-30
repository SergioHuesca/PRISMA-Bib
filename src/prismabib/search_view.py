"""A project's Search view: COMPLETE (the default) or STANDARD (#490 Decisions 2 and 3).

The choice is the ``view`` key of an own ``[search]`` table in ``project.toml``, written only for
STANDARD, so a project with no table is COMPLETE and keeps its bytes. It is not kept in
``[sources]``: a source-mode change rewrites that table and would erase it. It can be edited until
the first search run is sealed; after that every reader refuses a value that differs from the view
of a sealed run, because one project must not mix two views in its archive.

It never imports :mod:`prismabib.project` at runtime (``project.py`` imports this module).
"""

from __future__ import annotations

import json
import tomllib
from typing import TYPE_CHECKING, Final, Literal, cast, get_args

from prismabib.capture.layout import NON_RUN_DIRNAMES, is_sealed
from prismabib.errors import ConfigError

if TYPE_CHECKING:
    from prismabib.project import Project

SearchView = Literal["COMPLETE", "STANDARD"]
SEARCH_VIEWS: Final[tuple[str, ...]] = get_args(SearchView)
DEFAULT_VIEW: Final[SearchView] = "COMPLETE"
#: The only source mode in which a STANDARD search can run (it reads Scopus and OpenAlex).
STANDARD_MODE: Final = "scopus+openalex"


def search_table_text(view: str | None) -> str:
    """The ``[search]`` table to append to a new ``project.toml``; empty unless STANDARD."""
    return f'\n[search]\nview = "{view}"\n' if view == "STANDARD" else ""


def table_view(project: Project) -> SearchView | None:
    """The ``[search] view`` in ``project.toml``, or ``None`` when there is no table.

    Raises:
        ConfigError: If the file is not TOML, or the table has no valid ``view``.
    """
    path = project.root / "project.toml"
    try:
        parsed = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, OSError) as exc:
        raise ConfigError(f"{path} could not be read: {exc}") from exc
    if "search" not in parsed:
        return None
    section = parsed["search"]
    value = section.get("view") if isinstance(section, dict) else None
    if value not in SEARCH_VIEWS:
        raise ConfigError(
            f"{path} has [search] view = {value!r}, which is not one of "
            f"{', '.join(repr(v) for v in SEARCH_VIEWS)}."
        )
    return cast("SearchView", value)


def sealed_views(project: Project) -> set[str]:
    """The ``view`` of every sealed search run under ``raw/`` (none when there is no run)."""
    raw = project.raw_dir
    runs = [p for p in raw.iterdir() if p.is_dir()] if raw.is_dir() else []
    return {
        json.loads((run / "manifest.json").read_text(encoding="utf-8")).get("view")
        for run in runs
        if run.name not in NON_RUN_DIRNAMES and is_sealed(run)
    }


def search_view(project: Project) -> SearchView:
    """The project's Search view; the one function every command that reads the setting calls.

    Raises:
        ConfigError: On an invalid value, or a value that differs from the view of a sealed run.
    """
    view = table_view(project) or DEFAULT_VIEW
    other = sealed_views(project) - {view}
    if other:
        raise ConfigError(
            f"{project.root / 'project.toml'} says Search view {view}, but a sealed search "
            f"run used {', '.join(sorted(map(str, other)))}. The view is fixed once a search is "
            "sealed; restore the setting or create a new project."
        )
    return view


def require_standard_creation(source_mode: str | None, view: str | None) -> None:
    """Refuse a STANDARD project in a mode other than scopus+openalex, before anything is written.

    ``None`` is the legacy mode, which is scopus+openalex.

    Raises:
        ConfigError: If ``view`` is not a Search view, or is STANDARD with another source mode.
    """
    if view is not None and view not in SEARCH_VIEWS:
        raise ConfigError(
            f"{view!r} is not a Search view; choose one of {', '.join(SEARCH_VIEWS)}."
        )
    if view == "STANDARD" and (source_mode or STANDARD_MODE) != STANDARD_MODE:
        raise standard_mode_error(source_mode or STANDARD_MODE)


def standard_mode_error(mode: str) -> ConfigError:
    """The refusal for a STANDARD project in any source mode but scopus+openalex."""
    return ConfigError(
        f"Search view STANDARD works only in sources mode {STANDARD_MODE!r}, not {mode!r}: it "
        "reads Scopus and fills the rest from OpenAlex."
    )


def is_standard(project: Project) -> bool:
    """Whether the project's Search view is STANDARD (validated like :func:`search_view`).

    Raises:
        ConfigError: As :func:`search_view` does.
    """
    return search_view(project) == "STANDARD"
