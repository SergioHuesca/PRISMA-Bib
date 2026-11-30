"""Review of #490: the raw-page digest check, as pure logic over a reader (no files)."""

from __future__ import annotations

import hashlib

import pytest

from prismabib.capture.search_standard import check_raw_pages
from prismabib.errors import StoreError

pytestmark = pytest.mark.unit

_BYTES = {"raw-00-pass1-00000.json": b'{"a":1}', "raw-00-pass1-00025.json": b'{"b":2}'}


def _listed() -> list[dict[str, str]]:
    return [{"file": f, "sha256": hashlib.sha256(b).hexdigest()} for f, b in _BYTES.items()]


def test_check_raw_pages__bytes_equal_to_the_digests__pass() -> None:
    check_raw_pages("run-1", _listed(), _BYTES.__getitem__)


def test_check_raw_pages__an_altered_page__names_the_run_and_the_file() -> None:
    altered = {**_BYTES, "raw-00-pass1-00025.json": b'{"b":3}'}

    with pytest.raises(StoreError, match=r"run run-1.*raw-00-pass1-00025\.json.*altered"):
        check_raw_pages("run-1", _listed(), altered.__getitem__)


def test_check_raw_pages__a_page_that_cannot_be_read__names_the_run_and_the_file() -> None:
    def gone(name: str) -> bytes:
        raise FileNotFoundError(name)

    with pytest.raises(StoreError, match=r"run run-1.*raw-00-pass1-00000\.json"):
        check_raw_pages("run-1", _listed(), gone)
