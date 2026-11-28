"""#503: ``ScopusClient.abstract_meta_rdf`` asks for RDF/XML, by EID, view META, without a cache."""

from __future__ import annotations

import httpx
import pytest
import respx

from prismabib.config import Settings
from prismabib.errors import AuthError, EntitlementError, ValidationError
from prismabib.sources.ratelimit import RateLimiter
from prismabib.sources.scopus import ScopusClient

pytestmark = pytest.mark.unit

_EID = "2-s2.0-9000000001"
_URL = ScopusClient.ABSTRACT_ENDPOINT_TEMPLATE.format(scopus_id=_EID)
_KEY = "rdf-client-test-key-0123456789"  # pragma: allowlist secret


def _client() -> ScopusClient:
    settings = Settings(_env_file=None, scopus_api_key=_KEY)
    return ScopusClient(settings, rate_limiter=RateLimiter(rate=1000.0))


def test_abstract_meta_rdf__request__is_rdf_meta_by_eid_and_the_body_comes_back_unchanged() -> None:
    body = b"<rdf:RDF>\n  <x/>\n</rdf:RDF>"
    with respx.mock:
        route = respx.get(_URL).mock(return_value=httpx.Response(200, content=body))
        got = _client().abstract_meta_rdf(_EID)

    request = route.calls.last.request
    assert got == body
    assert request.headers["Accept"] == "application/rdf+xml"
    assert dict(request.url.params) == {"view": "META"}


def test_abstract_meta_rdf__json_requests__still_ask_for_json() -> None:
    with respx.mock:
        route = respx.get(_URL).mock(
            return_value=httpx.Response(200, json={"abstracts-retrieval-response": {}})
        )
        _client().abstract_meta(_EID)

    assert route.calls.last.request.headers["Accept"] == "application/json"


def test_abstract_meta_rdf__404__is_none() -> None:
    with respx.mock:
        respx.get(_URL).mock(return_value=httpx.Response(404))
        assert _client().abstract_meta_rdf(_EID) is None


@pytest.mark.parametrize(("status", "error"), [(401, AuthError), (403, EntitlementError)])
def test_abstract_meta_rdf__refusal__raises_the_library_error(
    status: int, error: type[Exception]
) -> None:
    with respx.mock:
        respx.get(_URL).mock(return_value=httpx.Response(status, json={}))
        with pytest.raises(error):
            _client().abstract_meta_rdf(_EID)


def test_abstract_meta_rdf__not_an_eid__is_refused_before_any_request() -> None:
    with respx.mock:
        route = respx.get(_URL).mock(return_value=httpx.Response(200, content=b"x"))
        with pytest.raises(ValidationError):
            _client().abstract_meta_rdf("SCOPUS_ID:9000000001")

    assert route.call_count == 0
