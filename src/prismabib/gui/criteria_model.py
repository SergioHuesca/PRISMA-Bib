"""What the Criteria form decides, without widgets (GUI spec #312, ticket #326).

Validation is the library's own: the form text is handed to :class:`prismabib.project.Criteria`
and each Pydantic error is attached to the field it names. There is no second validator here.
"""

from __future__ import annotations

from typing import Final

from pydantic import ValidationError as PydanticValidationError

from prismabib.errors import ValidationError
from prismabib.gui.query_form_model import ENRICHMENT_REASON, STANDARD_SUBJECT_REASON
from prismabib.project import Criteria, Project
from prismabib.search_view import sealed_views, table_view

#: Form field keys, in the order the form shows them; the first three hold single values.
FIELDS: Final = (
    "version",
    "temporal.year_start",
    "temporal.year_end",
    "subject_areas",
    "doc_types.include",
    "doc_types.conference_whitelist",
    "languages",
    "manual_abstract.exclude_reason_codes",
    "manual_fulltext.exclude_reason_codes",
)
LIST_FIELDS: Final = FIELDS[3:]
#: The ADR 0049 checkbox (#534). Kept out of FIELDS, whose order the indexes above rely on;
#: the form carries it as ``"true"`` or ``"false"``.
UNSURE_TO_FULLTEXT: Final = "manual_abstract.unsure_to_fulltext"


class CriteriaFormError(ValidationError):
    """The form text does not make valid Criteria; ``fields`` maps a field key to its message."""

    def __init__(self, fields: dict[str, str]) -> None:
        super().__init__("; ".join(f"{k}: {v}" for k, v in fields.items()))
        self.fields = fields


def subject_areas_note(project: Project) -> str | None:
    """Why the Subject areas field is locked, or ``None`` when it can be edited (#490 Decision 27).

    OpenAlex mode always edits it. A STANDARD project edits it once a STANDARD search is sealed,
    since the cascade then supplies the areas. Any other Scopus project gets the Query screen's
    Enrichment reason.
    """
    if project.source_mode == "openalex":
        return None
    if table_view(project) != "STANDARD":
        return ENRICHMENT_REASON
    return None if "STANDARD" in sealed_views(project) else STANDARD_SUBJECT_REASON


def _lines(text: str) -> list[str]:
    """Items separated by commas or new lines; blanks dropped."""
    return [item.strip() for line in text.splitlines() for item in line.split(",") if item.strip()]


def _reasons(text: str) -> list[str | dict[str, str]]:
    """Reason codes from the form (#529): a line ``E8: Not in English.`` is one code and meaning.

    A meaning may hold commas, so a line with a colon is never split on them; other lines
    split on commas and new lines, as every list field does.
    """
    items: list[str | dict[str, str]] = []
    for line in text.splitlines():
        code, colon, meaning = line.partition(":")
        if colon:
            items.append({code.strip(): meaning.strip()})
        else:
            items += _lines(line)
    return items


def form_from_criteria(criteria: Criteria) -> dict[str, str]:
    """The form's text for each field (lists one item per line; a reason with its meaning)."""
    out = {}
    for key in FIELDS:
        value: object = criteria
        for part in key.split("."):
            value = getattr(value, part)
        out[key] = "\n".join(value) if isinstance(value, list) else str(value)
    for block, key in (
        (criteria.manual_abstract, FIELDS[7]),
        (criteria.manual_fulltext, FIELDS[8]),
    ):
        meanings = block.reason_meanings
        out[key] = "\n".join(
            f"{code}: {meanings[code]}" if code in meanings else code
            for code in block.exclude_reason_codes
        )
    out[UNSURE_TO_FULLTEXT] = str(criteria.manual_abstract.unsure_to_fulltext).lower()
    return out


def _field_for(loc: tuple[int | str, ...]) -> str:
    dotted = ".".join(str(part) for part in loc)
    if dotted == "temporal":  # the window check (end before start) belongs beside the end year
        return "temporal.year_end"
    if dotted in ("manual_abstract", "manual_fulltext"):  # a malformed reason item (#529)
        return dotted + ".exclude_reason_codes"
    return next((k for k in FIELDS if dotted == k or dotted.startswith(k + ".")), "form")


def criteria_from_form(form: dict[str, str]) -> Criteria:
    """Build Criteria from form text with the library's validation.

    Raises:
        CriteriaFormError: With one message per wrong field.
    """
    raw: dict[str, object] = {
        "version": form["version"].strip(),
        "temporal": {
            "year_start": form["temporal.year_start"].strip(),
            "year_end": form["temporal.year_end"].strip(),
        },
        "doc_types": {
            "include": _lines(form["doc_types.include"]),
            "conference_whitelist": _lines(form["doc_types.conference_whitelist"]),
        },
        "manual_abstract": {
            "exclude_reason_codes": _reasons(form["manual_abstract.exclude_reason_codes"]),
            "unsure_to_fulltext": form.get(UNSURE_TO_FULLTEXT, "false") == "true",
        },
        "manual_fulltext": {
            "exclude_reason_codes": _reasons(form["manual_fulltext.exclude_reason_codes"])
        },
        "subject_areas": _lines(form["subject_areas"]),
        "languages": _lines(form["languages"]),
    }
    try:
        return Criteria.model_validate(raw)
    except PydanticValidationError as exc:
        fields: dict[str, str] = {}
        for error in exc.errors():
            message = error["msg"].removeprefix("Value error, ")
            fields.setdefault(_field_for(error["loc"]), message)
        raise CriteriaFormError(fields) from exc
