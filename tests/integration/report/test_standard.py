"""#504: the count of records an RDF cascade completed, read from the sealed manifests."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest

from prismabib.errors import StoreError
from prismabib.report.standard import rdf_completed
from tests.store_helpers import write_sealed_rdf_run

pytestmark = pytest.mark.integration

_ANSWER = (
    b"<rdf:RDF xmlns:rdf='http://www.w3.org/1999/02/22-rdf-syntax-ns#' "
    b"xmlns:api='http://www.elsevier.com/xml/svapi/rdf/dtd/' "
    b"xmlns:prism='http://prismstandard.org/namespaces/basic/2.0/'>"
    b"<rdf:Description><api:eid>2-s2.0-8</api:eid><prism:keyword>Term</prism:keyword>"
    b"</rdf:Description></rdf:RDF>"
)


def _connection(*ids: str) -> duckdb.DuckDBPyConnection:
    connection = duckdb.connect(":memory:")
    connection.execute("CREATE TABLE records (record_id TEXT)")
    connection.executemany("INSERT INTO records VALUES (?)", [(f"scopus:2-s2.0-{i}",) for i in ids])
    return connection


def _project(raw: Path) -> Any:
    return SimpleNamespace(raw_dir=raw)


def test_rdf_completed__no_cascade_directory__is_zero(tmp_path: Path) -> None:
    assert rdf_completed(_project(tmp_path), _connection("1")) == 0


def test_rdf_completed__unsealed_run__is_not_read(tmp_path: Path) -> None:
    """Fails if a directory without a manifest, left by an interrupted run, is counted."""
    (tmp_path / "scopus-cascade" / "20260101T000000Z-aaaaaaaa").mkdir(parents=True)

    assert rdf_completed(_project(tmp_path), _connection("1")) == 0


def test_rdf_completed__unreadable_manifest__is_refused_naming_the_run(tmp_path: Path) -> None:
    run = tmp_path / "scopus-cascade" / "20260101T000000Z-aaaaaaaa"
    run.mkdir(parents=True)
    (run / "manifest.json").write_text("{", encoding="utf-8")

    with pytest.raises(StoreError, match="20260101T000000Z-aaaaaaaa"):
        rdf_completed(_project(tmp_path), _connection("1"))


def test_rdf_completed__answer_for_a_record_the_store_lacks__is_not_counted(
    tmp_path: Path,
) -> None:
    """Fails if the count is of answers received and not of records in the store."""
    write_sealed_rdf_run(tmp_path, "20260101T000000Z-aaaaaaaa", [("9", 404, b"")])
    write_sealed_rdf_run(tmp_path, "20260102T000000Z-bbbbbbbb", [("8", 200, _ANSWER)])

    assert rdf_completed(_project(tmp_path), _connection("9")) == 0
    assert rdf_completed(_project(tmp_path), _connection("8", "9")) == 1
