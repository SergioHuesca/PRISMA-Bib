"""#508: what the screening warnings of a STANDARD project count, at each seam."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from prismabib.capture.manifest import CascadeIdentifierOutcome, CascadeRequest
from prismabib.screening.standard_warnings import unprocessed


def _request(*outcomes: tuple[str, str]) -> CascadeRequest:
    return CascadeRequest(
        index=1,
        file="1.rdf",
        sha256="0" * 64,
        encoding="raw",
        view="META",
        identifiers=[i for i, _ in outcomes],
        http_status=200,
        retrieved_at=datetime(2026, 1, 1, tzinfo=UTC),
        outcomes=[
            CascadeIdentifierOutcome(identifier=i, outcome=o, http_status=200)  # type: ignore[arg-type]
            for i, o in outcomes
        ],
    )


@pytest.mark.parametrize("outcome", ["value", "absent", "not_found"])
def test_unprocessed__a_sealed_answer_other_than_refused_or_malformed__is_processed(
    outcome: str,
) -> None:
    assert unprocessed(["1"], [_request(("1", outcome))]) == []


@pytest.mark.parametrize("outcome", ["refused", "malformed"])
def test_unprocessed__refused_or_malformed__is_not_processed(outcome: str) -> None:
    assert unprocessed(["1"], [_request(("1", outcome))]) == ["1"]


def test_unprocessed__a_record_never_asked__is_not_processed() -> None:
    assert unprocessed(["1", "2"], [_request(("1", "value"))]) == ["2"]


def test_unprocessed__an_answer_for_a_record_outside_the_targets__counts_for_nothing() -> None:
    assert unprocessed(["1"], [_request(("9", "value"))]) == ["1"]
