"""#490 RDF cascade seams as pure logic: fakes for the client, the writes and the project.

The same behaviour is exercised against real files in ``tests/integration/capture``; these keep
the unit tier (which the prepush complexity gate reads) covering each function.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from prismabib.capture import cascade, cascade_commands, cascade_rdf
from prismabib.capture.cascade import (
    CONSECUTIVE_NOT_FOUND_LIMIT,
    _ask_rdf,
    _key_forms,
    _Progress,
    _rdf_ids,
    _Recorder,
    _request_rdf,
    rdf_outcomes,
    rdf_outcomes_agree,
)
from prismabib.capture.manifest import CascadeIdentifierOutcome, CascadeRequest
from prismabib.config import Settings
from prismabib.errors import (
    AuthError,
    EntitlementError,
    QuotaExceededError,
    ValidationError,
)
from prismabib.project import Project
from prismabib.sources.scopus import RDF_MEDIA_TYPE

pytestmark = pytest.mark.unit

_PROJECT = cast("Project", object())
_KEY = "pure-seam-scopus-key-5d2e8b71"  # pragma: allowlist secret
_TOKEN = "pure seam/token+4a"  # pragma: allowlist secret
_EMPTY = (
    b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
    b'xmlns:api="http://www.elsevier.com/xml/svapi/rdf/dtd/"><rdf:Description>'
    b"<api:eid>2-s2.0-9000000001</api:eid></rdf:Description></rdf:RDF>"
)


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


def _progress(**fields: Any) -> _Progress:
    return _Progress(
        fallback_opt_in=False,
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        media_type=RDF_MEDIA_TYPE,
        **fields,
    )


@pytest.fixture
def writes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replace the file writes of the cascade module; every call is listed by what it wrote."""
    done: list[str] = []
    monkeypatch.setattr(cascade, "guard_writable", lambda _run_dir: None)
    monkeypatch.setattr(cascade, "atomic_write_bytes", lambda path, _data: done.append(path.name))
    monkeypatch.setattr(cascade, "_save", lambda _run_dir, _progress: done.append("progress"))
    return done


def test_rdf_ids__strips_prefixes_dedups_and_refuses_a_bad_id_or_cap() -> None:
    assert _rdf_ids(["scopus:1", "2-s2.0-1", "2"], None) == ["1", "2"]
    with pytest.raises(ValidationError, match="numeric"):
        _rdf_ids(["x1"], None)
    with pytest.raises(ValidationError, match="at least 1"):
        _rdf_ids(["1"], 0)


def test_key_forms__key_and_token__in_raw_percent_encoded_and_json_forms() -> None:
    settings = Settings(_env_file=None, scopus_api_key=_KEY, scopus_insttoken=_TOKEN)  # type: ignore[arg-type]

    values, forms = _key_forms(settings)

    assert values == [_KEY, _TOKEN]
    assert {_KEY.encode(), _TOKEN.encode(), b"pure+seam%2Ftoken%2B4a"} <= set(forms)


def test_rdf_outcomes__each_answer__has_its_outcome() -> None:
    assert rdf_outcomes("1", 401, b"")[0].outcome == "refused"
    assert rdf_outcomes("1", 404, b"")[0].outcome == "not_found"
    assert rdf_outcomes("9000000001", 200, b"<broken")[0].outcome == "malformed"
    assert rdf_outcomes("9000000001", 200, _EMPTY)[0].outcome == "absent"


def test_rdf_outcomes_agree__a_404_may_be_not_found_or_refused__nothing_else_may_differ() -> None:
    expected = rdf_outcomes("1", 404, b"")

    assert rdf_outcomes_agree(_request("1", 404, "not_found"), expected)
    assert rdf_outcomes_agree(_request("1", 404, "refused"), expected)
    assert not rdf_outcomes_agree(_request("1", 404, "value"), expected)
    ok = rdf_outcomes("9000000001", 200, _EMPTY)
    stored = _request("9000000001", 200, "absent").model_copy(update={"outcomes": ok})
    assert rdf_outcomes_agree(stored, ok)
    assert not rdf_outcomes_agree(_request("9000000001", 200, "refused"), ok)


