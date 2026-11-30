"""#505: the request cap, the weekly quota and resume of the RDF cascade, at the capture level.

Every test counts the requests the fake service saw, per call. No network. Fixtures are the
#502 ones; the keys come from ``test_cascade_rdf`` (long and distinctive).
"""

from __future__ import annotations

import shutil
from pathlib import Path

import httpx
import pytest

from prismabib.capture.cascade_rdf import rdf_targets
from prismabib.capture.layout import is_sealed
from prismabib.capture.manifest import CascadeRunManifest
from prismabib.errors import AuthError, ValidationError
from prismabib.project import Project
from tests.integration.capture.test_cascade_rdf import (
    _FIXTURES,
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

pytestmark = pytest.mark.integration

_BROKEN = (_FIXTURES / "synthetic_malformed.rdf").read_bytes()
_QUOTA = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "4102444800"}  # year 2100
_IDS = [f"90000000000{n}" for n in range(1, 6)]


def _eids(fake: Fake) -> list[str]:
    return [_eid_of(r).removeprefix("2-s2.0-") for r in fake.requests]


def _run_dirs(project: Project) -> list[Path]:
    return sorted(_cascade_dir(project).iterdir())


def _manifest(run_dir: Path) -> CascadeRunManifest:
    return CascadeRunManifest.model_validate_json((run_dir / "manifest.json").read_text("utf-8"))


def _searched(tmp_path: Path) -> Project:
    project = _project(tmp_path)
    _search_run(project, _entries(1, 2, 3, 4, 5))
    return project


# -- the cap -------------------------------------------------------------------------------------


def test_cap__stops_the_call_and_seals_the_work_done(tmp_path: Path) -> None:
    project = _searched(tmp_path)
    fake = Fake()

    manifest = _capture(project, fake, _IDS, request_cap=2)

    assert manifest is not None
    assert _eids(fake) == _IDS[:2]
    assert (manifest.stop_reason, manifest.request_cap, manifest.requests_made) == ("budget", 2, 2)
    assert is_sealed(_cascade_dir(project) / manifest.run_id)
    assert rdf_targets(project) == _IDS[2:]


def test_cap__a_cap_the_call_never_reaches__seals_complete(tmp_path: Path) -> None:
    project = _searched(tmp_path)

    manifest = _capture(project, Fake(), _IDS[:2], request_cap=2)

    assert manifest is not None
    assert (manifest.stop_reason, manifest.request_cap) == ("complete", 2)


def test_cap__counts_every_response_retries_included(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("tenacity.nap.time.sleep", lambda _s: None)
    project = _searched(tmp_path)
    attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] <= 2:
            return httpx.Response(503)
        return httpx.Response(200, content=_as(_WITH_DOI, _eid_of(request)))

    fake = Fake(handler)
    manifest = _capture(project, fake, _IDS, request_cap=2)

    assert manifest is not None
    assert len(fake.requests) == 3  # two retried 503s and the answer: overshoot of 1
    assert (manifest.stop_reason, manifest.requests_made) == ("budget", 3)
    assert [r.identifiers for r in manifest.requests] == [[_IDS[0]]]


def test_cap__each_call_counts_only_its_own_requests(tmp_path: Path) -> None:
    project = _searched(tmp_path)
    seen: list[list[str]] = []
    for _ in range(3):
        fake = Fake()
        manifest = _capture(project, fake, rdf_targets(project), request_cap=2)
        assert manifest is not None
        seen.append(_eids(fake))

    assert seen == [_IDS[0:2], _IDS[2:4], _IDS[4:5]]
    assert len(_run_dirs(project)) == 3
    assert all(is_sealed(d) for d in _run_dirs(project))
    assert rdf_targets(project) == []


