"""Review of #490: the 404 streak of an RDF run is not an answer. Pure logic, no files."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from prismabib.capture.cascade import _answered_before, _Progress
from prismabib.capture.manifest import CascadeIdentifierOutcome, CascadeRequest

pytestmark = pytest.mark.unit


def _request(outcome: str, status: int = 200) -> CascadeRequest:
    return CascadeRequest(
        index=0,
        file="response-0000.rdf",
        sha256="0" * 64,
        encoding="raw",
        view="META",
        identifiers=["1"],
        http_status=status,
        retrieved_at=datetime(2026, 1, 1, tzinfo=UTC),
        outcomes=[
            CascadeIdentifierOutcome(identifier="1", outcome=outcome, http_status=status)  # type: ignore[arg-type]
        ],
    )


def _progress(*requests: CascadeRequest, streak: int = 0) -> _Progress:
    return _Progress(
        fallback_opt_in=False,
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        requests=list(requests),
        not_found_streak=streak,
    )


def test_answered_before__404s_of_an_open_streak__are_not_an_answer() -> None:
    not_found = _request("not_found", 404)

    assert not _answered_before([], _progress(not_found, not_found, streak=2))


def test_answered_before__404s_broken_by_a_value__stay_held() -> None:
    not_found = _request("not_found", 404)

    assert _answered_before([], _progress(not_found, _request("value"), not_found, streak=1))
    assert _answered_before([], _progress(not_found, _request("absent"), streak=0))


def test_answered_before__a_sealed_run_answer__counts() -> None:
    assert _answered_before([_request("value")], _progress())
    assert not _answered_before([_request("refused", 403)], _progress())


def test_answered_before__a_sealed_run_of_only_404s__is_not_an_answer() -> None:
    not_found = _request("not_found", 404)

    assert not _answered_before([not_found, not_found], _progress())
    assert _answered_before([not_found, _request("absent")], _progress())
