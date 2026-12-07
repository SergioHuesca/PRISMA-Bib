"""Reason code meanings in ``criteria.yaml`` and the code-number reason keys (#529)."""

from __future__ import annotations

from typing import Any

import pytest
import yaml
from pydantic import ValidationError as PydanticValidationError

from prismabib.project import Criteria, ManualScreeningCriteria
from prismabib.screening import ui
from prismabib.stage import PrismaStage

#: The shape of a real review's title/abstract list: E7 is a full-text code.
ABSTRACT = ["E1", "E2", "E3", "E4", "E5", "E6", {"E8": "Not in English."}, "E9"]
FULLTEXT = ["E1", "E2", "E3", "E4", "E5", "E6", {"E7": "No full text."}, "E8", "E9"]


def _criteria(abstract: list[Any], fulltext: list[Any] | None = None) -> Criteria:
    return Criteria.model_validate(
        {
            "version": "1.0.0",
            "temporal": {"year_start": 2000, "year_end": 2030},
            "subject_areas": [],
            "doc_types": {"include": [], "conference_whitelist": []},
            "languages": [],
            "manual_abstract": {"exclude_reason_codes": abstract},
            "manual_fulltext": {"exclude_reason_codes": fulltext or []},
        }
    )


def _block(items: list[Any]) -> ManualScreeningCriteria:
    return ManualScreeningCriteria.model_validate({"exclude_reason_codes": items})


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize(
    ("items", "codes", "meanings"),
    [
        (["E1", "E2"], ["E1", "E2"], {}),
        (
            [{"E1": "Off topic."}, {"E2": "A review."}],
            ["E1", "E2"],
            {"E1": "Off topic.", "E2": "A review."},
        ),
        (["E1", {"E2": "A review, not a study."}], ["E1", "E2"], {"E2": "A review, not a study."}),
    ],
    ids=["plain", "labelled", "mixed"],
)
def test_manual_criteria__plain_labelled_and_mixed_items__split_codes_from_meanings(
    items: list[Any], codes: list[str], meanings: dict[str, str]
) -> None:
    """Callers keep reading a list of code strings; meanings sit beside it."""
    block = _block(items)

    assert block.exclude_reason_codes == codes
    assert block.reason_meanings == meanings


@pytest.mark.unit
@pytest.mark.parametrize(
    ("item", "message"),
    [
        ({"E1": "a", "E2": "b"}, "one code"),
        ({}, "one code"),
        ({"E8": False}, "quote a code or meaning"),
        ({8: "Not in English."}, "quote a code or meaning"),
        ({"E8": None}, "quote a code or meaning"),
        ({"E8": "  "}, "blank"),
        ({" ": "Off topic."}, "blank"),
        ({"E8": "two\nlines"}, "new line"),
        ({"E 8": "x"}, "':', ',' or a space"),
        ({"E8,E9": "x"}, "':', ',' or a space"),
    ],
    ids=[
        "two-keys",
        "no-key",
        "bool-meaning",
        "int-code",
        "null-meaning",
        "blank-meaning",
        "blank-code",
        "newline",
        "space-in-code",
        "comma-in-code",
    ],
)
def test_manual_criteria__malformed_labelled_item__is_refused_naming_it(
    item: dict[Any, Any], message: str
) -> None:
    """A typo must not silently drop a code or its meaning."""
    with pytest.raises(PydanticValidationError, match=message) as caught:
        _block(["E1", item])

    assert "item 2" in str(caught.value)


@pytest.mark.unit
def test_manual_criteria__same_code_with_two_meanings__is_refused() -> None:
    with pytest.raises(PydanticValidationError, match="two different meanings"):
        _block([{"E1": "Off topic."}, {"E1": "Not a study."}])


@pytest.mark.unit
def test_manual_criteria__reason_meanings_key__is_refused_as_unknown() -> None:
    """Meanings are written inline only; a second place to write them would drift."""
    with pytest.raises(PydanticValidationError, match="reason_meanings"):
        ManualScreeningCriteria.model_validate(
            {"exclude_reason_codes": ["E1"], "reason_meanings": {"E1": "x"}}
        )