class _Client:
    """Stands in for ``ScopusClient``: ``script`` maps an id to an error to raise."""

    def __init__(
        self, progress: _Progress, script: dict[str, Exception | int] | None = None
    ) -> None:
        self.progress, self.script, self.asked = progress, script or {}, []

    def abstract_meta_rdf(self, eid: str) -> None:
        self.asked.append(eid)
        ident = eid.removeprefix("2-s2.0-")
        what = self.script.get(ident, 200)
        self.progress.responses_seen += 1
        if isinstance(what, Exception):
            self.progress.requests.append(_request(ident, 403, "refused"))
            raise what
        outcome = "value" if what == 200 else "not_found"
        self.progress.requests.append(_request(ident, what, outcome))


def test_request_rdf__quota_is_false__a_refusal_raises_only_when_it_may_abort() -> None:
    progress = _progress()
    assert _request_rdf(_Client(progress), "1", may_abort=True) is True  # type: ignore[arg-type]
    assert (
        _request_rdf(_Client(progress, {"1": QuotaExceededError("q")}), "1", may_abort=True)
        is False
    )  # type: ignore[arg-type]
    assert _request_rdf(_Client(progress, {"1": AuthError("a")}), "1", may_abort=False) is True  # type: ignore[arg-type]
    with pytest.raises(EntitlementError) as caught:
        _request_rdf(_Client(progress, {"1": EntitlementError("e")}), "1", may_abort=True)  # type: ignore[arg-type]
    assert caught.value.cascade_request is True  # type: ignore[attr-defined]


def _ask(
    progress: _Progress,
    ids: list[str],
    script: dict[str, Any],
    *,
    answered: bool = False,
    cap: int | None = None,
) -> _Client:
    client = _Client(progress, script)
    recorder = SimpleNamespace(progress=progress, run_dir=None, identifiers=[])
    _ask_rdf(client, cast("_Recorder", recorder), ids, cap, answered=answered, held=answered)  # type: ignore[arg-type]
    return client


def test_ask_rdf__cap_quota_and_a_first_refusal__each_stop_the_call(writes: list[str]) -> None:
    ids = [str(i) for i in range(1, 6)]

    capped = _progress()
    assert len(_ask(capped, ids, {}, cap=2).asked) == 2 and capped.stop_reason == "budget"
    quota = _progress()
    assert len(_ask(quota, ids, {"2": QuotaExceededError("q")}).asked) == 2
    assert quota.stop_reason == "quota"
    with pytest.raises(AuthError):
        _ask(_progress(), ids, {"1": AuthError("401")})
    assert len(_ask(_progress(), ids, {"1": AuthError("401")}, answered=True).asked) == 5


def test_ask_rdf__ten_404s_in_a_row_with_nothing_answered__stop_and_are_retracted(
    writes: list[str],
) -> None:
    ids = [str(i) for i in range(1, CONSECUTIVE_NOT_FOUND_LIMIT + 3)]
    progress = _progress()

    with pytest.raises(EntitlementError, match="404"):
        _ask(progress, ids, dict.fromkeys(ids, 404))

    assert len(progress.requests) == CONSECUTIVE_NOT_FOUND_LIMIT
    assert {r.outcomes[0].outcome for r in progress.requests} == {"refused"}
    assert progress.not_found_streak == 0 and "progress" in writes


def test_ask_rdf__a_resumed_streak__continues_the_count(writes: list[str]) -> None:
    ids = [str(i) for i in range(1, 8)]
    progress = _progress(not_found_streak=3)

    with pytest.raises(EntitlementError):
        _ask(progress, ids, dict.fromkeys(ids, 404))

    assert len(progress.requests) == CONSECUTIVE_NOT_FOUND_LIMIT - 3
    assert len(_ask(_progress(), ids, dict.fromkeys(ids, 404) | {"1": 200}).asked) == len(ids)


