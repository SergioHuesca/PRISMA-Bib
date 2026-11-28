"""#496: one page of a STANDARD search is read by offset, with no cursor, and never from a cache."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import respx

from prismabib.config import Settings
from prismabib.errors import AuthError, EntitlementError, ValidationError
from prismabib.sources.cache import HttpCache
from prismabib.sources.ratelimit import RateLimiter
from prismabib.sources.scopus import ScopusClient

pytestmark = pytest.mark.integration

_URL = ScopusClient.SEARCH_ENDPOINT
_QUERY = '(TITLE-ABS-KEY("x")) AND PUBYEAR = 2020'
_DENIED = {"service-error": {"status": {"statusCode": "AUTHORIZATION_ERROR", "statusText": "no"}}}


def _client(cache: HttpCache | None = None) -> ScopusClient:
    settings = Settings(  # pragma: allowlist secret
        _env_file=None,
        scopus_api_key="test-api-key",  # pragma: allowlist secret
    )
    return ScopusClient(settings, cache=cache, rate_limiter=RateLimiter(rate=1000.0))


def _page(total: int = 40) -> httpx.Response:
    body = {
        "search-results": {"opensearch:totalResults": str(total), "entry": [{"eid": "2-s2.0-1"}]}
    }
    return httpx.Response(200, json=body)


def test_search_page__asks_standard_by_offset_with_no_cursor_and_the_default_order() -> None:
    with respx.mock:
        route = respx.get(_URL).mock(return_value=_page())
        page = _client().search_page(_QUERY, 50, None)
    assert page["search-results"]["entry"] == [{"eid": "2-s2.0-1"}]  # type: ignore[index]
    params = route.calls.last.request.url.params
    assert params["view"] == "STANDARD"
    assert params["query"] == _QUERY
    assert (params["start"], params["count"]) == ("50", "25")
    assert not {"cursor", "sort", "facets"} & set(params)


def test_search_page__a_sort_order_is_sent_as_asked() -> None:
    with respx.mock:
        route = respx.get(_URL).mock(return_value=_page())
        _client().search_page(_QUERY, 0, "+orig-load-date")
    assert route.calls.last.request.url.params["sort"] == "+orig-load-date"


def test_search_page__start_plus_count_above_5000__is_refused_before_any_request() -> None:
    with respx.mock:
        route = respx.get(_URL).mock(return_value=_page())
        with pytest.raises(ValidationError, match="5,000"):
            _client().search_page(_QUERY, 4_980, None)
    assert route.call_count == 0


def test_search_page__is_not_served_from_a_cache(tmp_path: Path) -> None:
    client = _client(HttpCache(tmp_path / "cache"))
    with respx.mock:
        route = respx.get(_URL).mock(return_value=_page())
        client.search_page(_QUERY, 0, None)
        client.search_page(_QUERY, 0, None)
    assert route.call_count == 2
    assert not (tmp_path / "cache").exists() or not any((tmp_path / "cache").iterdir())


@pytest.mark.parametrize(
    ("status", "error"), [(401, AuthError), (403, EntitlementError)], ids=["401", "403"]
)
def test_search_page__refused__gives_the_search_message_after_one_standard_request(
    status: int, error: type[Exception]
) -> None:
    with respx.mock:
        route = respx.get(_URL).mock(return_value=httpx.Response(status, json=_DENIED))
        with pytest.raises(error) as raised:
            _client().search_page(_QUERY, 0, None)
    assert "Search view setting" in str(raised.value)
    assert [c.request.url.params["view"] for c in route.calls] == ["STANDARD"]
