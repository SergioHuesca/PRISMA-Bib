"""#503: the RDF cascade's functions, each at its own seam (no CLI, no fake service network).

The scenarios across the CLI, the store and the services are in the integration tests.
"""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from prismabib.capture import cascade_commands
from prismabib.capture.cascade import (
    CONSECUTIVE_NOT_FOUND_LIMIT,
    _ask_rdf,
    _key_forms,
    _Progress,
    _rdf_ids,
    _Recorder,
    _retract_404s,
    _save,
    capture_rdf_cascade,
    rdf_outcomes,
    rdf_outcomes_agree,
    resumable_rdf_run,
)
from prismabib.capture.cascade_commands import _rdf_report, _run_standard, _Target
from prismabib.capture.cascade_rdf import held_scopus_ids, rdf_targets
from prismabib.capture.manifest import CascadeIdentifierOutcome, CascadeRequest
from prismabib.config import Settings
from prismabib.errors import (
    AuthError,
    CaptureCancelledError,
    EntitlementError,
    StoreError,
    ValidationError,
)
from prismabib.project import Project
from prismabib.sources.ratelimit import RateLimiter
from prismabib.sources.scopus import RDF_MEDIA_TYPE
from prismabib.store.load import _load_rdf_cascade_run
from tests.store_helpers import make_entry, write_sealed_rdf_run, write_sealed_run

pytestmark = pytest.mark.integration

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


def test_capture_rdf_cascade__malformed_answer__is_recorded_and_the_run_is_sealed(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)

    manifest = _capture(project, lambda r: httpx.Response(200, content=_BROKEN), ["1", "2"])

    assert [r.outcomes[0].outcome for r in manifest.requests] == ["malformed", "malformed"]
    assert held_scopus_ids(project) == set()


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
    return SimpleNamespace(
        malformed_entries=[],
        seen_record_ids={f"scopus:2-s2.0-{_ID}"},
        cascade_affiliations={},
        rdf_fields={},
        record_subject_area_coverage=[],
        abstract_subject_areas={},
        unmatched_abstract_record_ids=set(),
    )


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
    assert list(acc.rdf_fields) == [f"scopus:2-s2.0-{_ID}"]
    raw = json.loads((run / "manifest.json").read_text("utf-8"))
    raw["requests"][0]["outcomes"][0]["outcome"] = "absent"
    (run / "manifest.json").write_text(json.dumps(raw), "utf-8")
    with pytest.raises(StoreError, match="disagree"):
        _load_rdf_cascade_run(_acc(), run, _manifest(run))
    (run / "response-0000.rdf").write_bytes(_BODY + b" ")
    with pytest.raises(StoreError, match="digest"):
        _load_rdf_cascade_run(_acc(), run, _manifest(run))


def test_load_rdf_cascade_run__many_requests__hashes_the_run_payload_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from prismabib.store import load

    project = _project(tmp_path)
    ids = ["1", "2", "3", "4", "5"]
    run = write_sealed_rdf_run(
        project.raw_dir,
        "20260103T000000Z-cccccccc",
        [(i, 200, _BODY.replace(_ID.encode(), i.encode())) for i in ids],
    )
    calls: list[int] = []
    real = load.payload_sha256
    monkeypatch.setattr(load, "payload_sha256", lambda *a: calls.append(1) or real(*a))

    _load_rdf_cascade_run(_acc(), run, _manifest(run))

    assert len(calls) == 1  # linear in the run, not once per request


def test_load_rdf_cascade_run__an_altered_sibling_file__is_refused(tmp_path: Path) -> None:
    project = _project(tmp_path)
    run = write_sealed_rdf_run(
        project.raw_dir,
        "20260103T000000Z-cccccccc",
        [("1", 200, _BODY.replace(_ID.encode(), b"1")), ("2", 200, _BROKEN)],
    )
    manifest = _manifest(run)
    (run / manifest.requests[1].file).write_bytes(b"altered")

    with pytest.raises(StoreError, match="digest"):
        _load_rdf_cascade_run(_acc(), run, manifest)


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


