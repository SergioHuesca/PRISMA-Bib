"""#507: `enrich` refuses in a STANDARD project, names `cascade` and sends nothing.

A STANDARD project reads its subject areas from the RDF cascade, so the Abstract Retrieval run
that `enrich` makes has no place in it. COMPLETE behaviour is pinned by `test_enrich.py`.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import respx
from typer.testing import CliRunner

from prismabib.capture.enrich import capture_abstracts
from prismabib.cli import app
from prismabib.errors import ConfigError
from prismabib.project import Project
from prismabib.sources.scopus import ScopusClient

pytestmark = pytest.mark.integration

#: A distinctive key: it must appear in no message and no file.
_KEY = "enrich-standard-key-7f3a9c1e5b2d4a68"
_ANY_ABSTRACT = {"url__startswith": ScopusClient.ABSTRACT_URL_PREFIX}


@pytest.fixture
def standard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Project:
    monkeypatch.setenv("SCOPUS_API_KEY", _KEY)
    return Project.init("std", title="Std", root=tmp_path, search_view="STANDARD")


def test_capture_abstracts__standard_project__refuses_naming_cascade_and_sends_nothing(
    standard: Project,
) -> None:
    """Fails while `enrich` runs in a STANDARD project (a request goes out, a run is written)."""
    with respx.mock(assert_all_called=False) as router:
        route = router.get(**_ANY_ABSTRACT).mock(return_value=httpx.Response(200, json={}))
        with pytest.raises(ConfigError, match="prismabib cascade") as caught:
            capture_abstracts(standard, record_ids=["scopus:2-s2.0-9000000001"])

    assert route.call_count == 0
    assert "STANDARD" in str(caught.value)
    assert _KEY not in str(caught.value)
    assert not (standard.raw_dir / "abstracts").exists()


def test_enrich__standard_project_from_the_cli__exits_non_zero_naming_cascade(
    standard: Project,
) -> None:
    """Fails if the command line does not surface the refusal as a sentence and a failure."""
    result = CliRunner().invoke(app, ["enrich", standard.slug, "--root", str(standard.root.parent)])

    assert result.exit_code != 0
    assert "prismabib cascade" in result.output


def test_enrich__help__describes_both_views() -> None:
    """Fails while the help still says view=COMPLETE is the only call `search` makes."""
    result = CliRunner().invoke(app, ["enrich", "--help"])

    flattened = " ".join(result.output.split())
    assert "only call" not in flattened
    assert "STANDARD" in flattened
    assert "cascade" in flattened
