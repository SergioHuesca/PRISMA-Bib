"""#501: the words the GUI uses for a STANDARD search (size check, beyond-size mark, errors, states)."""

from __future__ import annotations

import pytest

from prismabib.capture.search_cap import SearchStoppedError
from prismabib.capture.search_standard import IncompleteSearchError, RunDiscardedError
from prismabib.gui import capture_layer as cl
from prismabib.gui import size_check_model as model
from prismabib.gui.service import ErrorClass, translate
from prismabib.sizecheck import ScopusSizeCheck

pytestmark = pytest.mark.unit

_FOUND = ScopusSizeCheck(record_count=4_200, quota_cost=168, weekly_remaining=20_000)


def test_scopus_lines__standard__says_the_figure_leaves_out_counting_and_repeat_passes() -> None:
    text = "\n".join(model.scopus_lines(_FOUND, standard=True))

    assert "counting requests" in text and "repeat passes" in text


def test_scopus_lines__complete__is_unchanged() -> None:
    lines = model.scopus_lines(_FOUND)

    assert lines == [
        "Records: 4,200",
        "Quota cost: 168 requests",
        "Remaining weekly allowance: 20000",
    ]


def test_scopus_lines__standard_over_the_quota__says_at_least() -> None:
    short = ScopusSizeCheck(record_count=4_200, quota_cost=168, weekly_remaining=100)

    assert "needs at least 168" in "\n".join(model.scopus_lines(short, standard=True))
    assert "needs 168" in "\n".join(model.scopus_lines(short))


@pytest.mark.parametrize(("total", "marked"), [(6_602, False), (6_603, True), (None, False)])
def test_beyond_text__marks_only_a_total_above_the_measured_size(
    total: int | None, marked: bool
) -> None:
    assert ("beyond the measured size of 6,602" in model.beyond_text(total)) is marked


@pytest.mark.parametrize(
    "exc",
    [
        IncompleteSearchError("Missing records by part -- 2020: 2 of 60. search again."),
        RunDiscardedError("A total changed. The run is marked discarded."),
        SearchStoppedError("Counting is unfinished, so no page was read."),
    ],
)
def test_translate__a_search_stop__shows_the_library_message_and_no_input_advice(
    exc: Exception,
) -> None:
    message = translate(exc)

    assert message.sentence == str(exc)
    assert message.next_step == ""


def test_translate__a_search_stop__keeps_its_class() -> None:
    assert translate(SearchStoppedError("x")).error_class is ErrorClass.QUOTA
    assert translate(IncompleteSearchError("x")).error_class is ErrorClass.INPUT


def test_standard_state_text__no_state_claims_pages_were_fetched_when_none_may_be() -> None:
    texts = cl.standard_state_text()

    assert "pages already fetched" not in texts[cl.CaptureState.QUOTA_WAIT]
    assert "pages already fetched" not in texts[cl.CaptureState.NETWORK_STOPPED]
    assert texts[cl.CaptureState.UNSEALED] == cl.STATE_TEXT[cl.CaptureState.UNSEALED]