def test_run_standard__dry_run__sends_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _stub_run(monkeypatch)
    lines: list[str] = []

    _run_standard(
        _project(tmp_path),
        scopus_budget=3,
        refresh=False,
        dry_run=True,
        settings=None,
        out=lines.append,
    )

    assert calls == [] and lines[0].startswith("rdf: 2 ")


@pytest.mark.parametrize("reason", ["budget", "quota"])
def test_run_standard__budget__is_this_calls_request_cap__and_a_stop_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    _stub_run(monkeypatch)
    seen: dict[str, Any] = {}

    def capture(project: Project, **kwargs: Any) -> Any:
        seen.update(kwargs)
        return SimpleNamespace(stop_reason=reason)

    monkeypatch.setattr(cascade_commands, "capture_rdf_cascade", capture)
    lines: list[str] = []

    _run_standard(
        _project(tmp_path),
        scopus_budget=7,
        refresh=False,
        dry_run=False,
        settings=None,
        out=lines.append,
    )

    assert seen["request_cap"] == 7
    assert any(line.startswith("rdf: stopped") for line in lines)


# -- resume (#505) -------------------------------------------------------------------------------


def _answered(identifier: str, outcome: str) -> CascadeRequest:
    return CascadeRequest(
        index=0,
        file="response-0000.rdf",
        sha256="0" * 64,
        encoding="raw",
        view="META",
        identifiers=[identifier],
        http_status=200,
        retrieved_at=datetime(2026, 1, 1, tzinfo=UTC),
        outcomes=[
            CascadeIdentifierOutcome(identifier=identifier, outcome=outcome, http_status=200)  # type: ignore[arg-type]
        ],
    )


def _unsealed(
    project: Project, name: str, *requests: CascadeRequest, media_type: str = RDF_MEDIA_TYPE
) -> Path:
    run_dir = project.raw_dir / "scopus-cascade" / name
    run_dir.mkdir(parents=True)
    _save(
        run_dir,
        _Progress(
            fallback_opt_in=media_type != RDF_MEDIA_TYPE,
            media_type=media_type,
            started_at=datetime(2026, 1, 1, tzinfo=UTC),
            requests=list(requests),
        ),
    )
    return run_dir


def test_resumable_rdf_run__none_without_an_unsealed_rdf_run(tmp_path: Path) -> None:
    project = _project(tmp_path)
    assert resumable_rdf_run(project) is None
    _unsealed(project, "20260101T000000Z-aaaaaaaa", media_type="application/json")
    assert resumable_rdf_run(project) is None


