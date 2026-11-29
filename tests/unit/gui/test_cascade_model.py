"""#509: the cascade step's texts and progress, without widgets or disk."""

from __future__ import annotations

import pytest

from prismabib.capture.progress import CascadeProgress
from prismabib.errors import EntitlementError
from prismabib.gui.cascade_model import (
    progress_percent,
    progress_text,
    result_word,
    summary_sentences,
)
from prismabib.gui.service import translate


def test_progress_text__a_cascade_progress__counts_requests() -> None:
    assert progress_text(CascadeProgress(2, 7)) == "Request 2 of 7."


@pytest.mark.parametrize(("line", "shown"), [("a report line", "a report line"), (None, "")])
def test_progress_text__anything_else__is_shown_as_it_is(line: object, shown: str) -> None:
    assert progress_text(line) == shown


@pytest.mark.parametrize(
    ("progress", "percent"),
    [
        (CascadeProgress(1, 4), 25),
        (CascadeProgress(4, 4), 100),
        (CascadeProgress(0, 0), -1),
        ("a report line", -1),
        (None, -1),
    ],
)
def test_progress_percent__is_a_share_or_indeterminate(progress: object, percent: int) -> None:
    assert progress_percent(progress) == percent


@pytest.mark.parametrize(
    ("outcome", "word"),
    [
        ("value", "answered"),
        ("absent", "answered"),
        ("not_found", "answered"),
        ("refused", "refused"),
        ("malformed", "malformed"),
    ],
)
def test_result_word__maps_every_outcome_to_one_of_three(outcome: str, word: str) -> None:
    assert result_word(outcome) == word


def test_summary_sentences__one_per_record_in_id_order() -> None:
    answers = {"2": "refused", "1": "value", "3": "malformed"}

    assert summary_sentences(answers) == [
        "Scopus record 1: answered.",
        "Scopus record 2: refused.",
        "Scopus record 3: malformed.",
    ]


def test_translate__a_flagged_refusal__adds_the_librarys_message_and_an_unflagged_one_does_not() -> (
    None
):
    flagged = EntitlementError("Scopus refused record 1 with a long distinctive reason.")
    flagged.cascade_request = True  # type: ignore[attr-defined]

    assert str(flagged) in translate(flagged).sentence
    assert str(flagged) not in translate(EntitlementError(str(flagged))).sentence
