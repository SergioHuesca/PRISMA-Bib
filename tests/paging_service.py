"""A fake STANDARD Scopus search service for #496 and later tickets (synthetic data only).

It serves counts (``count=1``) and offset pages (``start``) of a query from records per year, counts
every request it gets, and can lose records, refuse the key, or leak a secret into a body.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from typing import cast

import httpx
import respx

from tests.paging_helpers import years_in

_DENIED = {"service-error": {"status": {"statusCode": "AUTHORIZATION_ERROR", "statusText": "no"}}}


def eid(year: int, n: int) -> str:
    return f"2-s2.0-{year}{n:05d}"


def entry_of(e: str) -> dict[str, object]:
    """One STANDARD search entry: a title, a date, a first author and two affiliations, no id."""
    year = int(e[7:11]) if e[7:11].isdigit() else 2000
    return {
        "eid": e,
        "dc:title": f"Title {e}",
        "prism:coverDate": f"{year}-06-15",
        "dc:creator": "Tester A.",
        "affiliation": [
            {
                "affilname": f"University of {e}",
                "affiliation-city": "Lima",
                "affiliation-country": "Peru",
            },
            {
                "affilname": "Institute of Tests",
                "affiliation-city": "Quito",
                "affiliation-country": "Ecuador",
            },
        ],
    }


@dataclass
class Request:
    query: str
    start: int | None
    count: int
    sort: str | None
    view: str
    params: Mapping[str, str]


@dataclass
class FakeScopus:
    """Records per year; ``drop`` EIDs are never served; ``status`` refuses every request."""

    per_year: Mapping[int, int]
    drop: Collection[str] = ()
    status: int | None = None
    lose: Mapping[str | None, Collection[str]] = field(default_factory=dict)  # per sort order
    repeat: Mapping[str | None, Collection[str]] = field(default_factory=dict)  # served twice
    leak: str | None = None
    before_first_page: Callable[[], None] | None = None
    on_page: Callable[[Request], None] | None = None  # after each page request is recorded
    refuse_after_pages: int | None = None  # `status` applies only once this many pages were asked
    page_total_shift: int = 0  # added to the total a page reports (a count stays true)
    extra: Collection[str] = ()  # served after the real records, never counted in a total
    no_eid: Collection[str] = ()  # served without their `eid`
    lies: Mapping[str, int] = field(default_factory=dict)  # a count request's total, per query
    respond: Callable[[int], httpx.Response | None] | None = None  # by 1-based request number
    requests: list[Request] = field(default_factory=list)
    bodies: list[bytes] = field(default_factory=list)  # every page body, as sent

    def eids(self, query: str) -> list[str]:
        first, last = years_in(query)
        return [
            eid(y, n)
            for y, k in sorted(self.per_year.items())
            if first <= y <= last
            for n in range(k)
        ]

    @property
    def pages(self) -> list[Request]:
        return [r for r in self.requests if r.start is not None]

    def install(self, url: str) -> respx.Route:
        """Mount on the active ``respx.mock`` (call inside it, or the route leaks)."""
        return respx.get(url).mock(side_effect=self._answer)

    def _refused(self) -> bool:
        return self.status is not None and (
            self.refuse_after_pages is None or len(self.pages) > self.refuse_after_pages
        )

    def _answer(self, request: httpx.Request) -> httpx.Response:
        p = request.url.params
        start = int(p["start"]) if "start" in p else None
        if start is not None and not self.pages and self.before_first_page is not None:
            self.before_first_page()
        self.requests.append(
            Request(p["query"], start, int(p["count"]), p.get("sort"), p["view"], dict(p))
        )
        if start is not None and self.on_page is not None:
            self.on_page(self.requests[-1])
        if self.respond is not None and (scripted := self.respond(len(self.requests))):
            return scripted
        if self._refused():
            return httpx.Response(cast("int", self.status), json=_DENIED)
        found = self.eids(p["query"])
        sort = p.get("sort")
        gone, twice = {*self.drop, *self.lose.get(sort, ())}, self.repeat.get(sort, ())
        served = [x for e in found if e not in gone for x in [e] * (2 if e in twice else 1)]
        served += list(self.extra) if found else []
        window = served[start : start + int(p["count"])] if start is not None else []
        entries: list[dict[str, object]] = [entry_of(e) for e in window]
        for entry in entries:
            if entry["eid"] in self.no_eid:
                del entry["eid"]
        if self.leak is not None and entries:
            entries[0]["dc:title"] = self.leak
        if not found:
            entries = [{"@_fa": "true", "error": "Result set was empty"}]
        shift = self.page_total_shift if start is not None else 0
        total = len(found) + shift if start is not None else self.lies.get(p["query"], len(found))
        body = {
            "search-results": {
                "opensearch:totalResults": str(total),
                "opensearch:startIndex": str(start or 0),
                "opensearch:itemsPerPage": str(len(entries)),
                "entry": entries,
            }
        }
        response = httpx.Response(200, json=body)
        if start is not None:
            self.bodies.append(response.content)
        return response