def _response(status: int, body: bytes = b"") -> httpx.Response:
    return httpx.Response(status, content=body, headers={"X-RateLimit-Remaining": "7"})


def test_recorder__an_rdf_200__is_stored_and_its_streak_reset(writes: list[str]) -> None:
    progress = _progress(not_found_streak=2)
    recorder = _Recorder(Path("run"), progress, secrets=[b"never-in-a-body"])
    recorder.view, recorder.identifiers = "META", ["9000000001"]

    recorder(_response(200, _EMPTY))

    (stored,) = progress.requests
    assert (stored.file, stored.encoding, stored.quota_remaining) == ("response-0000.rdf", "raw", 7)
    assert stored.outcomes[0].outcome == "absent" and progress.not_found_streak == 0
    assert writes == ["response-0000.rdf", "progress"] and progress.responses_seen == 1


def test_recorder__a_404_extends_the_streak__other_statuses_are_counted_not_stored(
    writes: list[str],
) -> None:
    progress = _progress()
    recorder = _Recorder(Path("run"), progress, secrets=[])
    recorder.view, recorder.identifiers = "META", ["1"]

    recorder(_response(404))
    recorder(_response(429))

    assert progress.not_found_streak == 1 and len(progress.requests) == 1
    assert progress.responses_seen == 2
    recorder.view = "STANDARD"
    recorder(_response(404))  # a STANDARD 404 names no record
    assert len(progress.requests) == 1


def test_recorder__a_body_holding_the_key__is_refused_and_not_written(writes: list[str]) -> None:
    from prismabib.capture.openalex import ApiKeyInBodyError

    progress = _progress()
    recorder = _Recorder(Path("run"), progress, secrets=[_KEY.encode()])
    recorder.view, recorder.identifiers = "META", ["9000000001"]

    with pytest.raises(ApiKeyInBodyError):
        recorder(_response(200, _EMPTY + _KEY.encode()))

    assert writes == [] and progress.requests == []


# -- cascade_commands and cascade_rdf --------------------------------------------------------------


def test_check_flags__the_rules_depend_on_the_search_view(monkeypatch: pytest.MonkeyPatch) -> None:
    check = cascade_commands._check_flags  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(cascade_commands, "is_standard", lambda _project: True)
    check(_PROJECT, False, 5)
    with pytest.raises(ValidationError, match="not needed"):
        check(_PROJECT, True, None)
    with pytest.raises(ValidationError, match="at least 1"):
        check(_PROJECT, False, 0)

    monkeypatch.setattr(cascade_commands, "is_standard", lambda _project: False)
    check(_PROJECT, True, 5)
    with pytest.raises(ValidationError, match="explicit --scopus-budget"):
        check(_PROJECT, True, None)
    with pytest.raises(ValidationError, match="only applies with --opt-in"):
        check(_PROJECT, False, 5)


def test_rdf_report__the_latest_answer_of_each_record_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    first = SimpleNamespace(
        response_media_type=RDF_MEDIA_TYPE,
        requests=[_request("1", 404, "refused"), _request("2", 200, "value")],
    )
    second = SimpleNamespace(
        response_media_type=RDF_MEDIA_TYPE, requests=[_request("1", 200, "value")]
    )
    other = SimpleNamespace(
        response_media_type="application/json", requests=[_request("9", 200, "value")]
    )
    monkeypatch.setattr(cascade_commands, "_cascade_manifests", lambda _p: [first, other, second])

    (line,) = cascade_commands._rdf_report(_PROJECT)  # pyright: ignore[reportPrivateUsage]

    assert line == "rdf: value 2, absent 0, not_found 0, refused 0, malformed 0"


