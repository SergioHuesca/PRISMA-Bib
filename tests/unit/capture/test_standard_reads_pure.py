"""Readers of the STANDARD runs and the query, as pure logic over fakes (no files, no store).

Real-file scenarios live in ``tests/integration``; these keep the unit tier (which the prepush
complexity gate reads) covering each function.
"""

from __future__ import annotations

import io
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from prismabib import query
from prismabib.capture import cascade_commands, cascade_rdf
from prismabib.capture.manifest import (
    CascadeIdentifierOutcome,
    CascadeRequest,
    RunManifest,
)
from prismabib.errors import ConfigError, StoreError, ValidationError
from prismabib.project import Project
from prismabib.report import standard
from prismabib.sources.scopus import RDF_MEDIA_TYPE
from prismabib.store import load
from tests.fake_dirs import FakeDir

pytestmark = pytest.mark.unit

_PROJECT = cast("Project", object())


def _request(identifier: str, outcome: str, status: int = 200) -> CascadeRequest:
    return CascadeRequest(
        index=0,
        file="response-0000.rdf",
        sha256="0" * 64,
        encoding="raw",
        view="META",
        identifiers=[identifier],
        http_status=status,
        retrieved_at=datetime(2026, 1, 1, tzinfo=UTC),
        outcomes=[
            CascadeIdentifierOutcome(identifier=identifier, outcome=outcome, http_status=status)  # type: ignore[arg-type]
        ],
    )


def test_dry_run__prints_the_planned_counts_and_skips_the_levels_without_opt_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cascade_commands, "_plan", lambda p, t: (["10.1/a"], ["1", "2"]))
    monkeypatch.setattr(cascade_commands, "_openalex_inputs", lambda p, t, r: (["10.1/b"], []))
    on, off = [], []

    cascade_commands._dry_run(_PROJECT, [], opt_in=True, refresh=False, out=on.append)  # pyright: ignore[reportPrivateUsage]
    cascade_commands._dry_run(_PROJECT, [], opt_in=False, refresh=False, out=off.append)  # pyright: ignore[reportPrivateUsage]

    assert on[:3] == [
        "level 2: 1 DOIs planned",
        "level 3: up to 2 Scopus ids planned",
        "openalex: 1 DOIs, 0 titles planned",
    ]
    assert off[:2] == ["level 2: skipped (no --opt-in)", "level 3: skipped"]


def test_sealed__lists_the_sealed_directories_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cascade_commands, "is_sealed", lambda d: d.name != "b")
    base = FakeDir("base", kids=[FakeDir("c"), FakeDir("a"), FakeDir("b")])

    found = cascade_commands._sealed(cast("Path", base))  # pyright: ignore[reportPrivateUsage]

    assert [d.name for d in found] == ["a", "c"]  # type: ignore[attr-defined]
    assert cascade_commands._sealed(cast("Path", SimpleNamespace(is_dir=lambda: False))) == []  # pyright: ignore[reportPrivateUsage]


def _search_manifest(view: str, *files: str) -> str:
    return RunManifest(
        run_id="20260101T000000Z-aaaaaaaa",
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        finished_at=datetime(2026, 1, 1, tzinfo=UTC),
        endpoint="e",
        query="Q",
        view=view,  # type: ignore[arg-type]
        total_results=1,
        pages_fetched=len(files),
        payload_files=list(files),
        payload_sha256="0" * 64,
        client_version="0",
        criteria_version="1",
    ).model_dump_json()


def test_search_scopus_ids__every_distinct_record_of_the_standard_runs_in_listing_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    standard_run = FakeDir(
        "std",
        {
            "manifest.json": _search_manifest("STANDARD", "p0.jsonl", "p1.jsonl"),
            "p0.jsonl": '{"eid":"2-s2.0-1"}\n{"eid":"2-s2.0-2"}\n',
            "p1.jsonl": '{"eid":"2-s2.0-2"}\n{"eid":"2-s2.0-3"}\n',
        },
    )
    complete_run = FakeDir("cmp", {"manifest.json": _search_manifest("COMPLETE", "p0.jsonl")})
    monkeypatch.setattr(
        cascade_rdf, "_sealed_search_run_dirs", lambda _raw: [complete_run, standard_run]
    )
    project = cast("Project", SimpleNamespace(raw_dir=Path("raw")))

    assert cascade_rdf.search_scopus_ids(project) == ["1", "2", "3"]

    broken = FakeDir("bad", {"manifest.json": _search_manifest("STANDARD", "gone.jsonl")})
    monkeypatch.setattr(cascade_rdf, "_sealed_search_run_dirs", lambda _raw: [broken])
    with pytest.raises(ValidationError, match=r"lacks gone.jsonl"):
        cascade_rdf.search_scopus_ids(project)


_TOML = b'[query]\nterms = ["carbon"]\nfields = ["TITLE-ABS-KEY"]\n'


class _TomlFile:
    def __init__(self, data: bytes | None) -> None:
        self.data = data

    def __str__(self) -> str:
        return "project.toml"

    def is_file(self) -> bool:
        return self.data is not None

    def open(self, mode: str) -> io.BytesIO:
        return io.BytesIO(self.data or b"")


