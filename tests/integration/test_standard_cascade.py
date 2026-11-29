"""#503: the real CLI ``search``, ``cascade`` and ``build`` of a STANDARD project.

Three counting fake services at the HTTP boundary: Scopus Search (paged), Abstract Retrieval
(serves the #502 RDF fixtures with the requested EID swapped in) and OpenAlex. Everything is
synthetic. The keys are long and distinctive: the redaction filter is global.
"""

from __future__ import annotations

import re
from pathlib import Path

import httpx
import pytest
import respx
from typer.testing import CliRunner

from prismabib.capture.layout import is_sealed
from prismabib.capture.manifest import CascadeRunManifest
from prismabib.cli import app
from prismabib.project import Project
from prismabib.sources.ratelimit import RateLimiter
from prismabib.sources.scopus import ScopusClient
from tests.paging_service import FakeScopus, eid

pytestmark = pytest.mark.integration

runner = CliRunner()
_SCOPUS_KEY = "std-cascade-scopus-key-7c41e9d2"  # pragma: allowlist secret
_OPENALEX_KEY = "std-cascade-openalex-key-5b8f03a6"  # pragma: allowlist secret
_YEARS = {2019: 3, 2020: 2}  # 5 records, none with a DOI
_RDF = (
    Path(__file__).resolve().parents[1]
    / "fixtures"
    / "scopus_rdf"
    / "abstract_meta_no_doi_two_authors_two_affiliations_keywords.rdf"
).read_bytes()
_ABSTRACT = re.compile(r"https://api\.elsevier\.com/content/abstract/eid/(?P<eid>[^?]+)")


class Services:
    """Abstract Retrieval and OpenAlex fakes; ``events`` is the order of every request."""

    def __init__(self, rdf_status: int = 200, openalex_status: int = 200) -> None:
        self.rdf_status = rdf_status
        self.openalex_status = openalex_status
        self.events: list[str] = []
        self.rdf: list[httpx.Request] = []
        self.openalex: list[httpx.Request] = []

    def _abstract(self, request: httpx.Request, eid: str) -> httpx.Response:
        self.rdf.append(request)
        self.events.append("rdf")
        if self.rdf_status != 200:
            return httpx.Response(self.rdf_status, json={"service-error": {}})
        bare = eid.removeprefix("2-s2.0-").encode()
        return httpx.Response(200, content=_RDF.replace(b"9000000001", bare))

    def _openalex(self, request: httpx.Request) -> httpx.Response:
        self.openalex.append(request)
        self.events.append("openalex")
        if self.openalex_status != 200:
            return httpx.Response(self.openalex_status, json={})
        return httpx.Response(200, json={"results": []})

    def install(self) -> None:
        """Mount both routes on the active ``respx.mock``."""
        respx.get(url__regex=_ABSTRACT).mock(side_effect=self._abstract)
        respx.get("https://api.openalex.org/works").mock(side_effect=self._openalex)


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SCOPUS_API_KEY", _SCOPUS_KEY)
    monkeypatch.setenv("OPENALEX_API_KEY", _OPENALEX_KEY)
    monkeypatch.delenv("SCOPUS_INSTTOKEN", raising=False)
    fast = lambda *a, **k: RateLimiter(rate=10_000.0)  # noqa: E731
    monkeypatch.setattr("prismabib.capture.search_standard.RateLimiter", fast)
    monkeypatch.setattr("prismabib.sources.scopus.RateLimiter", fast)


def _project(tmp_path: Path) -> Project:
    project = Project.init(
        "demo",
        title="Demo",
        root=tmp_path,
        source_mode="scopus+openalex",
        actor="tester",
        search_view="STANDARD",
    )
    toml = project.root / "project.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8").replace("terms = []", 'terms = ["carbon"]', 1),
        encoding="utf-8",
    )
    return project


def _cli(tmp_path: Path, *args: str) -> tuple[int, str]:
    result = runner.invoke(app, [args[0], "demo", "--root", str(tmp_path), *args[1:]])
    return result.exit_code, result.output


def _searched(tmp_path: Path) -> Project:
    project = _project(tmp_path)
    with respx.mock:
        FakeScopus(_YEARS).install(ScopusClient.SEARCH_ENDPOINT)
        code, out = _cli(tmp_path, "search")
    assert code == 0, out
    return project


def _cascade(tmp_path: Path, services: Services, *args: str) -> tuple[int, str]:
    with respx.mock:
        services.install()
        return _cli(tmp_path, "cascade", *args)


def _runs(project: Project) -> list[Path]:
    base = project.raw_dir / "scopus-cascade"
    return sorted(p for p in base.iterdir()) if base.is_dir() else []


def _eids() -> list[str]:
    return [eid(y, n) for y, k in sorted(_YEARS.items()) for n in range(k)]


def test_cascade__search_cascade_build__one_rdf_request_per_record_and_a_sealed_run(
    tmp_path: Path,
) -> None:
    project = _searched(tmp_path)
    services = Services()

    code, out = _cascade(tmp_path, services)

    assert code == 0, out
    assert sorted(r.url.path.rsplit("/", 1)[-1] for r in services.rdf) == sorted(_eids())
    for request in services.rdf:
        assert dict(request.url.params) == {"view": "META"}
        assert request.headers["Accept"] == "application/rdf+xml"
        assert "query" not in request.url.params
    (run_dir,) = _runs(project)
    assert is_sealed(run_dir)
    built, built_out = _cli(tmp_path, "build")
    assert built == 0, built_out


