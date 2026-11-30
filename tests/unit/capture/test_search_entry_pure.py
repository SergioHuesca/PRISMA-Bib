"""The ``search`` command, the writer's checks and the RDF run lookups as pure logic (fakes only).

Real-file scenarios live in ``tests/integration``; these keep the unit tier (which the prepush
complexity gate reads) covering each function. The directory fake holds files in memory.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from typer.testing import CliRunner

from prismabib import cli
from prismabib.capture import cascade, writer
from prismabib.capture.cascade import (
    _Progress,
    capture_rdf_cascade,
    resumable_rdf_run,
    sealed_rdf_requests,
)
from prismabib.capture.manifest import CascadeIdentifierOutcome, CascadeRequest
from prismabib.config import Settings
from prismabib.errors import StoreError
from prismabib.project import Project
from prismabib.sources.scopus import RDF_MEDIA_TYPE
from tests.fake_dirs import FakeDir, MissingDir

pytestmark = pytest.mark.unit

runner = CliRunner()


# -- the ``search`` command -------------------------------------------------------------------------


def _manifest(view: str) -> SimpleNamespace:
    return SimpleNamespace(
        run_id="20260101T000000Z-aaaaaaaa",
        query="Q",
        view=view,
        total_results=12,
        pages_fetched=1,
        payload_sha256="0" * 64,
        client_version="0.1.0",
        criteria_version="1.0.0",
    )


@pytest.fixture
def search_fakes(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    seen: dict[str, Any] = {"standard": False, "checked": 0, "dry": False}
    project = SimpleNamespace(raw_dir=Path("raw"))
    monkeypatch.setattr(cli.Project, "open", lambda slug, root=None: project)
    monkeypatch.setattr(cli, "require_command", lambda p, c: "scopus+openalex")
    monkeypatch.setattr(
        cli, "search_view", lambda p: "STANDARD" if seen["standard"] else "COMPLETE"
    )
    monkeypatch.setattr(cli, "is_standard", lambda p: seen["standard"])
    monkeypatch.setattr(cli, "check_search_can_start", lambda p: seen.update(checked=1))
    monkeypatch.setattr(
        cli,
        "dry_run_plan",
        lambda p, max_requests=None: seen.update(dry=True) or (SimpleNamespace(), 3),
    )
    monkeypatch.setattr(cli, "format_plan", lambda *a: ["the plan"])
    monkeypatch.setattr(cli, "standard_summary", lambda d: ["parts 1"])

    def run(p: Any, **kw: Any) -> SimpleNamespace:
        seen["run"] = kw
        return _manifest("STANDARD" if seen["standard"] else "COMPLETE")

    monkeypatch.setattr(cli, "run_search", run)
    return seen


def test_search__a_complete_project__runs_by_cursor_and_prints_the_manifest(
    search_fakes: dict[str, Any],
) -> None:
    result = runner.invoke(cli.app, ["search", "demo"])

    assert result.exit_code == 0, result.output
    assert search_fakes["checked"] == 1 and search_fakes["run"]["max_requests"] is None
    assert (
        "view           COMPLETE" in result.output and "Next: prismabib build demo" in result.output
    )
    assert "parts 1" not in result.output


def test_search__a_standard_project__passes_the_plan_hook_and_the_cap_and_prints_the_summary(
    search_fakes: dict[str, Any],
) -> None:
    search_fakes["standard"] = True

    result = runner.invoke(cli.app, ["search", "demo", "--scopus-budget", "9"])

    assert result.exit_code == 0, result.output
    assert search_fakes["run"]["max_requests"] == 9 and search_fakes["run"]["on_plan"] is not None
    assert "STANDARD view" in result.output and "  parts 1" in result.output


def test_search__dry_run__prints_the_plan_and_checks_and_runs_nothing(
    search_fakes: dict[str, Any],
) -> None:
    search_fakes["standard"] = True

    result = runner.invoke(cli.app, ["search", "demo", "--dry-run"])

    assert result.exit_code == 0 and "the plan" in result.output
    assert search_fakes["dry"] and not search_fakes["checked"] and "run" not in search_fakes


def test_search__a_cap_in_a_complete_project__is_refused_before_anything(
    search_fakes: dict[str, Any],
) -> None:
    result = runner.invoke(cli.app, ["search", "demo", "--scopus-budget", "9"])

    assert result.exit_code != 0 and "--scopus-budget" in result.output
    assert "run" not in search_fakes


# -- the writer ---------------------------------------------------------------------------------------


def test_check_search_can_start__refuses_in_order_and_discards_only_when_nothing_resumes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(writer, "require_capability", lambda p, c: calls.append("capability"))
    monkeypatch.setattr(
        writer, "require_search_view_ready", lambda p, s: calls.append("ready") or "STANDARD"
    )
    monkeypatch.setattr(writer, "build_query_for_project", lambda p: "built")
    monkeypatch.setattr(writer, "_find_resumable_run", lambda *a, **k: None)
    monkeypatch.setattr(writer, "_refuse_other_view_run", lambda *a, **k: calls.append("other"))
    project = cast("Project", SimpleNamespace(raw_dir=Path("raw")))
    settings = cast("Settings", object())

    assert writer.check_search_can_start(project, settings) == "built"
    assert calls == ["capability", "ready", "other"]

    calls.clear()
    monkeypatch.setattr(writer, "_find_resumable_run", lambda *a, **k: Path("raw/run"))
    assert writer.check_search_can_start(project, settings, "given") == "given"
    assert calls == ["capability", "ready"]


def test_write_page__one_record_per_line_and_the_envelope_without_its_entries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    written: dict[str, bytes] = {}
    monkeypatch.setattr(writer, "guard_writable", lambda _run_dir: None)
    monkeypatch.setattr(
        writer, "atomic_write_bytes", lambda p, data: written.update({p.name: data})
    )
    page = {
        "search-results": {"opensearch:totalResults": "2", "entry": [{"b": 1, "a": 2}, {"c": 3}]}
    }

    writer._write_page(Path("run"), "page-0000.jsonl", page)  # pyright: ignore[reportPrivateUsage]

    assert written["page-0000.jsonl"] == b'{"a":2,"b":1}\n{"c":3}\n'
    envelope = json.loads(written["page-0000.meta.json"])
    assert envelope == {"search-results": {"opensearch:totalResults": "2"}}
    writer._write_page(Path("run"), "page-0001.jsonl", {"search-results": {"entry": {"a": 1}}})  # pyright: ignore[reportPrivateUsage]
    assert written["page-0001.jsonl"] == b'{"a":1}\n'


# -- the RDF run lookups over an in-memory directory -----------------------------------------------


def _request(identifier: str, status: int, outcome: str) -> CascadeRequest:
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


def _sidecar(media_type: str = RDF_MEDIA_TYPE, **fields: Any) -> str:
    return _Progress(
        fallback_opt_in=False,
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        media_type=media_type,
        **fields,
    ).model_dump_json()


def _project(*runs: FakeDir) -> Project:
    root = FakeDir("scopus-cascade", kids=list(runs))
    return cast("Project", SimpleNamespace(raw_dir=FakeDir("raw", kids=[root])))


def test_resumable_rdf_run__the_newest_unsealed_rdf_run__skips_sealed_json_and_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cascade, "is_sealed", lambda d: d.name == "20260103")
    older = FakeDir("20260101", {"progress.json": _sidecar()})
    newer = FakeDir("20260102", {"progress.json": _sidecar()})
    sealed = FakeDir("20260103", {"progress.json": _sidecar()})
    json_run = FakeDir("20260104", {"progress.json": _sidecar("application/json")})
    bare = FakeDir("20260105")

    found = resumable_rdf_run(_project(older, newer, sealed, json_run, bare))

    assert found is not None and found[0] is newer
    assert resumable_rdf_run(_project(sealed, json_run, bare)) is None
    assert resumable_rdf_run(cast("Project", SimpleNamespace(raw_dir=MissingDir()))) is None


def test_resumable_rdf_run__a_corrupt_sidecar__is_a_store_error_naming_run_and_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cascade, "is_sealed", lambda d: False)
    broken = FakeDir("20260101", {"progress.json": '{"requests": "no"'})

    with pytest.raises(StoreError, match=r"20260101.*progress\.json"):
        resumable_rdf_run(_project(broken))


def test_sealed_rdf_requests__only_sealed_rdf_runs_oldest_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from prismabib.capture.manifest import CascadeRunManifest

    monkeypatch.setattr(cascade, "is_sealed", lambda d: d.name != "20260103")

    def manifest(media_type: str, *ids: str) -> str:
        return CascadeRunManifest(
            run_id="r",
            started_at=datetime(2026, 1, 1, tzinfo=UTC),
            finished_at=datetime(2026, 1, 1, tzinfo=UTC),
            endpoint="e",
            client_version="0",
            criteria_version="1",
            fallback_opt_in=False,
            trigger="search_view",
            response_media_type=media_type,
            api_key_used=True,
            budget_requests=0,
            requests_made=len(ids),
            stop_reason="complete",
            requests=[_request(i, 200, "value") for i in ids],
            payload_files=[],
            payload_sha256="0" * 64,
        ).model_dump_json()

    runs = [
        FakeDir("20260102", {"manifest.json": manifest(RDF_MEDIA_TYPE, "2")}),
        FakeDir("20260101", {"manifest.json": manifest(RDF_MEDIA_TYPE, "1")}),
        FakeDir("20260103", {"manifest.json": manifest(RDF_MEDIA_TYPE, "9")}),  # not sealed
        FakeDir("20260104", {"manifest.json": manifest("application/json", "8")}),
    ]

    found = sealed_rdf_requests(_project(*runs))

    assert [r.identifiers for r in found] == [["1"], ["2"]]
    assert sealed_rdf_requests(cast("Project", SimpleNamespace(raw_dir=MissingDir()))) == []


def test_capture_rdf_cascade__resumes_asks_and_seals_with_the_cap_of_this_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: dict[str, Any] = {}
    progress = _Progress(fallback_opt_in=False, started_at=datetime(2026, 1, 1, tzinfo=UTC))
    monkeypatch.setattr(cascade, "require_capability", lambda p, c: None)
    monkeypatch.setattr(cascade, "resumable_rdf_run", lambda p: None)
    monkeypatch.setattr(cascade, "_new_rdf_run", lambda p: (Path("run"), progress))
    monkeypatch.setattr(cascade, "sealed_rdf_requests", lambda p: [])
    monkeypatch.setattr(cascade, "_ask_rdf", lambda *a, **k: asked.update(k, ids=a[2]))
    monkeypatch.setattr(cascade, "_seal_and_log", lambda *a, **k: "sealed")
    project = cast("Project", object())
    settings = Settings(_env_file=None, scopus_api_key="pure-rdf-key-1f0a77c2")  # type: ignore[arg-type]

    result = capture_rdf_cascade(
        project,
        scopus_ids=["scopus:1", "2"],
        request_cap=4,
        settings=settings,
        transport=httpx.MockTransport(lambda r: httpx.Response(404)),
    )

    assert result == "sealed" and asked["ids"] == ["1", "2"] and asked["answered"] is False
    assert progress.cap == 4

    monkeypatch.setattr(cascade, "resumable_rdf_run", lambda p: None)
    assert capture_rdf_cascade(project, scopus_ids=[], settings=settings) is None