def test_resumable_rdf_run__the_newest_unsealed_rdf_run(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _unsealed(project, "20260101T000000Z-aaaaaaaa", _answered("1", "value"))
    newest = _unsealed(project, "20260102T000000Z-bbbbbbbb", _answered("2", "value"))

    found = resumable_rdf_run(project)

    assert found is not None and found[0] == newest


def test_held_scopus_ids__the_run_to_resume_holds_its_answers_but_not_refused_or_malformed(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    _unsealed(
        project,
        "20260101T000000Z-aaaaaaaa",
        _answered("1", "value"),
        _answered("2", "absent"),
        _answered("3", "not_found"),
        _answered("4", "refused"),
        _answered("5", "malformed"),
    )

    assert held_scopus_ids(project) == {"1", "2", "3"}


def test_complete_cascade__an_unsealed_run_is_not_resumed_and_holds_nothing(
    tmp_path: Path,
) -> None:
    """The held-answer rules are STANDARD's: a COMPLETE cascade still plans the same requests."""
    project = Project.init("c", title="C", root=tmp_path)
    _unsealed(
        project,
        "20260101T000000Z-aaaaaaaa",
        _answered("5", "value"),
        media_type="application/json",
    )
    target = _Target(None, "Title", 2020, scopus_id="5")

    assert cascade_commands._plan(project, [target]) == ([], ["5"])  # pyright: ignore[reportPrivateUsage]
    assert resumable_rdf_run(project) is None


# -- the cap loop (#505) -------------------------------------------------------------------------


def test_rdf_ids__strips_prefixes_dedups_and_refuses_a_bad_id_or_cap() -> None:
    assert _rdf_ids(["scopus:1", "2-s2.0-1", "2"], None) == ["1", "2"]
    with pytest.raises(ValidationError, match="numeric"):
        _rdf_ids(["x1"], None)
    with pytest.raises(ValidationError, match="at least 1"):
        _rdf_ids(["1"], 0)


class _CountingClient:
    """Stands in for ScopusClient: every call adds ``cost`` responses to the progress."""

    def __init__(self, progress: _Progress, cost: int = 1) -> None:
        self.progress, self.cost, self.asked = progress, cost, []

    def abstract_meta_rdf(self, eid: str) -> None:
        self.asked.append(eid)
        self.progress.responses_seen += self.cost
        self.progress.requests.append(_answered(eid.removeprefix("2-s2.0-"), "value"))


def _recorder(progress: _Progress, tmp_path: Path) -> _Recorder:
    return _Recorder(tmp_path, progress, secrets=[])


@pytest.mark.parametrize(
    ("cap", "cost", "asked", "stop"),
    [(None, 1, 3, "complete"), (3, 1, 3, "complete"), (2, 1, 2, "budget"), (2, 3, 1, "budget")],
)
def test_ask_rdf__the_cap_is_checked_before_each_request_on_responses_not_records(
    tmp_path: Path, cap: int | None, cost: int, asked: int, stop: str
) -> None:
    progress = _Progress(fallback_opt_in=False, started_at=datetime(2026, 1, 1, tzinfo=UTC))
    client = _CountingClient(progress, cost)

    _ask_rdf(
        client, _recorder(progress, tmp_path), ["1", "2", "3"], cap, answered=False, held=False
    )  # type: ignore[arg-type]

    assert (len(client.asked), progress.stop_reason) == (asked, stop)


def test_ask_rdf__earlier_calls_responses_of_a_resumed_run_do_not_count(tmp_path: Path) -> None:
    progress = _Progress(
        fallback_opt_in=False, started_at=datetime(2026, 1, 1, tzinfo=UTC), responses_seen=50
    )
    client = _CountingClient(progress)

    _ask_rdf(client, _recorder(progress, tmp_path), ["1", "2", "3"], 2, answered=False, held=False)  # type: ignore[arg-type]

    assert len(client.asked) == 2 and progress.responses_seen == 52


# -- refusals and the 404 stop (#506) ------------------------------------------------------------


def _reply(identifier: str, status: int, outcome: str) -> CascadeRequest:
    return _answered(identifier, outcome).model_copy(
        update={
            "http_status": status,
            "outcomes": [
                CascadeIdentifierOutcome(
                    identifier=identifier,
                    outcome=outcome,  # type: ignore[arg-type]
                    http_status=status,
                )
            ],
        }
    )


class _Scripted:
    """Stands in for ScopusClient: answers each id as ``script`` says, else a value."""

    def __init__(self, progress: _Progress, script: dict[str, Any]) -> None:
        self.progress, self.script, self.asked = progress, script, []

    def abstract_meta_rdf(self, eid: str) -> None:
        self.asked.append(eid)
        ident = eid.removeprefix("2-s2.0-")
        what = self.script.get(ident, 200)
        status, outcome = (what, "value") if what == 200 else (what, "not_found")
        if what in (401, 403):
            outcome = "refused"
        self.progress.responses_seen += 1
        self.progress.requests.append(_reply(ident, status, outcome))
        if what == 401:
            raise AuthError("401")
        if what == 403:
            raise EntitlementError("403")


def _ask(tmp_path: Path, ids: list[str], script: dict[str, Any], *, answered: bool) -> _Scripted:
    progress = _Progress(fallback_opt_in=False, started_at=datetime(2026, 1, 1, tzinfo=UTC))
    client = _Scripted(progress, script)
    _ask_rdf(client, _recorder(progress, tmp_path), ids, None, answered=answered, held=answered)  # type: ignore[arg-type]
    return client


@pytest.mark.parametrize(("status", "error"), [(401, AuthError), (403, EntitlementError)])
def test_ask_rdf__a_refusal_on_the_first_request__aborts_only_with_nothing_answered(
    tmp_path: Path, status: int, error: type[Exception]
) -> None:
    ids = ["1", "2", "3"]
    with pytest.raises(error):
        _ask(tmp_path, ids, {"1": status}, answered=False)

    client = _ask(tmp_path, ids, {"1": status}, answered=True)

    assert client.asked == ["2-s2.0-1", "2-s2.0-2", "2-s2.0-3"]


def test_ask_rdf__a_refusal_after_the_first_request__never_aborts(tmp_path: Path) -> None:
    client = _ask(tmp_path, ["1", "2", "3"], {"2": 403, "3": 401}, answered=False)

    assert len(client.asked) == 3


def _many(n: int) -> list[str]:
    return [str(i) for i in range(1, n + 1)]


def test_ask_rdf__ten_404s_in_a_row_with_nothing_answered__stop_and_become_refusals(
    tmp_path: Path,
) -> None:
    ids = _many(CONSECUTIVE_NOT_FOUND_LIMIT + 2)
    progress = _Progress(fallback_opt_in=False, started_at=datetime(2026, 1, 1, tzinfo=UTC))
    client = _Scripted(progress, dict.fromkeys(ids, 404))

    with pytest.raises(EntitlementError, match="404"):
        _ask_rdf(client, _recorder(progress, tmp_path), ids, None, answered=False, held=False)  # type: ignore[arg-type]

    assert len(client.asked) == CONSECUTIVE_NOT_FOUND_LIMIT
    assert {r.outcomes[0].outcome for r in progress.requests} == {"refused"}
    assert {r.http_status for r in progress.requests} == {404}


@pytest.mark.parametrize(
    ("answered", "script"),
    [
        (True, {}),  # the project holds an answer
        (False, {"1": 200}),  # answered earlier in the call
        (False, {"10": 403}),  # a run of 404s broken by another response
    ],
)
def test_ask_rdf__404s_below_the_stop__never_stop_it(
    tmp_path: Path, answered: bool, script: dict[str, int]
) -> None:
    ids = _many(CONSECUTIVE_NOT_FOUND_LIMIT * 2 - 1)
    client = _ask(tmp_path, ids, dict.fromkeys(ids, 404) | script, answered=answered)

    assert len(client.asked) == len(ids)


def test_retract_404s__only_the_last_ones__are_turned_into_refusals(tmp_path: Path) -> None:
    progress = _Progress(
        fallback_opt_in=False,
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        requests=[
            _reply("1", 200, "value"),
            _reply("2", 404, "not_found"),
            _reply("3", 404, "not_found"),
        ],
    )
    run_dir = tmp_path / "run"
    run_dir.mkdir()

    _retract_404s(run_dir, progress, 2)

    assert [r.outcomes[0].outcome for r in progress.requests] == ["value", "refused", "refused"]
    assert (run_dir / "progress.json").is_file()


def test_rdf_outcomes_agree__a_404_may_be_not_found_or_refused__nothing_else_may_differ() -> None:
    expected = rdf_outcomes("1", 404, b"")
    refused = _reply("1", 404, "refused")
    assert rdf_outcomes_agree(_reply("1", 404, "not_found"), expected)
    assert rdf_outcomes_agree(refused, expected)
    assert not rdf_outcomes_agree(_reply("1", 404, "value"), expected)
    # only a 404 may be retracted: a 200 answer stays what its bytes say
    ok = rdf_outcomes("1", 200, _BODY.replace(_ID.encode(), b"1"))
    assert rdf_outcomes_agree(_answered("1", "value").model_copy(update={"outcomes": ok}), ok)
    assert not rdf_outcomes_agree(_reply("1", 200, "refused"), ok)


def test_load_rdf_cascade_run__a_run_with_retracted_404s__loads(tmp_path: Path) -> None:
    project = _project(tmp_path)
    run = write_sealed_rdf_run(
        project.raw_dir, "20260104T000000Z-dddddddd", [(_ID, 200, _BODY), ("2", 404, b"")]
    )
    raw = json.loads((run / "manifest.json").read_text("utf-8"))
    raw["requests"][1]["outcomes"][0]["outcome"] = "refused"
    (run / "manifest.json").write_text(json.dumps(raw), "utf-8")

    _load_rdf_cascade_run(_acc(), run, _manifest(run))  # does not raise


# -- the 404 streak survives an interrupted call (review of #490) ---------------------------------


def _interrupted_after(project: Project, handler: Any, ids: list[str], n: int) -> None:
    """Call 1: cancel once ``n`` records were answered; the run stays unsealed."""
    stop = threading.Event()

    def on_progress(progress: Any) -> None:
        if progress.requests_done >= n:
            stop.set()

    with pytest.raises(CaptureCancelledError):
        capture_rdf_cascade(
            project,
            scopus_ids=ids,
            settings=Settings(_env_file=None, scopus_api_key=_KEY),
            transport=httpx.MockTransport(handler),
            rate_limiter=RateLimiter(rate=1e6),
            cancel=stop,
            on_progress=on_progress,
        )


def test_capture_rdf_cascade__404s_before_an_interrupt__count_toward_the_stop_on_resume(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    ids = _many(20)
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(404)

    _interrupted_after(project, handler, ids, 3)
    assert len(asked) == 3

    with pytest.raises(EntitlementError, match="404"):
        _capture(project, handler, ids[3:])

    assert len(asked) == CONSECUTIVE_NOT_FOUND_LIMIT
    resumed = resumable_rdf_run(project)
    assert resumed is not None
    assert {r.outcomes[0].outcome for r in resumed[1].requests} == {"refused"}
    assert held_scopus_ids(project) == set()


def test_capture_rdf_cascade__a_value_after_the_404s__keeps_them_held_on_resume(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    ids = _many(30)
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        if request.url.path.endswith("-4"):
            return _serve(_BODY)(request)
        return httpx.Response(404)

    _interrupted_after(project, handler, ids, 4)

    manifest = _capture(project, handler, ids[4:])

    assert len(asked) == len(ids) and manifest.stop_reason == "complete"
    assert held_scopus_ids(project) == set(ids)


def test_resumable_rdf_run__a_corrupt_progress_file__is_a_project_error_naming_it(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    run = _unsealed(project, "20260101T000000Z-aaaaaaaa", _answered("1", "value"))
    (run / "progress.json").write_text('{"requests": "not a list"', encoding="utf-8")

    with pytest.raises(StoreError, match=r"progress\.json") as caught:
        resumable_rdf_run(project)

    assert run.name in str(caught.value)


def test_capture_rdf_cascade__a_sealed_run_of_only_404s__does_not_stop_the_next_breaker(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    ids = _many(30)
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(404)

    first = capture_rdf_cascade(
        project,
        scopus_ids=ids[:5],
        request_cap=5,
        settings=Settings(_env_file=None, scopus_api_key=_KEY),
        transport=httpx.MockTransport(handler),
        rate_limiter=RateLimiter(rate=1e6),
    )
    assert first is not None and len(asked) == 5  # sealed by the cap, only 404s

    asked.clear()
    with pytest.raises(EntitlementError, match="404"):
        _capture(project, handler, ids[5:])

    assert len(asked) == CONSECUTIVE_NOT_FOUND_LIMIT


def test_capture_rdf_cascade__a_sealed_run_of_only_not_found__lets_a_first_403_continue(
    tmp_path: Path,
) -> None:
    """Decision 24: for the 401/403 abort, not_found in a sealed run is an answer."""
    project = _project(tmp_path)
    ids = _many(8)
    first = capture_rdf_cascade(
        project,
        scopus_ids=ids[:3],
        request_cap=3,
        settings=Settings(_env_file=None, scopus_api_key=_KEY),
        transport=httpx.MockTransport(lambda r: httpx.Response(404)),
        rate_limiter=RateLimiter(rate=1e6),
    )
    assert first is not None

    manifest = _capture(project, lambda r: httpx.Response(403), ids[3:])

    assert [r.http_status for r in manifest.requests] == [403] * 5
    assert {r.outcomes[0].outcome for r in manifest.requests} == {"refused"}