class _Root:
    def __init__(self, data: bytes | None) -> None:
        self.file = _TomlFile(data)

    def __truediv__(self, other: str) -> _TomlFile:
        return self.file


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (None, "not found"),
        (b"[query", "not valid TOML"),
        (b"title = 'x'\n", "no \\[query\\] table"),
        (b"query = 3\n", "must be a table"),
    ],
)
def test_build_query_for_project__each_unreadable_project_file__is_a_config_error(
    data: bytes | None, message: str
) -> None:
    with pytest.raises(ConfigError, match=message):
        query.build_query_for_project(cast("Project", SimpleNamespace(root=_Root(data))))


def test_build_query_for_project__renders_the_query_table() -> None:
    project = cast("Project", SimpleNamespace(root=_Root(_TOML)))

    assert "carbon" in query.build_query_for_project(project)


def test_rdf_value_ids__only_value_answers_of_an_rdf_run() -> None:
    rdf = SimpleNamespace(
        response_media_type=RDF_MEDIA_TYPE,
        requests=[_request("1", "value"), _request("2", "absent"), _request("3", "not_found", 404)],
    )
    other = SimpleNamespace(response_media_type="application/json", requests=rdf.requests)

    assert standard._rdf_value_ids(rdf) == {"scopus:2-s2.0-1"}  # type: ignore[arg-type]  # pyright: ignore[reportPrivateUsage]
    assert standard._rdf_value_ids(other) == set()  # type: ignore[arg-type]  # pyright: ignore[reportPrivateUsage]


class _Connection:
    def __init__(self, ids: list[str]) -> None:
        self.ids = ids

    def execute(self, _sql: str) -> _Connection:
        return self

    def fetchall(self) -> list[tuple[str]]:
        return [(i,) for i in self.ids]


def test_rdf_completed__counts_stored_records_with_a_value_in_a_sealed_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers = {
        "20260101": {"scopus:2-s2.0-1", "scopus:2-s2.0-2"},
        "20260102": {"scopus:2-s2.0-2", "scopus:2-s2.0-9"},
    }
    monkeypatch.setattr(standard, "is_sealed", lambda d: d.name != "20260103")
    monkeypatch.setattr(standard, "_read_manifest", lambda d: d)
    monkeypatch.setattr(standard, "_rdf_value_ids", lambda d: answers.get(d.name, {"unsealed"}))
    cascade_dir = FakeDir("scopus-cascade", kids=[FakeDir(n) for n in (*answers, "20260103")])
    project = cast("Project", SimpleNamespace(raw_dir=FakeDir("raw", kids=[cascade_dir])))

    count = standard.rdf_completed(
        project, cast("Any", _Connection(["scopus:2-s2.0-1", "scopus:2-s2.0-2"]))
    )

    assert count == 2  # record 9 is not stored, record 2 counts once


class _Acc:
    def __init__(self) -> None:
        self.malformed_entries: list[Any] = []
        self.seen_record_ids = {"scopus:2-s2.0-1"}


def test_load_rdf_cascade_run__folds_values_notes_malformed_and_refuses_disagreement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    folded: list[str] = []
    monkeypatch.setattr(load, "_verify_cascade_payload", lambda d, m: None)
    monkeypatch.setattr(load, "_verified_cascade_bytes", lambda d, m, r: b"body")
    monkeypatch.setattr(load, "_fold_rdf_answer", lambda acc, f, ident, data: folded.append(ident))
    monkeypatch.setattr(load, "_rdf_subject_answer", lambda r, d: "answer")
    monkeypatch.setattr(
        load, "_note_subject_answer", lambda o, rid, a: folded.append(f"note {rid}")
    )
    monkeypatch.setattr(load, "_record_subject_observations", lambda *a: folded.append("observed"))
    manifest = SimpleNamespace(run_id="run-1", requests=[_request("1", "value")])
    acc = _Acc()
    outcome = {"value": "value"}

    def expect(ident: str, status: int, data: bytes) -> list[Any]:
        return [SimpleNamespace(outcome=outcome.get("v", "value"))]

    monkeypatch.setattr(load, "rdf_outcomes", expect)
    monkeypatch.setattr(load, "rdf_outcomes_agree", lambda r, e: True)

    load._load_rdf_cascade_run(cast("Any", acc), Path("run"), cast("Any", manifest))  # pyright: ignore[reportPrivateUsage]

    assert folded == ["1", "note scopus:2-s2.0-1", "observed"] and acc.malformed_entries == []

    outcome["v"] = "malformed"
    monkeypatch.setattr(load, "rdf_outcomes", lambda *a: [SimpleNamespace(outcome="malformed")])
    load._load_rdf_cascade_run(cast("Any", acc), Path("run"), cast("Any", manifest))  # pyright: ignore[reportPrivateUsage]
    assert acc.malformed_entries[0][:2] == ("run-1", "scopus-cascade/run-1/response-0000.rdf")

    monkeypatch.setattr(load, "rdf_outcomes_agree", lambda r, e: False)
    with pytest.raises(StoreError, match="disagree"):
        load._load_rdf_cascade_run(cast("Any", acc), Path("run"), cast("Any", manifest))  # pyright: ignore[reportPrivateUsage]
