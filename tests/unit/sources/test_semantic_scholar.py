"""Semantic Scholar classification tables are pinned (ADR 0050)."""

from __future__ import annotations

import pytest

from prismabib.sources import semantic_scholar as s2

pytestmark = pytest.mark.unit


def test_s2_map_sha256__matches_recomputed_tables() -> None:
    assert s2.compute_s2_map_sha256() == s2.S2_MAP_SHA256


def test_s2_tables__review_wins_over_journal_article() -> None:
    assert s2.PUBLICATION_TYPE_PRECEDENCE == ("Review", "Conference", "JournalArticle")
    assert s2.PUBLICATION_TYPE_TO_DOC_TYPE["Review"] == "review"


def test_s2_tables__every_doc_type_has_a_venue_type() -> None:
    doc_types = {*s2.PUBLICATION_TYPE_TO_DOC_TYPE.values(), s2.ARXIV_DOC_TYPE}
    assert doc_types == set(s2.DOC_TYPE_TO_VENUE_TYPE)
    assert s2.DOC_TYPE_TO_VENUE_TYPE["preprint"] == "other"
