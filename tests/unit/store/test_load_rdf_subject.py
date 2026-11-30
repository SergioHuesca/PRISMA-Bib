"""Unit tests for the subject-area answers of an RDF cascade run (#507, #490 Decision 27)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from prismabib.capture.manifest import CascadeIdentifierOutcome, CascadeRequest
from prismabib.store.load import _note_subject_answer, _rdf_subject_answer

_FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "scopus_rdf"
_BODY = (_FIXTURES / "abstract_meta_no_doi_two_authors_two_affiliations_keywords.rdf").read_bytes()
_NONE = frozenset[str]()
_ASJC_1300 = frozenset({"1300"})


def _request(outcome: str, status: int) -> CascadeRequest:
    return CascadeRequest(
        index=0,
        file="response-0000.rdf",
        sha256="0" * 64,
        encoding="raw",
        view="META",
        identifiers=["9000000001"],
        http_status=status,
        retrieved_at=datetime(2026, 11, 2, tzinfo=UTC),
        outcomes=[
            CascadeIdentifierOutcome.model_validate(
                {"identifier": "9000000001", "outcome": outcome, "http_status": status}
            )
        ],
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("outcome", "status", "expected"),
    [
        ("refused", 403, ("not_entitled", _NONE)),
        ("refused", 401, ("not_entitled", _NONE)),
        ("not_found", 404, ("not_found", _NONE)),
        ("refused", 404, None),  # a 404 retracted by the 404 stop: not answered
        ("malformed", 200, None),
        ("value", 200, ("assigned", _ASJC_1300)),
    ],
)
def test__rdf_subject_answer__each_outcome__maps_to_its_coverage(
    outcome: str, status: int, expected: tuple[str, frozenset[str]] | None
) -> None:
    """Fails if a retracted 404 or a malformed answer is covered, or a refusal is not."""
    assert _rdf_subject_answer(_request(outcome, status), _BODY) == expected


@pytest.mark.unit
def test__rdf_subject_answer__value_without_a_subject__is_none_assigned() -> None:
    """Fails if an answer that holds no ASJC code is reported as assigned or as no row."""
    body = _BODY.replace(
        b'<dc:subject rdf:resource="http://data.elsevier.com/vocabulary/ASJC/1300" />', b""
    )

    assert _rdf_subject_answer(_request("value", 200), body) == ("none_assigned", _NONE)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("held", "new", "kept"),
    [
        (("assigned", _ASJC_1300), ("not_entitled", _NONE), ("assigned", _ASJC_1300)),
        (("none_assigned", _NONE), ("not_found", _NONE), ("none_assigned", _NONE)),
        (("not_entitled", _NONE), ("assigned", _ASJC_1300), ("assigned", _ASJC_1300)),
        (("assigned", _ASJC_1300), ("none_assigned", _NONE), ("none_assigned", _NONE)),
        (("not_found", _NONE), ("not_entitled", _NONE), ("not_entitled", _NONE)),
    ],
)
def test__note_subject_answer__a_refusal__never_replaces_a_success(
    held: tuple[str, frozenset[str]],
    new: tuple[str, frozenset[str]],
    kept: tuple[str, frozenset[str]],
) -> None:
    """Fails if the second answer for a record in one run erases a successful first answer."""
    observed = {"r": held}

    _note_subject_answer(observed, "r", new)

    assert observed == {"r": kept}


@pytest.mark.unit
def test__note_subject_answer__first_answer__is_kept() -> None:
    """Fails if a record's first answer in a run is dropped."""
    observed: dict[str, tuple[str, frozenset[str]]] = {}

    _note_subject_answer(observed, "r", ("not_found", _NONE))

    assert observed == {"r": ("not_found", _NONE)}
