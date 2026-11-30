"""#494: a refused search names the Search view setting; the other requests keep their text."""

from __future__ import annotations

import httpx
import pytest
import respx

from prismabib.config import Settings
from prismabib.errors import AuthError, EntitlementError
from prismabib.sources.ratelimit import RateLimiter
from prismabib.sources.scopus import ScopusClient

_URL = ScopusClient.SEARCH_ENDPOINT
_QUERY = 'TITLE-ABS-KEY("x")'
_DENIED = {"service-error": {"status": {"statusCode": "AUTHORIZATION_ERROR", "statusText": "no"}}}


def _client() -> ScopusClient:
    settings = Settings(  # pragma: allowlist secret
        _env_file=None,
        scopus_api_key="test-api-key",  # pragma: allowlist secret
    )
    return ScopusClient(settings, rate_limiter=RateLimiter(rate=1000.0))


@pytest.mark.integration
def test_search__403__names_the_search_view_setting_and_the_entitlement() -> None:
    with respx.mock:
        route = respx.get(_URL).mock(return_value=httpx.Response(403, json=_DENIED))
        with pytest.raises(EntitlementError) as raised:
            list(_client().search(_QUERY, view="COMPLETE"))

    text = str(raised.value)
    assert "Search view" in text
    assert "entitlement to the COMPLETE view" in text
    assert "STANDARD omits" not in text
    assert "institutional token" in text  # the remedy stays
    assert [c.request.url.params["view"] for c in route.calls] == ["COMPLETE"]


@pytest.mark.integration
def test_search__401__names_the_search_view_setting_and_keeps_the_key_checks() -> None:
    with respx.mock:
        route = respx.get(_URL).mock(return_value=httpx.Response(401))
        with pytest.raises(AuthError) as raised:
            list(_client().search(_QUERY, view="COMPLETE"))

    text = str(raised.value)
    assert "Search view" in text
    assert "entitlement to the COMPLETE view" in text
    assert "SCOPUS_INSTTOKEN" in text
    assert route.call_count == 1


@pytest.mark.integration
def test_other_requests__401_and_403__keep_their_current_messages() -> None:
    client = _client()
    with respx.mock:
        respx.get(_URL).mock(return_value=httpx.Response(403, json=_DENIED))
        with pytest.raises(EntitlementError) as raised:
            client.search_standard_by_dois(["10.1/x"])
        with pytest.raises(EntitlementError) as probed:
            client.probe_size(_QUERY)
    for error in (raised.value, probed.value):
        assert "Search view" not in str(error)
        assert "STANDARD omits" in str(error)
