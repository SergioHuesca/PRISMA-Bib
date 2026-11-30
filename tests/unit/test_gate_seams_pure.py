"""Pure tests for four small readers the complexity gate scores by unit coverage (fakes only)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from prismabib import search_view
from prismabib.errors import ConfigError
from prismabib.project import Project
from prismabib.sources.scopus import _entitlement_name
from prismabib.store import load
from tests.fake_dirs import FakeDir, MissingDir

pytestmark = pytest.mark.unit


class _TomlRoot:
    def __init__(self, text: str | None) -> None:
        self.text = text

    def __truediv__(self, other: str) -> _TomlRoot:
        return self

    def __str__(self) -> str:
        return "project.toml"

    def read_text(self, encoding: str = "utf-8") -> str:
        if self.text is None:
            raise OSError("gone")
        return self.text


def _project(text: str | None) -> Project:
    return cast("Project", SimpleNamespace(root=_TomlRoot(text)))


def test_table_view__none_without_a_table_else_the_valid_view() -> None:
    assert search_view.table_view(_project('[project]\nname = "x"\n')) is None
    assert search_view.table_view(_project('[search]\nview = "STANDARD"\n')) == "STANDARD"


@pytest.mark.parametrize("text", [None, "[search", '[search]\nview = "FULL"\n', "search = 3\n"])
def test_table_view__an_unreadable_file_or_a_bad_view__is_a_config_error(text: str | None) -> None:
    with pytest.raises(ConfigError):
        search_view.table_view(_project(text))


def _manifest(view: str) -> str:
    return json.dumps({"view": view})


def test_sealed_views__the_view_of_each_sealed_run_and_nothing_for_no_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_view, "is_sealed", lambda d: d.name != "open")
    raw = FakeDir(
        "raw",
        kids=[
            FakeDir("a", {"manifest.json": _manifest("STANDARD")}),
            FakeDir("b", {"manifest.json": _manifest("COMPLETE")}),
            FakeDir("open", {"manifest.json": _manifest("OTHER")}),
            FakeDir("_cache", {"manifest.json": _manifest("CACHE")}),
        ],
    )

    assert search_view.sealed_views(cast("Project", SimpleNamespace(raw_dir=raw))) == {
        "STANDARD",
        "COMPLETE",
    }
    assert search_view.sealed_views(cast("Project", SimpleNamespace(raw_dir=MissingDir()))) == set()


def _response(body: Any, *, raw: bytes | None = None) -> httpx.Response:
    return httpx.Response(403, content=raw) if raw is not None else httpx.Response(403, json=body)


def test_entitlement_name__the_server_text_else_the_view_else_unknown() -> None:
    text = {"service-error": {"status": {"statusText": "no COMPLETE entitlement"}}}

    assert _entitlement_name(_response(text), "COMPLETE") == "no COMPLETE entitlement"
    assert _entitlement_name(_response({"service-error": {"status": {}}}), "META") == "view=META"
    assert _entitlement_name(_response({"service-error": "x"}), None) == "unknown entitlement"
    assert _entitlement_name(_response(None, raw=b"<html>"), "STANDARD") == "view=STANDARD"
    assert _entitlement_name(_response([1]), None) == "unknown entitlement"


def test_record_subject_observations__only_loaded_records_and_only_successes_win() -> None:
    acc = SimpleNamespace(
        seen_record_ids={"r1", "r2"},
        unmatched_abstract_record_ids=set(),
        record_subject_area_coverage=[],
        abstract_subject_areas={"r2": frozenset({"1"})},
    )
    observed = {
        "r1": ("assigned", frozenset({"2600"})),
        "r2": ("not_found", frozenset()),
        "r9": ("assigned", frozenset({"1"})),
    }

    load._record_subject_observations(cast("Any", acc), "run-1", observed)  # pyright: ignore[reportPrivateUsage]

    assert acc.unmatched_abstract_record_ids == {"r9"}
    assert acc.record_subject_area_coverage == [
        ("r1", "run-1", "assigned"),
        ("r2", "run-1", "not_found"),
    ]
    assert acc.abstract_subject_areas == {"r1": frozenset({"2600"}), "r2": frozenset({"1"})}