def test_run_standard__order__plan_rdf_build_titles_write_back_dois_build(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    seen: list[str] = []
    names = ("capture_rdf_cascade", "build_store", "capture_openalex", "_write_back")
    for name in names:
        monkeypatch.setattr(
            cascade_commands,
            name,
            lambda *a, _n=name, **k: calls.append(_n) or SimpleNamespace(stop_reason="budget"),
        )
    monkeypatch.setattr(cascade_commands, "rdf_targets", lambda _p: ["1", "2"])
    monkeypatch.setattr(cascade_commands, "_targets", lambda _p: [])
    monkeypatch.setattr(cascade_commands, "_openalex_inputs", lambda *a: ([], []))
    monkeypatch.setattr(cascade_commands, "_rdf_report", lambda _p: ["rdf: report"])
    monkeypatch.setattr(cascade_commands, "_field_report", lambda _p: ["fields: report"])

    cascade_commands._run_standard(  # pyright: ignore[reportPrivateUsage]
        _PROJECT, scopus_budget=1, refresh=False, dry_run=False, settings=None, out=seen.append
    )

    assert calls == [
        "capture_rdf_cascade",
        "build_store",
        "capture_openalex",
        "_write_back",
        "capture_openalex",
        "build_store",
    ]
    assert seen[0] == "rdf: 2 Abstract Retrieval requests planned"
    assert seen[1].startswith("rdf: stopped at the request cap") and seen[-2:] == [
        "rdf: report",
        "fields: report",
    ]
    seen.clear()
    calls.clear()
    cascade_commands._run_standard(  # pyright: ignore[reportPrivateUsage]
        _PROJECT, scopus_budget=None, refresh=False, dry_run=True, settings=None, out=seen.append
    )
    assert calls == [] and len(seen) == 2


def test_openalex_inputs__held_ones_are_left_out_unless_refreshed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cascade_commands, "held", lambda _dir: {"10.1/held", ("a title", 2020)})
    targets = [
        cascade_commands._Target("10.1/held", "T", 2020),  # pyright: ignore[reportPrivateUsage]
        cascade_commands._Target("10.1/new", "T", 2020),  # pyright: ignore[reportPrivateUsage]
        cascade_commands._Target(None, "A Title", 2020),  # pyright: ignore[reportPrivateUsage]
        cascade_commands._Target(None, "Fresh Title", 2021),  # pyright: ignore[reportPrivateUsage]
        cascade_commands._Target(None, "No Year", 0),  # pyright: ignore[reportPrivateUsage]
    ]
    project = cast("Project", SimpleNamespace(raw_dir=Path("raw")))

    dois, titles = cascade_commands._openalex_inputs(project, targets, False)  # pyright: ignore[reportPrivateUsage]
    all_dois, all_titles = cascade_commands._openalex_inputs(project, targets, True)  # pyright: ignore[reportPrivateUsage]

    assert dois == ["10.1/new"] and titles == [("Fresh Title", 2021)]
    assert all_dois == ["10.1/held", "10.1/new"]
    assert len(all_titles) == 2


def test_page_eids__strips_the_prefix_skips_placeholders_and_refuses_a_missing_eid() -> None:
    text = '{"eid":"2-s2.0-1"}\n\n{"error":"empty"}\n{"eid":"2-s2.0-2"}\n'

    assert cascade_rdf._page_eids("run/page", text) == ["1", "2"]  # pyright: ignore[reportPrivateUsage]
    with pytest.raises(ValidationError, match="run/page"):
        cascade_rdf._page_eids("run/page", '{"title":"no eid"}\n')  # pyright: ignore[reportPrivateUsage]


def test_rdf_targets__never_asked_first_then_malformed_then_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cascade_rdf, "held_scopus_ids", lambda _p: {"5"})
    monkeypatch.setattr(
        cascade_rdf,
        "rdf_requests",
        lambda _p: [_request("1", 403, "refused"), _request("2", 200, "malformed")],
    )
    monkeypatch.setattr(cascade_rdf, "search_scopus_ids", lambda _p: ["1", "2", "3", "5"])

    assert cascade_rdf.rdf_targets(_PROJECT) == ["3", "2", "1"]