def test_cascade__the_plan_is_printed_before_any_request__and_openalex_runs_after_the_rdf_step(
    tmp_path: Path,
) -> None:
    _searched(tmp_path)
    services = Services()

    code, out = _cascade(tmp_path, services)

    assert code == 0, out
    assert out.index("5 Abstract Retrieval requests planned") < out.index("run_started")
    first_rdf = services.events.index("rdf")
    assert "openalex" in services.events
    assert services.events.index("openalex") > len(_eids()) - 1 + first_rdf
    assert services.events[: len(_eids())] == ["rdf"] * len(_eids())
    # The records have no DOI, so OpenAlex is asked by title and year (the existing lookup).
    assert any("search" in r.url.params for r in services.openalex)


def test_cascade__dry_run__prints_the_count_and_sends_and_writes_nothing(tmp_path: Path) -> None:
    project = _searched(tmp_path)
    services = Services()
    before = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))

    code, out = _cascade(tmp_path, services, "--dry-run")

    assert code == 0, out
    assert "5 Abstract Retrieval requests planned" in out
    assert services.events == []
    assert sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*")) == before
    assert _runs(project) == []


def test_cascade__second_call__asks_the_held_records_again_never(tmp_path: Path) -> None:
    project = _searched(tmp_path)
    first = Services()
    _cascade(tmp_path, first)

    second = Services()
    code, out = _cascade(tmp_path, second)

    assert code == 0, out
    assert "0 Abstract Retrieval requests planned" in out
    assert second.rdf == []
    assert len(_runs(project)) == 1


def test_cascade__refresh__stays_openalex_only(tmp_path: Path) -> None:
    _searched(tmp_path)
    _cascade(tmp_path, Services())

    again = Services()
    code, out = _cascade(tmp_path, again, "--refresh")

    assert code == 0, out
    assert again.rdf == [] and again.openalex != []


def test_cascade__openalex_fails__the_sealed_rdf_run_is_kept(tmp_path: Path) -> None:
    project = _searched(tmp_path)
    services = Services(openalex_status=401)

    code, _ = _cascade(tmp_path, services)

    assert code != 0
    (run_dir,) = _runs(project)
    assert is_sealed(run_dir)


def test_cascade__first_rdf_refusal__aborts_and_leaves_the_run_unsealed(tmp_path: Path) -> None:
    project = _searched(tmp_path)
    services = Services(rdf_status=403)

    code, _ = _cascade(tmp_path, services)

    assert code != 0
    assert len(services.rdf) == 1 and services.openalex == []
    (run_dir,) = _runs(project)
    assert not is_sealed(run_dir)


def test_cascade__opt_in__is_refused_as_not_needed_before_any_request(tmp_path: Path) -> None:
    project = _searched(tmp_path)
    services = Services()

    code, out = _cascade(tmp_path, services, "--opt-in", "--scopus-budget", "10")

    assert code != 0
    assert "not needed" in out
    assert services.events == [] and _runs(project) == []


def test_cascade__the_keys_are_in_no_stored_file_and_no_output(tmp_path: Path) -> None:
    project = _searched(tmp_path)
    _cascade(tmp_path, Services())
    _, out = _cli(tmp_path, "build")

    for path in project.root.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            assert _SCOPUS_KEY.encode() not in data and _OPENALEX_KEY.encode() not in data, path
    assert _SCOPUS_KEY not in out and _OPENALEX_KEY not in out


def test_cascade__scopus_budget__caps_the_rdf_requests_of_the_call_without_opt_in(
    tmp_path: Path,
) -> None:
    project = _searched(tmp_path)
    capped = Services()

    code, out = _cascade(tmp_path, capped, "--scopus-budget", "2")

    assert code == 0, out
    assert "rdf: 5 Abstract Retrieval requests planned" in out
    assert "request cap" in out
    assert len(capped.rdf) == 2
    (run_dir,) = _runs(project)
    manifest = CascadeRunManifest.model_validate_json(
        (run_dir / "manifest.json").read_text("utf-8")
    )
    assert (manifest.stop_reason, manifest.request_cap, manifest.requests_made) == ("budget", 2, 2)


def test_cascade__after_a_capped_call__the_plan_leaves_out_the_held_and_a_new_run_asks_the_rest(
    tmp_path: Path,
) -> None:
    project = _searched(tmp_path)
    _cascade(tmp_path, Services(), "--scopus-budget", "2")

    _, plan = _cascade(tmp_path, Services(), "--dry-run")
    rest = Services()
    code, out = _cascade(tmp_path, rest)

    assert "rdf: 3 Abstract Retrieval requests planned" in plan
    assert code == 0, out
    assert len(rest.rdf) == 3
    asked = {m["eid"] for r in rest.rdf if (m := _ABSTRACT.match(str(r.url)))}
    assert len(asked) == 3 and len(_runs(project)) == 2


def test_cascade__a_run_stopped_by_a_refusal__is_resumed_by_the_next_call(tmp_path: Path) -> None:
    project = _searched(tmp_path)
    _cascade(tmp_path, Services(rdf_status=403))
    (aborted,) = _runs(project)

    resumed = Services()
    code, out = _cascade(tmp_path, resumed)

    assert code == 0, out
    assert len(resumed.rdf) == 5
    assert _runs(project) == [aborted] and is_sealed(aborted)


def test_cascade__scopus_budget_below_one__is_refused_before_any_request(tmp_path: Path) -> None:
    project = _searched(tmp_path)
    services = Services()

    code, out = _cascade(tmp_path, services, "--scopus-budget", "0")

    assert code != 0 and "at least 1" in out
    assert services.events == [] and _runs(project) == []