def test_quota__seals_and_the_next_call_starts_a_new_run_for_the_rest(tmp_path: Path) -> None:
    project = _searched(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        if _eid_of(request).endswith("3"):
            return httpx.Response(429, headers=_QUOTA)
        return httpx.Response(200, content=_as(_WITH_DOI, _eid_of(request)))

    first = Fake(handler)
    sealed = _capture(project, first, _IDS)
    assert sealed is not None and sealed.stop_reason == "quota"

    second = Fake()
    _capture(project, second, rdf_targets(project))

    assert _eids(first) == _IDS[:3]
    assert _eids(second) == _IDS[2:]
    assert len(_run_dirs(project)) == 2


def test_cap__below_one__is_refused_before_a_directory(tmp_path: Path) -> None:
    project = _searched(tmp_path)

    with pytest.raises(ValidationError, match="at least 1"):
        _capture(project, Fake(), _IDS, request_cap=0)

    assert not _cascade_dir(project).exists()


# -- resume --------------------------------------------------------------------------------------


def _interrupted(project: Project, upto: int) -> Fake:
    """A call that answers ``upto`` records and then is interrupted before the next one."""

    def handler(request: httpx.Request) -> httpx.Response:
        if len(fake.requests) > upto:
            raise KeyboardInterrupt
        return httpx.Response(200, content=_as(_WITH_DOI, _eid_of(request)))

    fake = Fake(handler)
    with pytest.raises(KeyboardInterrupt):
        _capture(project, fake, _IDS)
    return fake


def test_resume__an_interrupted_run_is_continued_not_restarted(tmp_path: Path) -> None:
    project = _searched(tmp_path)
    _interrupted(project, upto=2)
    (unsealed,) = _run_dirs(project)
    assert not is_sealed(unsealed)
    assert rdf_targets(project) == _IDS[2:]

    second = Fake()
    manifest = _capture(project, second, rdf_targets(project), request_cap=10)

    assert _eids(second) == _IDS[2:]
    assert _run_dirs(project) == [unsealed]
    assert manifest is not None and manifest.run_id == unsealed.name
    assert [r.identifiers[0] for r in manifest.requests] == _IDS
    assert [r.file for r in manifest.requests] == [f"response-000{n}.rdf" for n in range(5)]
    assert manifest.requests_made == 5  # all calls that wrote to the run
    assert manifest.request_cap == 10  # the cap of the sealing call
    assert (unsealed / "progress.json").exists() is False


def test_resume__the_cap_counts_the_current_call_only(tmp_path: Path) -> None:
    project = _searched(tmp_path)
    _interrupted(project, upto=2)

    second = Fake()
    manifest = _capture(project, second, rdf_targets(project), request_cap=1)

    assert _eids(second) == [_IDS[2]]
    assert manifest is not None and manifest.stop_reason == "budget"
    assert manifest.requests_made == 3


def test_resume__a_run_with_nothing_left_to_ask_is_sealed(tmp_path: Path) -> None:
    project = _searched(tmp_path)
    _interrupted(project, upto=2)

    fake = Fake()
    manifest = _capture(project, fake, [])

    assert fake.requests == []
    assert manifest is not None and manifest.requests_made == 2
    assert is_sealed(_run_dirs(project)[0])


def test_resume__a_run_stopped_by_a_refusal_abort_is_resumed_and_asks_the_record_again(
    tmp_path: Path,
) -> None:
    project = _searched(tmp_path)
    with pytest.raises(AuthError):
        _capture(project, Fake(lambda r: httpx.Response(401, json={})), _IDS)
    (unsealed,) = _run_dirs(project)
    assert rdf_targets(project) == [*_IDS[1:], _IDS[0]]  # a refusal is not an answer: asked last

    second = Fake()
    manifest = _capture(project, second, rdf_targets(project))

    assert _eids(second) == [*_IDS[1:], _IDS[0]]
    assert _run_dirs(project) == [unsealed]
    assert manifest is not None
    outcomes = [o.outcome for r in manifest.requests for o in r.outcomes]
    assert outcomes == ["refused", *["value"] * 5]
    assert [r.identifiers[0] for r in manifest.requests][-1] == _IDS[0]


def test_resume__a_malformed_answer_is_asked_again_in_the_resumed_run_after_the_new_records(
    tmp_path: Path,
) -> None:
    project = _searched(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        if len(first.requests) > 1:
            raise KeyboardInterrupt
        return httpx.Response(200, content=_BROKEN)

    first = Fake(handler)
    with pytest.raises(KeyboardInterrupt):
        _capture(project, first, _IDS)
    (unsealed,) = _run_dirs(project)

    second = Fake()
    manifest = _capture(project, second, rdf_targets(project))

    assert _eids(second) == [*_IDS[1:], _IDS[0]]
    assert manifest is not None and manifest.run_id == unsealed.name


def test_resume__only_the_newest_unsealed_run_is_resumed(tmp_path: Path) -> None:
    project = _searched(tmp_path)
    _interrupted(project, upto=1)
    (older,) = _run_dirs(project)
    newer = older.with_name("29990101T000000Z-ffffffff")
    shutil.copytree(older, newer)
    (older / "progress.json").rename(older / "keep.json")  # the older one is no longer resumable

    manifest = _capture(project, Fake(), rdf_targets(project))

    assert manifest is not None and manifest.run_id == newer.name
    assert not (older / "manifest.json").exists()


def test_resume__a_sealed_run_is_never_reopened(tmp_path: Path) -> None:
    project = _searched(tmp_path)
    first = _capture(project, Fake(), _IDS[:2])
    assert first is not None

    second = _capture(project, Fake(), _IDS[2:])

    assert second is not None and second.run_id != first.run_id
    assert len(_manifest(_cascade_dir(project) / first.run_id).requests) == 2
