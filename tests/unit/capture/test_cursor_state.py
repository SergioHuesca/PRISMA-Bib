"""Review of #490: the cursor sidecar's STANDARD lists are typed models; COMPLETE files still load."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from prismabib.capture.paging import PassResult
from prismabib.capture.search_standard import _pass_entry, _pass_json
from prismabib.capture.writer import NoEidPage, PassEntry, RefusedRequest, _CursorState

pytestmark = pytest.mark.unit

_COMPLETE = {
    "query": "Q",
    "view": "COMPLETE",
    "endpoint": "https://api.elsevier.com/content/search/scopus",
    "started_at": "2026-01-01T00:00:00Z",
    "payload_files": ["page-0000.jsonl"],
    "next_cursor": "AoE=",
}


def test_cursor_state__a_complete_file_without_standard_keys__loads_with_defaults() -> None:
    state = _CursorState.model_validate_json(json.dumps(_COMPLETE))

    assert (state.pass_log, state.refused, state.no_eid, state.pages) == ([], [], [], [])
    assert state.next_cursor == "AoE="


@pytest.mark.parametrize(
    "field", ["pass_log", "refused", "no_eid"], ids=["pass_log", "refused", "no_eid"]
)
def test_cursor_state__a_malformed_standard_entry__is_refused(field: str) -> None:
    with pytest.raises(ValidationError):
        _CursorState.model_validate({**_COMPLETE, field: [{"unexpected": 1}]})


def test_cursor_state__typed_entries__round_trip() -> None:
    state = _CursorState.model_validate(
        {
            **_COMPLETE,
            "pass_log": [_pass_entry(0, PassResult(1, None, 30, 25, 25)).model_dump()],
            "refused": [
                {"query": "q", "start": 0, "sort": None, "error": "AuthError", "message": "no"}
            ],
            "no_eid": [{"query": "q", "start": 25, "entries": 3}],
        }
    )

    assert state.pass_log == [
        PassEntry(
            part=0, pass_number=1, sort=None, entries_read=30, new=25, repeated=5, distinct=25
        )
    ]
    assert state.refused == [RefusedRequest(query="q", start=0, error="AuthError", message="no")]
    assert state.no_eid == [NoEidPage(query="q", start=25, entries=3)]


def test_pass_json__the_paging_record_keeps_its_key_names() -> None:
    entry = _pass_entry(2, PassResult(3, "+orig-load-date", 40, 10, 99))

    assert _pass_json(entry) == {
        "part": 2,
        "pass": 3,
        "sort": "+orig-load-date",
        "entries_read": 40,
        "new": 10,
        "repeated": 30,
        "distinct": 99,
    }
