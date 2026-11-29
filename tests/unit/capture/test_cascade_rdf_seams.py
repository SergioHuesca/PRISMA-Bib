"""#503: the RDF cascade's functions, each at its own seam (no CLI, no fake service network).

The scenarios across the CLI, the store and the services are in the integration tests.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from prismabib.capture import cascade_commands
from prismabib.capture.cascade import _key_forms, capture_rdf_cascade, rdf_outcomes
from prismabib.capture.cascade_commands import _rdf_report, _run_standard
from prismabib.capture.cascade_rdf import held_scopus_ids, rdf_targets
from prismabib.config import Settings
from prismabib.errors import ConfigError, StoreError, ValidationError
from prismabib.project import Project
from prismabib.sources.ratelimit import RateLimiter
from prismabib.store.load import _load_rdf_cascade_run
from tests.store_helpers import make_entry, write_sealed_rdf_run, write_sealed_run

pytestmark = pytest.mark.unit

_FIX = Path(__file__).resolve().parents[2] / "fixtures" / "scopus_rdf"
_BODY = (_FIX / "abstract_meta_no_doi_two_authors_two_affiliations_keywords.rdf").read_bytes()
_NO_FIELDS = (_FIX / "abstract_meta_no_doi_no_author.rdf").read_bytes()
_BROKEN = (_FIX / "synthetic_malformed.rdf").read_bytes()
_ID = "9000000001"
_KEY = "seam-test-scopus-key-81d2c0aa"  # pragma: allowlist secret
_TOKEN = "seam test/token+9f3b"  # pragma: allowlist secret
_EMPTY = (
    b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
    b'xmlns:api="http://www.elsevier.com/xml/svapi/rdf/dtd/"><rdf:Description>'
    b"<api:eid>2-s2.0-9000000001</api:eid></rdf:Description></rdf:RDF>"
)


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)


def _project(tmp_path: Path) -> Project:
    return Project.init("s", title="S", root=tmp_path, search_view="STANDARD")


def _search(
    project: Project, entries: list[dict[str, Any]], run_id: str = "20260101T000000Z-aaaaaaaa"
) -> Path:
    return write_sealed_run(
        project.raw_dir,
        run_id,
        entries,
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        view="STANDARD",
    )


def _entry(n: int) -> dict[str, Any]:
    return make_entry(eid=f"2-s2.0-90000000000{n}", title=f"Study {n}")


# -- rdf_outcomes --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "body", "outcome"),
    [
        (401, b"{}", "refused"),
        (403, b"{}", "refused"),
        (404, b"", "not_found"),
        (200, _BROKEN, "malformed"),
        (200, _BODY, "value"),
        (200, _EMPTY, "absent"),
    ],
)
def test_rdf_outcomes__each_answer__has_its_outcome(status: int, body: bytes, outcome: str) -> None:
    (got,) = rdf_outcomes(_ID, status, body)

    assert (got.identifier, got.outcome, got.http_status) == (_ID, outcome, status)


def test_rdf_outcomes__value__counts_affiliations_and_lists_absent_fields() -> None:
    (got,) = rdf_outcomes(_ID, 200, _NO_FIELDS)

    assert got.affiliations == 0
    assert got.absent_fields == ["authors", "keywords", "affiliations"]
    (full,) = rdf_outcomes(_ID, 200, _BODY)
    assert full.affiliations == 1 and full.absent_fields == []


# -- _key_forms ----------------------------------------------------------------------------------


def test_key_forms__key_and_token__in_raw_percent_encoded_and_json_forms() -> None:
    settings = Settings(_env_file=None, scopus_api_key=_KEY, scopus_insttoken=_TOKEN)

    values, forms = _key_forms(settings)

    assert values == [_KEY, _TOKEN]
    assert {_KEY.encode(), _TOKEN.encode(), b"seam+test%2Ftoken%2B9f3b"} <= set(forms)
    assert json.dumps(_TOKEN)[1:-1].encode() in forms


def test_key_forms__no_token__is_just_the_key() -> None:
    values, _ = _key_forms(Settings(_env_file=None, scopus_api_key=_KEY))

    assert values == [_KEY]


# -- targets and held answers --------------------------------------------------------------------


def test_rdf_targets__distinct_ids_in_listing_order_skipping_placeholders(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _search(project, [_entry(2), _entry(1), _entry(2), {"error": "Result set was empty"}])

    assert rdf_targets(project) == ["900000000002", "900000000001"]


def test_rdf_targets__other_view_unsealed_and_missing_pages(tmp_path: Path) -> None:
    project = _project(tmp_path)
    write_sealed_run(
        project.raw_dir,
        "20260102T000000Z-bbbbbbbb",
        [_entry(3)],
        started_at=datetime(2026, 1, 2, tzinfo=UTC),
        view="COMPLETE",
    )
    run = _search(project, [_entry(1)])
    assert rdf_targets(project) == ["900000000001"]
    (run / "page-0000.jsonl").unlink()
    with pytest.raises(ValidationError, match="page-0000"):
        rdf_targets(project)


def test_rdf_targets__entry_without_an_eid__is_refused(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _search(project, [{"dc:title": "No id"}])

    with pytest.raises(ValidationError, match="no EID"):
        rdf_targets(project)


def test_held_scopus_ids__value_absent_not_found__not_refused_or_malformed(tmp_path: Path) -> None:
    project = _project(tmp_path)
    write_sealed_rdf_run(
        project.raw_dir,
        "20260103T000000Z-cccccccc",
        [
            ("1", 200, _BODY.replace(_ID.encode(), b"1")),
            ("2", 404, b""),
            ("3", 200, _EMPTY.replace(_ID.encode(), b"3")),
            ("4", 403, b"{}"),
            ("5", 200, _BROKEN),
        ],
    )

    assert held_scopus_ids(project) == {"1", "2", "3"}


def test_held_scopus_ids__no_cascade_dir__is_empty(tmp_path: Path) -> None:
    assert held_scopus_ids(_project(tmp_path)) == set()


# -- capture_rdf_cascade -------------------------------------------------------------------------


def _capture(project: Project, handler: Any, ids: list[str]) -> Any:
    return capture_rdf_cascade(
        project,
        scopus_ids=ids,
        settings=Settings(_env_file=None, scopus_api_key=_KEY),
        transport=httpx.MockTransport(handler),
        rate_limiter=RateLimiter(rate=1e6),
    )


def _serve(body: bytes) -> Any:
    return lambda request: httpx.Response(
        200, content=body.replace(_ID.encode(), request.url.path.rsplit("-", 1)[-1].encode())
    )


def test_capture_rdf_cascade__seals_one_raw_file_per_record(tmp_path: Path) -> None:
    project = _project(tmp_path)

    manifest = _capture(project, _serve(_BODY), ["scopus:2-s2.0-1", "2"])

    assert [r.identifiers for r in manifest.requests] == [["1"], ["2"]]
    run = project.raw_dir / "scopus-cascade" / manifest.run_id
    assert (run / "response-0001.rdf").read_bytes() == _BODY.replace(_ID.encode(), b"2")
    assert (manifest.trigger, manifest.fallback_opt_in) == ("search_view", False)


def test_capture_rdf_cascade__malformed_answer__aborts_and_nothing_is_sealed(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)

    with pytest.raises(ValidationError, match=r"2-s2.0-1"):
        _capture(project, lambda r: httpx.Response(200, content=_BROKEN), ["1", "2"])

    (run,) = (project.raw_dir / "scopus-cascade").iterdir()
    assert not (run / "manifest.json").exists()


def test_capture_rdf_cascade__quota__seals_what_was_read(tmp_path: Path) -> None:
    project = _project(tmp_path)
    quota = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "4102444800"}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("-2"):
            return httpx.Response(429, headers=quota)
        return _serve(_BODY)(request)

    manifest = _capture(project, handler, ["1", "2", "3"])

    assert manifest.stop_reason == "quota" and len(manifest.requests) == 1


def test_capture_rdf_cascade__bad_id_or_nothing__makes_no_directory(tmp_path: Path) -> None:
    project = _project(tmp_path)

    with pytest.raises(ValidationError):
        _capture(project, _serve(_BODY), ["x1"])
    assert _capture(project, _serve(_BODY), []) is None
    assert not (project.raw_dir / "scopus-cascade").exists()


# -- _rdf_report and the loader's RDF check ------------------------------------------------------


def test_rdf_report__counts_the_latest_answer_of_each_record(tmp_path: Path) -> None:
    project = _project(tmp_path)
    write_sealed_rdf_run(
        project.raw_dir,
        "20260103T000000Z-cccccccc",
        [("1", 403, b"{}"), ("2", 200, _BODY.replace(_ID.encode(), b"2"))],
    )
    write_sealed_rdf_run(
        project.raw_dir,
        "20260104T000000Z-dddddddd",
        [("1", 200, _BODY.replace(_ID.encode(), b"1"))],
    )

    assert _rdf_report(project) == ["rdf: value 2, absent 0, not_found 0, refused 0, malformed 0"]


def _acc() -> Any:
    return SimpleNamespace(malformed_entries=[])


def _manifest(run_dir: Path) -> Any:
    from prismabib.capture.manifest import CascadeRunManifest

    return CascadeRunManifest.model_validate_json((run_dir / "manifest.json").read_text("utf-8"))


def test_load_rdf_cascade_run__good_malformed_altered_and_disagreeing(tmp_path: Path) -> None:
    project = _project(tmp_path)
    run = write_sealed_rdf_run(
        project.raw_dir, "20260103T000000Z-cccccccc", [(_ID, 200, _BODY), ("2", 200, _BROKEN)]
    )
    acc = _acc()

    _load_rdf_cascade_run(acc, run, _manifest(run))

    assert [row[0] for row in acc.malformed_entries] == ["20260103T000000Z-cccccccc"]
    raw = json.loads((run / "manifest.json").read_text("utf-8"))
    raw["requests"][0]["outcomes"][0]["outcome"] = "absent"
    (run / "manifest.json").write_text(json.dumps(raw), "utf-8")
    with pytest.raises(StoreError, match="disagree"):
        _load_rdf_cascade_run(_acc(), run, _manifest(run))
    (run / "response-0000.rdf").write_bytes(_BODY + b" ")
    with pytest.raises(StoreError, match="digest"):
        _load_rdf_cascade_run(_acc(), run, _manifest(run))


# -- _run_standard -------------------------------------------------------------------------------


def _stub_run(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    monkeypatch.setattr(cascade_commands, "rdf_targets", lambda p: ["1", "2"])
    monkeypatch.setattr(
        cascade_commands,
        "capture_rdf_cascade",
        lambda p, **k: calls.append(f"rdf {k['scopus_ids']}"),
    )
    monkeypatch.setattr(cascade_commands, "build_store", lambda p, **k: calls.append("build"))
    monkeypatch.setattr(cascade_commands, "_targets", lambda p: [])
    monkeypatch.setattr(
        cascade_commands,
        "capture_openalex",
        lambda p, **k: calls.append("titles" if "titles" in k else "dois"),
    )
    monkeypatch.setattr(cascade_commands, "_write_back", lambda *a: calls.append("write-back"))
    monkeypatch.setattr(cascade_commands, "_field_report", lambda p: ["fields"])
    return calls


def test_run_standard__order__plan_rdf_build_titles_write_back_dois_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _stub_run(monkeypatch)
    lines: list[str] = []

    _run_standard(
        _project(tmp_path),
        scopus_budget=None,
        refresh=False,
        dry_run=False,
        settings=None,
        out=lines.append,
    )

    assert calls == ["rdf ['1', '2']", "build", "titles", "write-back", "dois", "build"]
    assert lines[0] == "rdf: 2 Abstract Retrieval requests planned"
    assert lines[-1] == "fields"


def test_run_standard__dry_run_and_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _stub_run(monkeypatch)
    lines: list[str] = []
    project = _project(tmp_path)

    _run_standard(
        project, scopus_budget=None, refresh=False, dry_run=True, settings=None, out=lines.append
    )
    assert calls == [] and lines[0].startswith("rdf: 2 ")
    with pytest.raises(ConfigError, match="--scopus-budget"):
        _run_standard(
            project, scopus_budget=5, refresh=False, dry_run=False, settings=None, out=lines.append
        )
    assert calls == []
