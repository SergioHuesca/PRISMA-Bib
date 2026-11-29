"""#506: refused, missing and malformed RDF answers, at the capture level.

Every test counts the requests the fake service saw. No network; the fixtures are the #502
ones. A held answer is ``value``, ``absent`` or ``not_found``.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from prismabib.capture.cascade import capture_scopus_cascade
from prismabib.capture.cascade_rdf import held_scopus_ids, rdf_targets
from prismabib.capture.layout import is_sealed
from prismabib.capture.manifest import CascadeRunManifest
from prismabib.config import Settings
from prismabib.errors import AuthError, EntitlementError
from prismabib.project import Project
from prismabib.sources.ratelimit import RateLimiter
from tests.integration.capture.test_cascade_rdf import (
    _FIXTURES,
    _KEY,
    _WITH_DOI,
    Fake,
    _as,
    _capture,
    _cascade_dir,
    _eid_of,
    _entries,
    _project,
    _search_run,
)
from tests.integration.capture.test_cascade_rdf_cap_resume import _eids

pytestmark = pytest.mark.integration

_BROKEN = (_FIXTURES / "synthetic_malformed.rdf").read_bytes()
_DOCTYPE = (_FIXTURES / "synthetic_doctype.rdf").read_bytes()
_IDS = [f"90000000000{n}" for n in range(1, 13)]


def _searched(tmp_path: Path) -> Project:
    project = _project(tmp_path)
    _search_run(project, _entries(*range(1, 13)))
    return project


def _answer(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, content=_as(_WITH_DOI, _eid_of(request)))


def _answering(status_of: dict[str, int | bytes]) -> Fake:
    """Answers each id as ``status_of`` says (a body for 200, a status otherwise), else a value."""

    def handler(request: httpx.Request) -> httpx.Response:
        what = status_of.get(_eid_of(request).removeprefix("2-s2.0-"))
        if isinstance(what, bytes):
            return httpx.Response(200, content=what)
        return httpx.Response(what) if what else _answer(request)

    return Fake(handler)


def _outcomes(manifest: CascadeRunManifest) -> list[tuple[str, str, int]]:
    return [(r.identifiers[0], r.outcomes[0].outcome, r.http_status) for r in manifest.requests]


def _holding_an_answer(project: Project) -> None:
    """A sealed RDF run that holds one value, for the first record."""
    assert _capture(project, Fake(), _IDS[:1]) is not None


# -- 401 and 403 ---------------------------------------------------------------------------------


@pytest.mark.parametrize(("status", "error"), [(401, AuthError), (403, EntitlementError)])
def test_refusal__first_request_with_nothing_held__aborts_after_one_request_unsealed(
    tmp_path: Path, status: int, error: type[Exception]
) -> None:
    project = _searched(tmp_path)
    fake = _answering(dict.fromkeys(_IDS, status))

    with pytest.raises(error):
        _capture(project, fake, _IDS[1:])

    assert len(fake.requests) == 1
    (run_dir,) = _cascade_dir(project).iterdir()
    assert not is_sealed(run_dir)
    assert held_scopus_ids(project) == set()
    assert rdf_targets(project)[-1] == _IDS[1]  # refused: asked last


@pytest.mark.parametrize("status", [401, 403])
def test_refusal__first_request_with_a_sealed_answer_held__is_recorded_and_the_run_goes_on(
    tmp_path: Path, status: int
) -> None:
    project = _searched(tmp_path)
    _holding_an_answer(project)
    fake = _answering({_IDS[1]: status})

    manifest = _capture(project, fake, rdf_targets(project))

    assert manifest is not None
    assert len(fake.requests) == 11
    assert _outcomes(manifest)[0] == (_IDS[1], "refused", status)
    assert manifest.stop_reason == "complete"
    assert _IDS[1] not in held_scopus_ids(project)


def test_refusal__first_request_with_a_resumable_answer_held__goes_on(tmp_path: Path) -> None:
    project = _searched(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        if len(first.requests) > 1:
            raise KeyboardInterrupt
        return _answer(request)

    first = Fake(handler)
    with pytest.raises(KeyboardInterrupt):
        _capture(project, first, _IDS)
    second = _answering({_IDS[1]: 403})

    manifest = _capture(project, second, rdf_targets(project))

    assert manifest is not None
    assert len(second.requests) == 11


def test_refusal__a_later_one_in_the_call__never_stops_it(tmp_path: Path) -> None:
    project = _searched(tmp_path)
    fake = _answering({_IDS[1]: 403, _IDS[2]: 401})

    manifest = _capture(project, fake, _IDS)

    assert manifest is not None
    assert len(fake.requests) == 12
    assert [o for _, o, _ in _outcomes(manifest)].count("refused") == 2


def test_refusal__a_later_one_never_erases_an_earlier_held_answer(tmp_path: Path) -> None:
    project = _searched(tmp_path)
    _holding_an_answer(project)

    manifest = _capture(project, _answering({_IDS[0]: 403}), _IDS[:2])

    assert manifest is not None
    assert _outcomes(manifest)[0] == (_IDS[0], "refused", 403)
    assert _IDS[0] in held_scopus_ids(project)
    assert _IDS[0] not in rdf_targets(project)


def test_refusal__an_embargoed_first_record__is_not_the_first_of_the_next_call(
    tmp_path: Path,
) -> None:
    project = _searched(tmp_path)
    with pytest.raises(EntitlementError):
        _capture(project, _answering({_IDS[0]: 403}), rdf_targets(project))

    second = Fake()
    _capture(project, second, rdf_targets(project))

    assert _eids(second)[0] == _IDS[1]
    assert _eids(second)[-1] == _IDS[0]


# -- 404 -----------------------------------------------------------------------------------------


def test_not_found__a_single_404__is_recorded_and_the_run_goes_on(tmp_path: Path) -> None:
    project = _searched(tmp_path)
    fake = _answering({_IDS[1]: 404})

    manifest = _capture(project, fake, _IDS)

    assert manifest is not None and len(fake.requests) == 12
    assert _outcomes(manifest)[1] == (_IDS[1], "not_found", 404)
    assert _IDS[1] in held_scopus_ids(project)


def test_not_found_stop__ten_404s_in_a_row_with_nothing_answered__stops_the_call(
    tmp_path: Path,
) -> None:
    project = _searched(tmp_path)
    fake = _answering(dict.fromkeys(_IDS, 404))

    with pytest.raises(EntitlementError, match="404"):
        _capture(project, fake, _IDS)

    assert len(fake.requests) == 10
    (run_dir,) = _cascade_dir(project).iterdir()
    assert not is_sealed(run_dir)
    assert held_scopus_ids(project) == set()  # not answered, not held
    assert rdf_targets(project) == _IDS[10:] + _IDS[:10]  # all asked again, the two unasked first


def test_not_found_stop__its_records_are_asked_after_the_never_asked_and_malformed(
    tmp_path: Path,
) -> None:
    project = _searched(tmp_path)
    with pytest.raises(EntitlementError):
        _capture(project, _answering(dict.fromkeys(_IDS, 404)), _IDS[:10])

    assert rdf_targets(project) == _IDS[10:] + _IDS[:10]


def test_not_found_stop__the_resumed_run_seals_without_holding_those_404s(tmp_path: Path) -> None:
    project = _searched(tmp_path)
    with pytest.raises(EntitlementError):
        _capture(project, _answering(dict.fromkeys(_IDS, 404)), _IDS[:10])

    manifest = _capture(project, Fake(), rdf_targets(project))

    assert manifest is not None and manifest.stop_reason == "complete"
    assert held_scopus_ids(project) == set(_IDS)  # now answered by the later requests


@pytest.mark.parametrize("held", ["sealed", "earlier_in_the_call"])
def test_not_found_stop__does_not_apply_once_a_record_is_answered(
    tmp_path: Path, held: str
) -> None:
    project = _searched(tmp_path)
    ids = _IDS
    if held == "sealed":
        _holding_an_answer(project)
        ids = _IDS[1:]
    fake = _answering(dict.fromkeys(_IDS[1:], 404))

    manifest = _capture(project, fake, ids)

    assert manifest is not None and manifest.stop_reason == "complete"
    assert len(fake.requests) == len(ids)
    assert {o for _, o, _ in _outcomes(manifest)} >= {"not_found"}


def test_not_found_stop__a_run_of_404s_broken_by_another_answer__does_not_count(
    tmp_path: Path,
) -> None:
    project = _searched(tmp_path)
    fake = _answering({**dict.fromkeys(_IDS[:9], 404), _IDS[9]: 403, _IDS[10]: 404, _IDS[11]: 404})

    manifest = _capture(project, fake, _IDS)

    assert manifest is not None
    assert len(fake.requests) == 12


def test_weekly_quota__seals_and_stops(tmp_path: Path) -> None:
    project = _searched(tmp_path)
    quota = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "4102444800"}
    fake = Fake(
        lambda r: httpx.Response(429, headers=quota) if _eid_of(r).endswith("3") else _answer(r)
    )

    manifest = _capture(project, fake, _IDS)

    assert manifest is not None and manifest.stop_reason == "quota"
    assert len(fake.requests) == 3


# -- malformed -----------------------------------------------------------------------------------


@pytest.mark.parametrize("body", [_BROKEN, _DOCTYPE], ids=["broken", "doctype"])
def test_malformed__is_recorded_not_held_and_the_build_goes_on(tmp_path: Path, body: bytes) -> None:
    project = _searched(tmp_path)
    fake = _answering({_IDS[1]: body})

    manifest = _capture(project, fake, _IDS[:4])

    assert manifest is not None and manifest.stop_reason == "complete"
    assert len(fake.requests) == 4
    assert _outcomes(manifest)[1] == (_IDS[1], "malformed", 200)
    assert held_scopus_ids(project) == {_IDS[0], _IDS[2], _IDS[3]}


# -- order ---------------------------------------------------------------------------------------


def test_order__never_asked_then_malformed_then_refused(tmp_path: Path) -> None:
    project = _searched(tmp_path)
    _holding_an_answer(project)
    fake = _answering({_IDS[1]: 403, _IDS[2]: _BROKEN, _IDS[3]: 403, _IDS[4]: _BROKEN})
    assert _capture(project, fake, _IDS[1:5]) is not None

    assert rdf_targets(project) == [*_IDS[5:], _IDS[2], _IDS[4], _IDS[1], _IDS[3]]


def test_order__the_latest_answer_decides_the_class(tmp_path: Path) -> None:
    project = _searched(tmp_path)
    _holding_an_answer(project)

    def interrupted(request: httpx.Request) -> httpx.Response:
        if len(first.requests) > 2:
            raise KeyboardInterrupt
        return _answering({_IDS[1]: 403, _IDS[2]: _BROKEN}).handler(request)

    first = Fake(interrupted)
    with pytest.raises(KeyboardInterrupt):
        _capture(project, first, _IDS[1:])
    # the same run resumes, so the order of its answers is the order asked
    assert _capture(project, _answering({_IDS[1]: _BROKEN, _IDS[2]: 403}), _IDS[1:3])

    assert rdf_targets(project) == [*_IDS[3:], _IDS[1], _IDS[2]]


def test_order__refused_and_malformed_are_asked_again_when_the_run_resumes(tmp_path: Path) -> None:
    project = _searched(tmp_path)
    _holding_an_answer(project)

    def handler(request: httpx.Request) -> httpx.Response:
        if len(first.requests) > 3:
            raise KeyboardInterrupt
        return {_IDS[1]: httpx.Response(403), _IDS[2]: httpx.Response(200, content=_BROKEN)}.get(
            _eid_of(request).removeprefix("2-s2.0-"), _answer(request)
        )

    first = Fake(handler)
    with pytest.raises(KeyboardInterrupt):
        _capture(project, first, rdf_targets(project))
    (unsealed,) = (d for d in _cascade_dir(project).iterdir() if not is_sealed(d))

    assert rdf_targets(project)[-2:] == [_IDS[2], _IDS[1]]
    second = Fake()
    manifest = _capture(project, second, rdf_targets(project))

    assert manifest is not None and manifest.run_id == unsealed.name
    assert _eids(second)[-2:] == [_IDS[2], _IDS[1]]


# -- COMPLETE ------------------------------------------------------------------------------------


def test_complete_cascade__ten_404s_in_a_row__still_asks_every_record(tmp_path: Path) -> None:
    project = Project.init("c", title="C", root=tmp_path / "projects")
    fake = Fake(lambda r: httpx.Response(404))
    ids = [str(n) for n in range(1, 13)]

    manifest = capture_scopus_cascade(
        project,
        scopus_ids=ids,
        fallback_opt_in=True,
        budget_requests=50,
        settings=Settings(_env_file=None, scopus_api_key=_KEY),
        transport=fake.transport,
        rate_limiter=RateLimiter(rate=1e6),
    )

    assert manifest is not None and manifest.stop_reason == "complete"
    assert len(fake.requests) == 12
