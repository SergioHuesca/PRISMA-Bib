"""#503: the RDF cascade of a STANDARD project, at the capture level.

No network: a ``httpx.MockTransport`` plays Abstract Retrieval, serves the #502 fixtures (with
the synthetic EID swapped for the requested one) and counts requests. Test keys are long and
distinctive: the redaction filter is global, and a short key would corrupt later logs.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from prismabib.capture.cascade import _Progress, _seal, capture_rdf_cascade, capture_scopus_cascade
from prismabib.capture.cascade_rdf import rdf_targets
from prismabib.capture.layout import is_sealed
from prismabib.capture.manifest import CascadeRunManifest
from prismabib.capture.openalex import ApiKeyInBodyError
from prismabib.capture.writer import payload_sha256
from prismabib.config import Settings
from prismabib.errors import (
    AuthError,
    ConfigError,
    EntitlementError,
    ValidationError,
)
from prismabib.project import Project
from prismabib.sources.ratelimit import RateLimiter
from tests.store_helpers import make_entry, write_sealed_run

pytestmark = pytest.mark.integration

_KEY = "rdf-cascade-sentinel-key-4f9a1c7e"  # pragma: allowlist secret
_FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "scopus_rdf"
_WITH_DOI = (_FIXTURES / "abstract_meta_doi_one_author_keywords.rdf").read_bytes()
_NO_DOI = (
    _FIXTURES / "abstract_meta_no_doi_two_authors_two_affiliations_keywords.rdf"
).read_bytes()
_NO_FIELDS = (_FIXTURES / "abstract_meta_no_doi_no_author.rdf").read_bytes()
_SYNTHETIC_ID = b"9000000001"
RUN = "20260101T000000Z-aaaaaaaa"
Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture(autouse=True)
def _isolated_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.chdir(tmp_path)
    yield


def _eid_of(request: httpx.Request) -> str:
    return request.url.path.rsplit("/", 1)[-1]


def _as(body: bytes, eid: str) -> bytes:
    return body.replace(_SYNTHETIC_ID, eid.removeprefix("2-s2.0-").encode())


class Fake:
    """Abstract Retrieval stand-in: records every request, answers with ``handler``."""

    def __init__(self, handler: Handler | None = None) -> None:
        self.handler = handler or (
            lambda r: httpx.Response(200, content=_as(_WITH_DOI, _eid_of(r)))
        )
        self.requests: list[httpx.Request] = []
        self.transport = httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.handler(request)


def _project(tmp_path: Path) -> Project:
    return Project.init("std", title="Std", root=tmp_path / "projects", search_view="STANDARD")


def _search_run(project: Project, entries: list[dict[str, Any]], run_id: str = RUN) -> None:
    write_sealed_run(
        project.raw_dir,
        run_id,
        entries,
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        view="STANDARD",
    )


def _entries(*numbers: int) -> list[dict[str, Any]]:
    return [
        make_entry(eid=f"2-s2.0-90000000000{n}", title=f"Study {n}", doi=f"10.1000/s{n}")
        for n in numbers
    ]


def _capture(
    project: Project, fake: Fake, ids: list[str], **kwargs: Any
) -> CascadeRunManifest | None:
    return capture_rdf_cascade(
        project,
        scopus_ids=ids,
        settings=Settings(_env_file=None, scopus_api_key=_KEY),
        transport=fake.transport,
        rate_limiter=RateLimiter(rate=1e6),
        **kwargs,
    )


def _cascade_dir(project: Project) -> Path:
    return project.raw_dir / "scopus-cascade"


# -- targets -------------------------------------------------------------------------------------


def test_rdf_targets__reads_the_raw_search_runs__with_no_store_and_whatever_is_missing(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    bare = make_entry(eid="2-s2.0-900000000003", title="No DOI, no anything")
    placeholder = {"error": "Result set was empty"}
    _search_run(project, [*_entries(1, 2), bare, placeholder])

    assert not project.db_path.exists()
    assert rdf_targets(project) == ["900000000001", "900000000002", "900000000003"]


def test_rdf_targets__ignores_unsealed_and_complete_runs_and_repeated_entries(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    _search_run(project, _entries(1, 1, 2))
    write_sealed_run(
        project.raw_dir,
        "20260102T000000Z-bbbbbbbb",
        _entries(3),
        started_at=datetime(2026, 1, 2, tzinfo=UTC),
        view="COMPLETE",
    )

    assert rdf_targets(project) == ["900000000001", "900000000002"]


def test_rdf_targets__a_record_with_a_held_answer_is_left_out__refused_and_malformed_are_not(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    _search_run(project, _entries(1, 2, 3, 4))
    answers = {
        "900000000001": httpx.Response(200, content=_as(_WITH_DOI, "900000000001")),
        "900000000002": httpx.Response(404),
        "900000000003": httpx.Response(200, content=_as(_NO_FIELDS, "900000000003")),
    }
    fake = Fake(lambda r: answers[_eid_of(r).removeprefix("2-s2.0-")])
    _capture(project, fake, list(answers))

    assert rdf_targets(project) == ["900000000004"]


# -- the run -------------------------------------------------------------------------------------


def test_capture_rdf_cascade__one_request_per_record_by_eid_view_meta_rdf_media_type(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    fake = Fake()

    manifest = _capture(project, fake, ["900000000001", "900000000002"])

    assert manifest is not None
    assert [_eid_of(r) for r in fake.requests] == ["2-s2.0-900000000001", "2-s2.0-900000000002"]
    for request in fake.requests:
        assert request.url.path.startswith("/content/abstract/eid/")
        assert dict(request.url.params) == {"view": "META"}
        assert request.headers["Accept"] == "application/rdf+xml"
    assert (manifest.trigger, manifest.fallback_opt_in, manifest.stop_reason) == (
        "search_view",
        False,
        "complete",
    )
    assert manifest.response_media_type == "application/rdf+xml"
    assert manifest.requests_made == 2


def test_capture_rdf_cascade__each_response_is_stored_unchanged_and_digested(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    body = _as(_NO_DOI, "900000000001")
    manifest = _capture(
        project, Fake(lambda r: httpx.Response(200, content=body)), ["900000000001"]
    )

    assert manifest is not None
    run_dir = _cascade_dir(project) / manifest.run_id
    (request,) = manifest.requests
    stored = (run_dir / request.file).read_bytes()
    assert stored == body
    assert request.encoding == "raw" and request.file.endswith(".rdf")
    assert request.sha256 == hashlib.sha256(body).hexdigest()
    assert manifest.payload_sha256 == payload_sha256(run_dir, manifest.payload_files)
    (outcome,) = request.outcomes
    assert (outcome.identifier, outcome.outcome, outcome.absent_fields) == (
        "900000000001",
        "value",
        [],
    )


def test_capture_rdf_cascade__a_body_with_newlines__is_not_re_encoded(tmp_path: Path) -> None:
    """Fails if the body goes through the JSONL line encoder, which rewrites a multi-line body."""
    project = _project(tmp_path)
    body = _as(_NO_DOI, "900000000001").replace(b"><", b">\n<")

    manifest = _capture(
        project, Fake(lambda r: httpx.Response(200, content=body)), ["900000000001"]
    )

    assert manifest is not None
    stored = (_cascade_dir(project) / manifest.run_id / manifest.requests[0].file).read_bytes()
    assert stored == body


def test_capture_rdf_cascade__wholly_empty_answer__is_absent_with_every_field_listed(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    empty = (
        b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
        b'xmlns:api="http://www.elsevier.com/xml/svapi/rdf/dtd/"><rdf:Description>'
        b"<api:eid>2-s2.0-900000000001</api:eid></rdf:Description></rdf:RDF>"
    )

    manifest = _capture(
        project, Fake(lambda r: httpx.Response(200, content=empty)), ["900000000001"]
    )

    assert manifest is not None
    (outcome,) = manifest.requests[0].outcomes
    assert outcome.outcome == "absent"
    assert outcome.absent_fields == ["authors", "keywords", "subject_areas", "affiliations"]


def test_capture_rdf_cascade__some_fields_missing__is_value_listing_the_absent_ones(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    body = _as(_NO_FIELDS, "900000000001")

    manifest = _capture(
        project, Fake(lambda r: httpx.Response(200, content=body)), ["900000000001"]
    )

    assert manifest is not None
    (outcome,) = manifest.requests[0].outcomes
    assert outcome.outcome == "value"
    assert outcome.absent_fields == ["authors", "keywords", "affiliations"]


def test_capture_rdf_cascade__404__is_stored_as_not_found(tmp_path: Path) -> None:
    project = _project(tmp_path)

    manifest = _capture(project, Fake(lambda r: httpx.Response(404)), ["900000000001"])

    assert manifest is not None
    assert [o.outcome for o in manifest.requests[0].outcomes] == ["not_found"]


def test_capture_rdf_cascade__key_is_in_no_stored_file(tmp_path: Path) -> None:
    project = _project(tmp_path)

    manifest = _capture(project, Fake(), ["900000000001"])

    assert manifest is not None and manifest.api_key_used
    for path in _cascade_dir(project).rglob("*"):
        if path.is_file():
            assert _KEY.encode() not in path.read_bytes(), path


def test_capture_rdf_cascade__a_body_that_echoes_the_key__is_not_written(tmp_path: Path) -> None:
    project = _project(tmp_path)
    body = _as(_WITH_DOI, "900000000001") + f"<!-- {_KEY} -->".encode()

    with pytest.raises(ApiKeyInBodyError):
        _capture(project, Fake(lambda r: httpx.Response(200, content=body)), ["900000000001"])

    (run_dir,) = _cascade_dir(project).iterdir()
    assert not is_sealed(run_dir)
    assert not list(run_dir.glob("*.rdf"))


@pytest.mark.parametrize(("status", "error"), [(401, AuthError), (403, EntitlementError)])
def test_capture_rdf_cascade__refusal__aborts_and_the_run_stays_unsealed(
    tmp_path: Path, status: int, error: type[Exception]
) -> None:
    project = _project(tmp_path)
    fake = Fake(lambda r: httpx.Response(status, json={"service-error": {}}))

    with pytest.raises(error):
        _capture(project, fake, ["900000000001", "900000000002"])

    assert len(fake.requests) == 1
    (run_dir,) = _cascade_dir(project).iterdir()
    assert not is_sealed(run_dir)
    assert (run_dir / "progress.json").is_file()


def test_capture_rdf_cascade__malformed_answer__aborts_unsealed_after_storing_it(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    broken = (_FIXTURES / "synthetic_malformed.rdf").read_bytes()
    fake = Fake(lambda r: httpx.Response(200, content=broken))

    with pytest.raises(ValidationError, match="900000000001"):
        _capture(project, fake, ["900000000001", "900000000002"])

    assert len(fake.requests) == 1
    (run_dir,) = _cascade_dir(project).iterdir()
    assert not is_sealed(run_dir)
    assert (run_dir / "response-0000.rdf").read_bytes() == broken


def test_capture_rdf_cascade__weekly_quota__seals_with_the_work_done(tmp_path: Path) -> None:
    project = _project(tmp_path)
    quota = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "4102444800"}  # year 2100

    def handler(request: httpx.Request) -> httpx.Response:
        if _eid_of(request).endswith("2"):
            return httpx.Response(429, headers=quota)
        return httpx.Response(200, content=_as(_WITH_DOI, _eid_of(request)))

    manifest = _capture(project, Fake(handler), ["900000000001", "900000000002", "900000000003"])

    assert manifest is not None
    assert manifest.stop_reason == "quota"
    assert [r.identifiers for r in manifest.requests] == [["900000000001"]]


def test_capture_rdf_cascade__nothing_to_ask__makes_no_run(tmp_path: Path) -> None:
    project = _project(tmp_path)

    assert _capture(project, Fake(), []) is None
    assert not _cascade_dir(project).exists()


def test_capture_rdf_cascade__not_an_eid__is_refused_before_a_directory(tmp_path: Path) -> None:
    project = _project(tmp_path)

    with pytest.raises(ValidationError):
        _capture(project, Fake(), ["12x"])

    assert not _cascade_dir(project).exists()


def test_capture_rdf_cascade__openalex_only_project__is_refused(tmp_path: Path) -> None:
    project = Project.init(
        "oa", title="OA", root=tmp_path / "projects", source_mode="openalex", actor="tester"
    )

    with pytest.raises(ConfigError, match="scopus_cascade"):
        _capture(project, Fake(), ["900000000001"])


# -- the opt-in rule -----------------------------------------------------------------------------


def test_seal__false_opt_in_with_the_opt_in_trigger__is_refused(tmp_path: Path) -> None:
    project = _project(tmp_path)
    run_dir = _cascade_dir(project) / "20260101T000000Z-cccccccc"
    run_dir.mkdir(parents=True)
    progress = _Progress(fallback_opt_in=False, started_at=datetime.now(UTC))

    with pytest.raises(ValidationError, match="fallback_opt_in"):
        _seal(run_dir, progress, api_key_used=True, criteria_version="1.0.0")


def test_capture_scopus_cascade__opt_in_is_still_required(tmp_path: Path) -> None:
    project = Project.init("c", title="C", root=tmp_path / "projects")

    with pytest.raises(ValidationError, match="fallback_opt_in"):
        capture_scopus_cascade(project, scopus_ids=["1"], fallback_opt_in=False, budget_requests=5)


def test_rdf_targets__a_sealed_run_missing_a_page__is_refused_not_shrunk(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _search_run(project, _entries(1, 2))
    (project.raw_dir / RUN / "page-0000.jsonl").unlink()

    with pytest.raises(ValidationError, match="page-0000"):
        rdf_targets(project)


def test_rdf_targets__an_entry_without_an_eid__is_refused(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _search_run(project, [{"dc:title": "No id"}])

    with pytest.raises(ValidationError, match="no EID"):
        rdf_targets(project)
