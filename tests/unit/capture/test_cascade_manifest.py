"""#503: the cascade manifest's new fields all have defaults, so an old manifest loads unchanged."""

from __future__ import annotations

import json
from typing import Any

import pytest

from prismabib.capture.manifest import CascadeRunManifest, opt_in_accepted

pytestmark = pytest.mark.unit

_MOMENT = "2026-11-02T00:00:00Z"


def _old_manifest() -> dict[str, Any]:
    """A manifest as the model wrote it before #503: none of the new keys."""
    return {
        "run_id": "20261102T000000Z-aaaaaaaa",
        "started_at": _MOMENT,
        "finished_at": _MOMENT,
        "endpoint": "https://api.elsevier.com/content",
        "client_version": "0.1.0",
        "criteria_version": "1.0.0",
        "fallback_opt_in": True,
        "api_key_used": True,
        "budget_requests": 10,
        "requests_made": 1,
        "stop_reason": "complete",
        "requests": [
            {
                "index": 0,
                "file": "response-0000.jsonl",
                "sha256": "0" * 64,
                "encoding": "verbatim",
                "view": "META",
                "identifiers": ["1"],
                "http_status": 200,
                "retrieved_at": _MOMENT,
                "outcomes": [
                    {"identifier": "1", "outcome": "value", "http_status": 200, "affiliations": 1}
                ],
            }
        ],
        "payload_files": ["response-0000.jsonl"],
        "payload_sha256": "1" * 64,
    }


def test_cascade_manifest__written_before_503__loads_with_the_defaults() -> None:
    manifest = CascadeRunManifest.model_validate_json(json.dumps(_old_manifest()))

    assert manifest.trigger == "opt_in"
    assert manifest.response_media_type == "application/json"
    assert manifest.request_cap is None
    assert manifest.requests[0].outcomes[0].absent_fields == []
    assert manifest.budget_requests == 10


def test_cascade_manifest__new_values__round_trip() -> None:
    raw = _old_manifest()
    raw |= {
        "fallback_opt_in": False,
        "budget_requests": 0,
        "trigger": "search_view",
        "response_media_type": "application/rdf+xml",
        "request_cap": 50,
    }
    raw["requests"][0] |= {"encoding": "raw", "file": "response-0000.rdf"}
    raw["requests"][0]["outcomes"][0] |= {"outcome": "malformed", "absent_fields": ["authors"]}

    manifest = CascadeRunManifest.model_validate_json(json.dumps(raw))
    again = CascadeRunManifest.model_validate_json(manifest.model_dump_json())

    assert again == manifest
    assert manifest.requests[0].outcomes[0].outcome == "malformed"


@pytest.mark.parametrize(
    ("opt_in", "trigger", "accepted"),
    [
        (True, "opt_in", True),
        (True, "search_view", True),
        (False, "search_view", True),
        (False, "opt_in", False),
    ],
)
def test_opt_in_accepted__false_flag__only_with_the_search_view_trigger(
    opt_in: bool, trigger: str, accepted: bool
) -> None:
    assert opt_in_accepted(opt_in, trigger) is accepted