@pytest.mark.unit
def test_manual_criteria__plain_items__are_validated_as_before() -> None:
    """Old criteria versions replay from git, so plain items keep today's rules.

    A blank plain code loaded before this change, and a version a decision was
    logged under must still load.
    """
    assert _block(["", "E1", "E1"]).exclude_reason_codes == ["", "E1", "E1"]


@pytest.mark.unit
def test_criteria__dump_then_validate__keeps_every_meaning() -> None:
    criteria = _criteria(ABSTRACT, FULLTEXT)

    dumped = criteria.model_dump()
    again = Criteria.model_validate(yaml.safe_load(yaml.safe_dump(dumped, sort_keys=False)))

    assert dumped["manual_abstract"]["exclude_reason_codes"] == ABSTRACT
    assert again.manual_abstract.reason_meanings == {"E8": "Not in English."}
    assert again.manual_fulltext.reason_meanings == {"E7": "No full text."}
    assert (
        again.manual_abstract.exclude_reason_codes == criteria.manual_abstract.exclude_reason_codes
    )


# ---------------------------------------------------------------------------
# Palette: the key is the code's own number when the codes allow it
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_reason_palette__numbered_codes__key_is_the_code_number() -> None:
    """With E7 full-text only, key 8 must still mean E8 at title and abstract."""
    criteria = _criteria(ABSTRACT, FULLTEXT)

    abstract = ui.reason_palette(criteria, PrismaStage.TITLE_ABSTRACT)
    fulltext = ui.reason_palette(criteria, PrismaStage.FULLTEXT)

    assert abstract == {
        "1": "E1",
        "2": "E2",
        "3": "E3",
        "4": "E4",
        "5": "E5",
        "6": "E6",
        "8": "E8",
        "9": "E9",
    }
    assert "7" not in abstract
    assert fulltext["7"] == "E7"
    assert fulltext["8"] == "E8"


@pytest.mark.unit
@pytest.mark.parametrize(
    "codes",
    [["E1", "E12"], ["A1", "B1"], ["E2", "OFF_TOPIC"], ["E0", "E1"]],
    ids=["two-digit", "duplicate-digit", "no-digit", "zero"],
)
def test_reason_palette__codes_without_unique_numbers__fall_back_to_position(
    codes: list[str],
) -> None:
    palette = ui.reason_palette(_criteria(codes), PrismaStage.TITLE_ABSTRACT)

    assert palette == {"1": codes[0], "2": codes[1]}


@pytest.mark.unit
def test_reason_palette__rule_is_applied_per_stage() -> None:
    """One stage's codes falling back must not renumber the other stage."""
    criteria = _criteria(["E2", "E5"], ["NO_PDF", "DUPLICATE"])

    assert ui.reason_palette(criteria, PrismaStage.TITLE_ABSTRACT) == {"2": "E2", "5": "E5"}
    assert ui.reason_palette(criteria, PrismaStage.FULLTEXT) == {"1": "NO_PDF", "2": "DUPLICATE"}


@pytest.mark.unit
def test_reason_meanings__stage__returns_that_stage_s_meanings() -> None:
    criteria = _criteria(ABSTRACT, FULLTEXT)

    assert ui.reason_meanings(criteria, PrismaStage.TITLE_ABSTRACT) == {"E8": "Not in English."}
    assert ui.reason_meanings(criteria, PrismaStage.FULLTEXT) == {"E7": "No full text."}


# ---------------------------------------------------------------------------
# Help
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_help_markdown__with_a_palette__lists_each_reason_key_with_code_and_meaning() -> None:
    help_text = ui.help_markdown(ui.KEY_MAP, {"1": "E1", "8": "E8"}, {"E8": "Not in English."})

    assert "Exclusion reasons (after e)" in help_text
    assert "`8` — E8 Not in English." in help_text
    assert "`1` — E1" in help_text
    assert "exclusion reason 7" not in help_text
    assert "`7`" not in help_text
