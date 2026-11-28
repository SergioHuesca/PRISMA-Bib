"""#495: a counting request is STANDARD, has no cursor, is never cached, and is a search refusal."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import respx

from prismabib.config import Settings
from prismabib.errors import AuthError, EntitlementError
from prismabib.sources.cache import HttpCache
from prismabib.sources.ratelimit import RateLimiter
from prismabib.sources.scopus import ScopusClient

pytestmark = pytest.mark.integration

_URL = ScopusClient.SEARCH_ENDPOINT
_QUERY = 'TITLE-ABS-KEY("x")'
_DENIED = {"service-error": {"status": {"statusCode": "AUTHORIZATION_ERROR", "statusText": "no"}}}


def _client(cache: HttpCache | None = None) -> ScopusClient:
    settings = Settings(  # pragma: allowlist secret
        _env_file=None,
        scopus_api_key="test-api-key",  # pragma: allowlist secret
    )
    return ScopusClient(settings, cache=cache, rate_limiter=RateLimiter(rate=1000.0))


def _counted(total: int) -> httpx.Response:
    return httpx.Response(200, json={"search-results": {"opensearch:totalResults": str(total)}})


def test_count_total__asks_standard_with_no_cursor_and_no_facets() -> None:
    with respx.mock:
        route = respx.get(_URL).mock(return_value=_counted(1234))
        assert _client().count_total(_QUERY) == 1234
    params = route.calls.last.request.url.params
    assert params["view"] == "STANDARD"
    assert params["query"] == _QUERY
    assert int(params["count"]) <= 25
    assert "cursor" not in params
    assert "facets" not in params
    assert "start" not in params


def test_count_total__is_not_served_from_a_cache(tmp_path: Path) -> None:
    client = _client(HttpCache(tmp_path / "cache"))
    with respx.mock:
        route = respx.get(_URL).mock(return_value=_counted(7))
        assert client.count_total(_QUERY) == 7
        assert client.count_total(_QUERY) == 7
    assert route.call_count == 2
    assert client.network_requests == 2
    assert not (tmp_path / "cache").exists() or not any((tmp_path / "cache").iterdir())


@pytest.mark.parametrize(
    ("status", "error"), [(401, AuthError), (403, EntitlementError)], ids=["401", "403"]
)
def test_count_total__refused__gives_the_search_message_after_one_standard_request(
    status: int, error: type[Exception]
) -> None:
    with respx.mock:
        route = respx.get(_URL).mock(return_value=httpx.Response(status, json=_DENIED))
        with pytest.raises(error) as raised:
            _client().count_total(_QUERY)
    assert "Search view setting" in str(raised.value)
    assert "entitlement to the STANDARD view" in str(raised.value)
    assert [c.request.url.params["view"] for c in route.calls] == ["STANDARD"]
