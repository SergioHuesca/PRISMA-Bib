"""Project scaffolding and the machine-readable eligibility criteria.

BUILD_PLAN §2.3 (lines 168-177) defines the ``projects/<slug>/`` on-disk
layout; §3.1 (lines 318-368) defines the ``project.toml`` and
``criteria.yaml`` formats. This module owns both: the :class:`Project`
handle that resolves paths and creates the skeleton, and the
:class:`Criteria` model parsed from ``criteria.yaml``.

The on-disk shape created by :meth:`Project.init` is pinned by
``tests/conftest.py``'s ``tmp_project`` fixture (Stage 0), which documents
itself as the fixed point Stage 1 builds on:

```
<root>/raw/
<root>/store/
<root>/decisions/
<root>/taxonomy/rules/
<root>/fulltext/
<root>/exports/
<root>/project.toml
<root>/criteria.yaml
<root>/decisions/decisions.jsonl
```
"""

from __future__ import annotations

import difflib
import re
import tomllib
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ModelWrapValidatorHandler,
    PrivateAttr,
    field_serializer,
    field_validator,
    model_validator,
)
from pydantic import ValidationError as PydanticValidationError

from prismabib.asjc import KNOWN_ABBREVS
from prismabib.config import ProjectsRootSettings
from prismabib.errors import ConfigError
from prismabib.search_view import SearchView, require_standard_creation, search_table_text
from prismabib.source_mode import (
    SourceMode,
    checked_mode,
    sources_table_text,
    write_mode_event,
)

#: The Layer 2 logs of ADR 0041 Decisions 2 and 4, beside ``registrations.jsonl`` in ``decisions/``.
MANUAL_ENTRIES_FILENAME = "manual_entries.jsonl"
CONFLICT_RESOLUTIONS_FILENAME = "conflict_resolutions.jsonl"

_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+([-][0-9A-Za-z.-]+)?([+][0-9A-Za-z.-]+)?$")


class TemporalCriteria(BaseModel):
    """The inclusive year window of the criteria.yaml ``temporal`` block."""

    model_config = ConfigDict(extra="forbid")

    year_start: int
    year_end: int

    @model_validator(mode="after")
    def _require_ordered_window(self) -> TemporalCriteria:
        """Reject a window whose end precedes its start.

        An inverted window is not merely odd, it is undetectable downstream:
        ``_passes_temporal`` is an inclusive between-test, so ``year_start
        2026`` with ``year_end 2015`` excludes every record ever published
        and yields an empty set ``A``. The PRISMA diagram then reports that
        the automated filter removed the entire corpus, which is a coherent
        and completely wrong story about the search. Transposing two numbers
        in a YAML file is an easy mistake; silently publishing it should not
        be possible.

        Returns:
            ``self`` unchanged, once validated.

        Raises:
            ValueError: If ``year_end`` precedes ``year_start``. Pydantic
                wraps this into a ``ValidationError``, which
                :func:`_criteria_config_error` renders as a ``ConfigError``.
        """
        if self.year_end < self.year_start:
            raise ValueError(
                f"temporal.year_end ({self.year_end}) precedes temporal.year_start "
                f"({self.year_start}). The window is inclusive and would match no "
                "record at all, emptying the corpus rather than filtering it -- "
                "check whether the two values are transposed."
            )
        return self


class DocTypeCriteria(BaseModel):
    """The ``doc_types`` block of ``criteria.yaml``."""

    model_config = ConfigDict(extra="forbid")

    include: list[str]
    conference_whitelist: list[str] = []


_QUOTE_HINT = "quote a code or meaning that YAML reads as a boolean, number, date or null"
_BAD_CODE_CHARACTERS = re.compile(r"[:,\s]")


def _split_reason_items(items: list[Any]) -> tuple[list[Any], dict[str, str]]:
    """Split ``exclude_reason_codes`` items into codes and meanings (#529).

    Only a labelled item (``- E8: Not in English.``) is checked here. A plain
    item passes through to the ``list[str]`` field and is validated exactly as
    before, so a criteria version a decision was logged under still replays.

    Raises:
        ValueError: A labelled item is malformed; the message names it.
    """
    codes: list[Any] = []
    meanings: dict[str, str] = {}
    for number, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            codes.append(item)
            continue
        where = f"exclude_reason_codes item {number} ({item!r})"
        if len(item) != 1:
            raise ValueError(
                f"{where} must give one code and its meaning, as `- E8: Not in English.`"
            )
        ((code, meaning),) = item.items()
        if not isinstance(code, str) or not isinstance(meaning, str):
            # ValueError, not TypeError: pydantic turns only ValueError into a field message.
            raise ValueError(f"{where}: {_QUOTE_HINT}.")  # noqa: TRY004
        if not code.strip() or not meaning.strip():
            raise ValueError(f"{where} has a blank code or meaning.")
        if "\n" in meaning:
            raise ValueError(f"{where}: a meaning must fit on one line, with no new line.")
        if _BAD_CODE_CHARACTERS.search(code):
            raise ValueError(f"{where}: a code cannot contain ':', ',' or a space.")
        if meanings.get(code, meaning) != meaning:
            raise ValueError(f"{where}: code {code!r} is given two different meanings.")
        meanings[code] = meaning
        codes.append(code)
    return codes, meanings


class ManualScreeningCriteria(BaseModel):
    """A manual-screening block (``manual_abstract`` or ``manual_fulltext``).

    An ``exclude_reason_codes`` item is a plain code (``- E8``) or a code with
    its meaning (``- E8: Not in English.``). The field holds the codes only,
    so every caller still reads strings; the meanings are in
    :attr:`reason_meanings`, and a dump writes them back inline.
    """

    model_config = ConfigDict(extra="forbid")

    exclude_reason_codes: list[str]
    _reason_meanings: dict[str, str] = PrivateAttr(default_factory=dict)

    @property
    def reason_meanings(self) -> dict[str, str]:
        """``{code: meaning}`` for the codes written with a meaning."""
        return dict(self._reason_meanings)

    @model_validator(mode="wrap")
    @classmethod
    def _split_meanings(cls, data: Any, handler: ModelWrapValidatorHandler[Self]) -> Self:
        items = data.get("exclude_reason_codes") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return handler(data)  # a model, or a shape the field's own errors describe
        codes, meanings = _split_reason_items(items)
        model = handler({**data, "exclude_reason_codes": codes})
        model._reason_meanings = meanings
        return model

    @field_serializer("exclude_reason_codes")
    def _write_meanings(self, codes: list[str]) -> list[str | dict[str, str]]:
        return [
            {code: self._reason_meanings[code]} if code in self._reason_meanings else code
            for code in codes
        ]


class ManualAbstractCriteria(ManualScreeningCriteria):
    """The ``manual_abstract`` block: a manual-screening block plus ADR 0049's opt-in.

    ``unsure_to_fulltext: true`` sends a Record whose title/abstract Decision
    is a chosen ``unsure`` on to full-text screening (ADR 0049). It is refused
    under ``manual_fulltext``, which has no later stage. It is left out of the
    dump while false, so a file without the line is written back byte for byte.
    """

    unsure_to_fulltext: bool = Field(default=False, exclude_if=lambda value: not value)


class Criteria(BaseModel):
    """The machine-readable Inclusion/Exclusion Matrix (BUILD_PLAN §3.1, lines 342-366).

    ``version`` is required and semantically versioned. Any change to
    inclusion logic bumps it; every decision event later records the
    ``criteria_version`` under which it was made, which is what makes
    protocol amendments auditable rather than silently retroactive.
    """

    model_config = ConfigDict(extra="forbid")

    version: str
    temporal: TemporalCriteria
    subject_areas: list[str]
    doc_types: DocTypeCriteria
    languages: list[str]
    manual_abstract: ManualAbstractCriteria
    manual_fulltext: ManualScreeningCriteria

    @field_validator("subject_areas")
    @classmethod
    def _require_known_subject_areas(cls, value: list[str]) -> list[str]:
        """Reject a subject-area code ASJC does not define.

        Args:
            value: The raw ``subject_areas`` list from ``criteria.yaml``.

        Returns:
            ``value`` unchanged, once every entry is a known grouping.

        Raises:
            ValueError: If any entry is not one of ASJC's 27 four-letter
                groupings. An unknown code cannot match any record, so it
                would silently narrow a review to nothing while looking like
                a deliberate restriction -- the reviewer would see
                "by subject area: <everything>" and no error. Pydantic wraps
                this into a ``ValidationError``.
        """
        unknown = sorted({code for code in value if code.strip().upper() not in KNOWN_ABBREVS})
        if unknown:
            raise ValueError(
                f"unknown subject-area code(s): {', '.join(unknown)}. Use ASJC's "
                f"four-letter groupings: {', '.join(sorted(KNOWN_ABBREVS))}.\n\n"
                + (
                    "A four-digit ASJC number names one category but can only be "
                    "matched at its grouping, so accepting it would silently widen "
                    "the restriction to that whole grouping -- 1702 ('Artificial "
                    "Intelligence') would match all of COMP. Write the grouping you "
                    "mean."
                    if any(code.strip().isdigit() for code in unknown)
                    else "A code this list does not contain matches no record, so it "
                    "would narrow the review to nothing while reading, in your "
                    "protocol, as a deliberate restriction."
                )
            )
        return value

    @field_validator("version")
    @classmethod
    def _require_semantic_version(cls, value: str) -> str:
        """Reject a ``version`` that is not ``MAJOR.MINOR.PATCH``-shaped.

        Args:
            value: The raw ``version`` string from ``criteria.yaml``.

        Returns:
            ``value`` unchanged, once validated.

        Raises:
            ValueError: If ``value`` is not a syntactically valid semantic
                version. Pydantic wraps this into a ``ValidationError``
                (missing ``version`` entirely is already rejected by
                Pydantic itself, since the field has no default).
        """
        if _SEMVER_RE.match(value) is None:
            raise ValueError(
                f"version {value!r} is not a semantic version (expected MAJOR.MINOR.PATCH)"
            )
        return value


_DEFAULT_CRITERIA_YAML = """\
# Eligibility criteria for this review -- the machine-readable half of your
# protocol. Every automated filter prismabib applies is defined here, and every
# screening decision records the `version` below, so amending this file mid-review
# stays auditable instead of silently retroactive.
#
# Bump `version` whenever you change anything here, and commit the change: prior
# versions are resolved from git history alone, so an uncommitted amendment is
# invisible to `engine.replay()`.
#
# An empty list means NO RESTRICTION on that dimension, not "exclude everything".
# Unknown keys are refused rather than ignored -- a dropped key would be an
# eligibility rule that silently did not apply.
version: 0.1.0

# Inclusive on both ends. Publication year, from the record's cover date.
temporal:
  year_start: 1900
  year_end: {year}

{subject_note}subject_areas: []

doc_types:
{doctype_note}  include: []
  # Applies ONLY to records whose venue is a conference proceeding; journal
  # articles are never excluded by it. Matching is case-insensitive SUBSTRING,
  # so a short token like "AI" matches almost any venue name. Prefer a
  # distinctive fragment, e.g. "Computer Vision and Pattern Recognition".
  conference_whitelist: []

{language_note}languages: []

# Reason codes you may cite when excluding a record. prismabib refuses an
# exclusion whose reason code is not listed here, so that the PRISMA diagram's
# exclusion breakdown is drawn from a closed, pre-registered vocabulary rather
# than free text invented mid-screening.
#
# These starters are PRISMA-conventional. EDIT THEM for your protocol -- delete
# what does not apply and add what does; the codes should be the reasons your
# own review actually distinguishes.
manual_abstract:
  exclude_reason_codes:
    - OFF_TOPIC
    - REVIEW_OR_SURVEY
    - NOT_PRIMARY_RESEARCH
    - WRONG_POPULATION
    - WRONG_OUTCOME
    - NOT_PEER_REVIEWED
manual_fulltext:
  exclude_reason_codes:
    - NO_FULL_TEXT
    - WRONG_POPULATION
    - WRONG_OUTCOME
    - WRONG_STUDY_DESIGN
    - INSUFFICIENT_DATA
    - DUPLICATE_REPORT
    # Stage 6 (ADR 0019): the resolver chain (ScienceDirect, open access,
    # manual drop) found nothing for this record AND you have confirmed no
    # institutional route exists. Only a human may log this -- prismabib
    # refuses to write it automatically no matter how the chain concludes.
    - INACCESSIBLE
"""


#: The criteria.yaml comment blocks that differ by source mode; the ``scopus`` wording is the
#: original, byte for byte.
_CRITERIA_NOTES_SCOPUS = {
    "subject_note": """\
# Scopus ASJC subject-area groupings, as four-letter codes: COMP, ENGI, MATH,
# MEDI, MULT, ... An unknown code is refused rather than silently matching
# nothing.
#
# NOT YET ENFORCEABLE. The Search API's view=COMPLETE does not return
# subject-area codes, and while `prismabib enrich` fetches them into Layer 0,
# nothing loads them into Layer 1 yet -- so no corpus has data for this filter.
# Setting it is REFUSED rather than silently ignored, so that no diagram can
# claim a filter that never ran. Leave it empty and put SUBJAREA(...) in your
# project.toml query instead, which applies the restriction server-side.
#
# Note the trade-off, for when this does become enforceable: a record excluded
# by a server-side SUBJAREA is never identified, so it can never appear in your
# flow diagram. Filtering here is what makes the exclusion *reportable*.
""",
    "doctype_note": """\
  # Scopus subtype codes. Common ones: ar (article), cp (conference paper),
  # re (review), ch (book chapter), bk (book). Empty = accept every type.
""",
    "language_note": """\
# Matched against Scopus's own language string, case-insensitively and EXACTLY:
# use "English", not "en" or "eng". A record with no language recorded is kept.
""",
}
_CRITERIA_NOTES_OPENALEX = {
    "subject_note": """\
# Scopus ASJC subject-area groupings, as four-letter codes: COMP, ENGI, MATH,
# MEDI, MULT, ... An unknown code is refused rather than silently matching
# nothing.
#
# ENFORCEABLE in this mode. Each OpenAlex work's primary-topic subfield is
# mapped to its ASJC code when the store is built. A work whose subfield has no
# mapped code carries no subject area and passes this filter. If NO work in the
# corpus carries a recognisable code, setting this is REFUSED rather than
# silently ignored.
""",
    "doctype_note": """\
  # Scopus-style subtype codes; OpenAlex work types are mapped to them: ar
  # (article), re (review), ed (editorial), le (letter), er (erratum), bk (book),
  # ch (book chapter), cp (conference paper). Any other OpenAlex type is kept as
  # OpenAlex's own word (preprint, dataset, report, ...): list that word to
  # include it. A work with no type fails a non-empty list. Empty = accept every type.
""",
    "language_note": """\
# OpenAlex records never carry a language (it is not derived, ADR 0032), so this
# rule excludes nothing, whatever you list here. A record with no language
# recorded is kept.
""",
}


#: The subject-area note of a STANDARD project; COMPLETE and OpenAlex projects keep their own.
_STANDARD_SUBJECT_NOTE = """\
# Scopus ASJC subject-area groupings, as four-letter codes: COMP, ENGI, MATH,
# MEDI, MULT, ... An unknown code is refused rather than silently matching
# nothing.
#
# In a STANDARD project the subject areas come from `prismabib cascade` (Scopus
# RDF), not from the search. Setting this is REFUSED until every record has an
# answer, so that no diagram can claim a filter that ran on only part of the
# records. Run the cascade to completion, then rebuild.
"""


def _default_criteria_yaml(
    source_mode: SourceMode | None = None, view: SearchView | None = None
) -> str:
    """Render the default ``criteria.yaml`` content written by :meth:`Project.init`.

    Returns:
        YAML text for a syntactically valid, minimally-populated
        :class:`Criteria` -- a real project is expected to edit this
        immediately, but ``Project.criteria`` must not fail on a
        freshly-initialised project.
    """
    notes = _CRITERIA_NOTES_OPENALEX if source_mode == "openalex" else _CRITERIA_NOTES_SCOPUS
    if view == "STANDARD":
        notes = {**notes, "subject_note": _STANDARD_SUBJECT_NOTE}
    return _DEFAULT_CRITERIA_YAML.format(year=datetime.now(UTC).year, **notes)


def scaffold_criteria(year: int | None = None) -> Criteria:
    """The Criteria an untouched ``criteria.yaml`` from :meth:`Project.init` parses to.

    Args:
        year: The year ``temporal.year_end`` was set to (the year the Project was created);
            the current UTC year when omitted.

    Returns:
        The scaffold as a model, so a caller can tell a file nobody has edited from one
        somebody has, on every field and not only a few.
    """
    scaffold = Criteria.model_validate(yaml.safe_load(_default_criteria_yaml()))
    if year is None:
        return scaffold
    return scaffold.model_copy(
        update={
            "temporal": TemporalCriteria(year_start=scaffold.temporal.year_start, year_end=year)
        }
    )


def _default_project_toml(slug: str, title: str, source_mode: SourceMode | None = None) -> str:
    """Render the default ``project.toml`` content written by :meth:`Project.init`.

    The ``[query]`` table is scaffolded empty rather than omitted. BUILD_PLAN §3.1
    (lines 318-340) shows it as part of ``project.toml``, and ``capture_search``
    reads it: without a placeholder here, every freshly-initialised project failed
    at capture time complaining about a section the template had never offered.
    An operator edits these terms; the file is never rewritten by a later ``init``.

    Args:
        slug: The project slug.
        title: The human-readable project title.
        source_mode: When given, a ``[sources]`` table is appended (ADR 0042); ``None`` leaves
            the text byte-identical to what earlier versions wrote.

    Returns:
        TOML text matching the BUILD_PLAN §3.1 ``project.toml`` shape.
    """
    created = datetime.now(UTC).date().isoformat()
    escaped_title = title.replace('"', '\\"')
    query_comment = (
        "# The Phase 1 Boolean query (BUILD_PLAN §3.1). Fill these in before running\n"
        "# `prismabib search`; an empty query is rejected rather than silently\n"
        "# returning the whole database.\n"
        "#\n"
        '# terms          -- each rendered as FIELD("term"), OR-ed together\n'
        "# compound_terms -- each { all = [...] } becomes an AND-ed group\n"
    )
    if source_mode == "openalex":  # the table stays: the [query] readers expect it
        query_comment = (
            "# Used only by the Scopus `prismabib search` command.\n"
            "# NOT used in this mode: leave it empty and fill in [openalex_query] below.\n"
        )
    text = (
        "[project]\n"
        f'slug = "{slug}"\n'
        f'title = "{escaped_title}"\n'
        f"created = {created}\n"
        "track_decisions = true\n"
        "\n" + query_comment + "[query]\n"
        "terms = []\n"
        "compound_terms = []\n"
        'fields = ["TITLE-ABS-KEY"]\n'
    )
    if source_mode is None:
        return text
    text += "\n" + sources_table_text(source_mode)
    return text + "\n" + _OPENALEX_QUERY_SCAFFOLD if source_mode == "openalex" else text


#: Written only for a new project in mode ``openalex``. ``search`` is empty on purpose: an
#: unedited placeholder is refused before any request, so it can never be sent to OpenAlex.
_OPENALEX_QUERY_SCAFFOLD = """\
# The OpenAlex search for `prismabib openalex-search` (docs/how-to/build-an-openalex-query.md).
# Words, "quoted phrases" and uppercase AND / OR / NOT. No parentheses, * ? ~ or leading minus.
# Fill in `search` before running; an empty value is refused. Example:
#   search = '"carbon capture" AND policy'
[openalex_query]
search = ""
"""


_DEFAULT_GITIGNORE = """\
# Deny everything, then allow only the protocol and the decision record.
#
# An allowlist, not a denylist, and deliberately so. `raw/` holds verbatim
# Scopus API responses: that content is licensed and must never leave this
# machine, and a denylist fails open -- one directory nobody thought of and a
# `git add -A` publishes 261 MB of Elsevier's data. This way, a file is
# untracked unless someone wrote a rule for it.
#
# `store/` and `exports/` are excluded for a different reason: they are build
# artefacts, reconstructible from Layer 0 by `prismabib build --rebuild` and
# `prismabib export`. Committing a derived number would create a second,
# staler source of truth for figures that must come from the store.
*

# The eligibility protocol. This is the whole point of the repository:
# `engine.replay()` resolves a historical `criteria.version` from git history
# alone, so an amendment that is not committed cannot be replayed and the
# decisions logged under it stop being reconstructible.
!criteria.yaml

# The search that produced the corpus.
!project.toml

# The append-only decision log and its tamper-detection sidecar -- the
# irreplaceable human labour in this project.
!decisions/
!decisions/*.jsonl
!decisions/*.sha256

# The taxonomy rules, which are authored rather than derived.
!taxonomy/
!taxonomy/rules/
!taxonomy/rules/**

# The declared dimensions -- the closed category set that every rule file and
# every override event is validated against. Untracked, the override log would
# commit to categories whose definition has no git history.
!taxonomy/dimensions.yaml

# The append-only taxonomy override log and its sidecar (ADR 0023
# Consequence 2). A rule-coded assignment is recomputed for free by
# re-running the coder; a human override is not -- it is the one taxonomy
# artefact this stage produces that cannot be regenerated, so it gets the
# same allowlist treatment as `decisions/` above, in the same style.
!taxonomy/taxonomy_overrides.jsonl
!taxonomy/taxonomy_overrides.jsonl.sha256

!.gitignore
"""


def _default_gitignore() -> str:
    """Render the default per-project ``.gitignore`` content written by :meth:`Project.init`.

    Returns:
        The allowlist-style ``.gitignore`` text (BUILD_PLAN §2.5): everything
        under a project directory is denied by default, and only the
        methodology surface -- ``criteria.yaml``, ``project.toml``, the
        decision log, the taxonomy rules, and the taxonomy override log
        (ADR 0023 Consequence 2) -- is allowed back in.
    """
    return _DEFAULT_GITIGNORE


def _resolve_projects_root(root: Path | None) -> Path:
    """Resolve the projects root directory that ``<slug>`` is created under.

    Args:
        root: An explicit override, or ``None`` to read
            ``PRISMABIB_PROJECTS_ROOT`` from :class:`~prismabib.config.ProjectsRootSettings`
            (BUILD_PLAN §3.1 line 315, default ``./projects``).

    Returns:
        The resolved projects root directory. Not required to exist yet.

    Raises:
        ConfigError: If ``root`` is ``None`` and environment configuration
            cannot be loaded (see :class:`~prismabib.config.ProjectsRootSettings`).
    """
    if root is not None:
        return root
    return ProjectsRootSettings().prismabib_projects_root


def _read_toml(path: Path) -> dict[str, Any]:
    """Parse a TOML file, translating a malformed file into a :class:`ConfigError`.

    Args:
        path: Path to the TOML file.

    Returns:
        The parsed TOML document.

    Raises:
        ConfigError: If ``path`` does not contain valid TOML.
    """
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path} is not valid TOML: {exc}") from exc


@dataclass
class Project:
    """A handle onto a single ``projects/<slug>/`` directory tree.

    Attributes:
        slug: The project's slug, also its directory name under the
            projects root.
        root: The resolved ``projects/<slug>/`` directory.
    """

    slug: str
    root: Path

    @classmethod
    def init(
        cls,
        slug: str,
        *,
        title: str,
        root: Path | None = None,
        source_mode: SourceMode | None = None,
        actor: str | None = None,
        search_view: SearchView | None = None,
    ) -> Project:
        """Create (or reuse) the full §2.3 project skeleton.

        Idempotent: calling this twice for the same ``slug``/``root`` never
        raises, never duplicates a directory, and never truncates or
        overwrites an existing ``project.toml``, ``criteria.yaml``, or
        ``decisions.jsonl`` -- those are hand-edited methodology and human
        labour (BUILD_PLAN §2.5) and must survive a re-run untouched.

        Args:
            slug: The project slug (also the directory name).
            title: The human-readable project title, written into a fresh
                ``project.toml``. Ignored if ``project.toml`` already
                exists.
            root: The projects root directory to create ``<slug>`` under.
                Defaults to ``PRISMABIB_PROJECTS_ROOT`` from
                :class:`~prismabib.config.Settings` when omitted.
            source_mode: ADR 0042. ``None`` (every caller but ``prismabib init``) writes no
                ``[sources]`` table and no event: the project has the legacy mode. Ignored
                when ``project.toml`` already exists, which is never rewritten.
            actor: The named person recorded in the first source-mode event; required with
                ``source_mode``.
            search_view: ``"STANDARD"`` writes a ``[search]`` table; ``None`` and ``"COMPLETE"``
                write nothing (the project is COMPLETE). Ignored when ``project.toml`` exists.

        Returns:
            A :class:`Project` handle onto the (now-existing) skeleton.

        Raises:
            ConfigError: If ``root`` is ``None`` and environment
                configuration cannot be loaded, or ``source_mode`` is given without an
                ``actor``. Nothing is written in that case.
        """
        if source_mode is not None and not (actor or "").strip():
            raise ConfigError("a source mode needs a named actor for its first event.")
        require_standard_creation(source_mode, search_view)
        projects_root = _resolve_projects_root(root)
        project_root = projects_root / slug

        for relative in ("raw", "store", "decisions", "taxonomy/rules", "fulltext", "exports"):
            (project_root / relative).mkdir(parents=True, exist_ok=True)

        project_toml_path = project_root / "project.toml"
        new_project = not project_toml_path.exists()
        if new_project:
            project_toml_path.write_text(
                _default_project_toml(slug, title, source_mode) + search_table_text(search_view),
                encoding="utf-8",
            )

        criteria_yaml_path = project_root / "criteria.yaml"
        if not criteria_yaml_path.exists():
            criteria_yaml_path.write_text(
                _default_criteria_yaml(source_mode, search_view), encoding="utf-8"
            )

        decisions_jsonl_path = project_root / "decisions" / "decisions.jsonl"
        decisions_jsonl_path.touch(exist_ok=True)

        gitignore_path = project_root / ".gitignore"
        if not gitignore_path.exists():
            gitignore_path.write_text(_default_gitignore(), encoding="utf-8")

        project = cls(slug=slug, root=project_root)
        if new_project and source_mode is not None:
            write_mode_event(
                project, actor=actor or "", from_mode=None, to_mode=source_mode, note=None
            )
        return project

    @classmethod
    def open(cls, slug: str, *, root: Path | None = None) -> Project:
        """Open an already-initialised project.

        Args:
            slug: The project slug.
            root: The projects root directory ``<slug>`` lives under.
                Defaults to ``PRISMABIB_PROJECTS_ROOT`` from
                :class:`~prismabib.config.Settings` when omitted.

        Returns:
            A :class:`Project` handle onto the existing directory.

        Raises:
            ConfigError: If no project directory exists at the resolved
                path, or it exists but is missing ``project.toml`` or has an
                unparseable one. The message names the expected path.
        """
        projects_root = _resolve_projects_root(root)
        project_root = projects_root / slug

        if not project_root.is_dir():
            raise ConfigError(
                f"No prismabib project named {slug!r} found: expected a directory "
                f"at {project_root} created by Project.init({slug!r}, ...)."
            )

        project_toml_path = project_root / "project.toml"
        if not project_toml_path.is_file():
            raise ConfigError(
                f"Project directory {project_root} is missing its project.toml "
                f"(expected at {project_toml_path})."
            )
        _read_toml(project_toml_path)

        return cls(slug=slug, root=project_root)

    @property
    def criteria(self) -> Criteria:
        """Parse and return this project's ``criteria.yaml``.

        Re-reads the file on every access rather than caching, so an
        amendment to ``criteria.yaml`` is always reflected immediately --
        the log-fold PRISMA model (§2.2) depends on the current version
        being authoritative, not a value captured at ``Project.open`` time.

        Returns:
            The parsed :class:`Criteria`.

        Raises:
            ConfigError: If ``criteria.yaml`` does not exist, is not valid
                YAML, or does not validate as :class:`Criteria` (including a
                missing or non-semantic ``version``).
        """
        path = self.root / "criteria.yaml"
        if not path.is_file():
            raise ConfigError(
                f"criteria.yaml not found at {path}; run Project.init({self.slug!r}, ...) first."
            )
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise ConfigError(f"{path} is not valid YAML: {exc}") from exc

        try:
            return Criteria.model_validate(raw or {})
        except PydanticValidationError as exc:
            raise _criteria_config_error(path, exc) from exc

    @property
    def title(self) -> str:
        """This project's human-readable title, from ``project.toml``.

        Written by :meth:`init` and never read until Stage 10 needed it: a
        PRISMA diagram captioned with a slug (``baseball-cv-2026``) is not
        something a manuscript can carry.

        Re-read on every access, for the same reason :attr:`criteria` is --
        an edited ``project.toml`` should be reflected immediately rather
        than at ``Project.open`` time.

        Returns:
            The ``[project] title`` value, or the slug when ``project.toml``
            is missing, unreadable, or has no title. Falling back rather
            than raising is deliberate: a missing title is a cosmetic
            problem, and an export that refused to run over one would fail
            a whole review for a caption.
        """
        path = self.root / "project.toml"
        if not path.is_file():
            return self.slug
        try:
            parsed = tomllib.loads(path.read_text(encoding="utf-8"))
        except (tomllib.TOMLDecodeError, OSError):
            return self.slug
        section = parsed.get("project")
        if not isinstance(section, dict):
            return self.slug
        title = section.get("title")
        return title if isinstance(title, str) and title.strip() else self.slug

    @property
    def source_mode(self) -> SourceMode:
        """This project's source mode (ADR 0042), read on every access like :attr:`title`.

        Returns:
            The ``[sources] mode``, or ``"scopus+openalex"`` (the legacy default) when
            ``project.toml`` has no ``[sources]`` table.

        Raises:
            ConfigError: If the value is invalid, or ``project.toml`` and
                ``decisions/source_modes.jsonl`` disagree.
        """
        return checked_mode(self)

    @property
    def raw_dir(self) -> Path:
        """The Layer 0 raw-capture directory, ``<root>/raw``.

        Returns:
            The path, which is not guaranteed to exist unless
            :meth:`Project.init` has been called.
        """
        return self.root / "raw"

    @property
    def db_path(self) -> Path:
        """The Layer 1 DuckDB store file, ``<root>/store/corpus.duckdb``.

        Returns:
            The path. The file itself is created later, by the Stage 2
            store-build step, not by :meth:`Project.init`.
        """
        return self.root / "store" / "corpus.duckdb"

    @property
    def decisions_path(self) -> Path:
        """The Layer 2 append-only decision log, ``<root>/decisions/decisions.jsonl``.

        Returns:
            The path, created empty by :meth:`Project.init`.
        """
        return self.root / "decisions" / "decisions.jsonl"

    @property
    def registrations_path(self) -> Path:
        """The Layer 2 registration log, ``<root>/decisions/registrations.jsonl`` (ADR 0029 §2).

        Returns:
            The path. Not created by :meth:`Project.init`; the first registration creates it.
        """
        return self.root / "decisions" / "registrations.jsonl"

    @property
    def manual_entries_path(self) -> Path:
        """The Layer 2 manual-entry log, ``<root>/decisions/manual_entries.jsonl`` (ADR 0041 §4).

        Returns:
            The path. Not created by :meth:`Project.init`; the first entry creates it.
        """
        return self.root / "decisions" / MANUAL_ENTRIES_FILENAME

    @property
    def conflict_resolutions_path(self) -> Path:
        """The Layer 2 conflict-resolution log, ``decisions/conflict_resolutions.jsonl`` (ADR 0041 §2).

        Returns:
            The path. Not created by :meth:`Project.init`; the first resolution creates it.
        """
        return self.root / "decisions" / CONFLICT_RESOLUTIONS_FILENAME

    @property
    def fulltext_dir(self) -> Path:
        """Where Stage 6 full-text resolution writes fetched bytes, ``<root>/fulltext``.

        Guard-blocked from ``git`` (``projects/*/fulltext/`` in
        ``.gitignore``) and never scanned by anything under
        ``prismabib.capture`` -- publisher PDFs and XML are licensed
        content (ADR 0019), and this directory exists specifically so they
        never sit anywhere near ``raw/``'s Layer 0 archive.

        Returns:
            The path, created by :meth:`Project.init`.
        """
        return self.root / "fulltext"

    @property
    def taxonomy_dimensions_path(self) -> Path:
        """Where this project declares its taxonomy dimensions, ``<root>/taxonomy/dimensions.yaml``.

        Per-project data, unlike ``criteria.yaml`` (ADR 0023 Decision 2), so
        :meth:`Project.init` does not populate a default here -- there is no
        sensible default dimension set, and :func:`prismabib.taxonomy.schema.load_dimensions`
        raises :class:`~prismabib.errors.ConfigError` naming this path when it
        is missing, exactly as :attr:`criteria` does for ``criteria.yaml``.

        Returns:
            The path. Allowlisted in the project's own ``.gitignore``
            alongside ``criteria.yaml``: it is methodology, not derived data.
        """
        return self.root / "taxonomy" / "dimensions.yaml"

    @property
    def taxonomy_rules_dir(self) -> Path:
        """Where this project's versioned taxonomy rule files live, ``<root>/taxonomy/rules``.

        One YAML file per dimension (BUILD_PLAN §Stage 8:
        ``taxonomy/rules/<dimension>.yaml``), created empty by
        :meth:`Project.init`.

        Returns:
            The path.
        """
        return self.root / "taxonomy" / "rules"

    @property
    def taxonomy_overrides_path(self) -> Path:
        """The append-only taxonomy override log, ``<root>/taxonomy/taxonomy_overrides.jsonl``.

        ADR 0023 Consequence 2: the one taxonomy artefact this stage produces
        that cannot be recomputed from ``(corpus, rule files)`` alone, so it
        gets the same append-only, checksum-sidecar treatment as
        :attr:`decisions_path` (via :class:`~prismabib.log.AppendOnlyLog`,
        reused rather than reimplemented) and the same ``.gitignore``
        allowlisting.

        Returns:
            The path. Not created by :meth:`Project.init` -- like
            ``decisions.jsonl``, it comes into existence on the first
            :meth:`~prismabib.taxonomy.overrides.OverrideLog.append`, which
            (like :class:`~prismabib.prisma.log.DecisionLog`) creates its
            parent directory and the file itself with ``O_CREAT`` if needed.
        """
        return self.root / "taxonomy" / "taxonomy_overrides.jsonl"


def _criteria_config_error(path: Path, exc: PydanticValidationError) -> ConfigError:
    """Turn a Pydantic failure on ``criteria.yaml`` into an actionable ``ConfigError``.

    Unknown keys get their own treatment because they are the failure most
    likely to produce a *wrong corpus rather than an error*. Until these
    models forbade extras, ``criteria.yaml`` silently dropped anything it
    did not recognise: a misspelled ``language:`` or a plausible-but-
    unsupported ``study_designs:`` left screening running as though that
    dimension were unrestricted, and nothing anywhere said so. Since this
    file is the entire machine-readable methodology surface, a typo in it
    is a methodology change nobody consented to.

    Rejecting the key is therefore the fix, but rejecting it usefully means
    naming what *was* expected -- a researcher who wrote ``language`` needs
    to see ``languages``, not a schema dump.

    Args:
        path: The ``criteria.yaml`` that failed to validate.
        exc: Pydantic's error for that document.

    Returns:
        A :class:`~prismabib.errors.ConfigError` naming each unknown key,
        the block it appeared in, and the closest valid alternative where
        one is recognisable.
    """
    unknown: list[str] = []
    for error in exc.errors():
        if error["type"] != "extra_forbidden":
            continue
        location = [str(part) for part in error["loc"]]
        key = location[-1]
        block = ".".join(location[:-1])
        valid = sorted(_valid_keys_at(block))
        suggestion = difflib.get_close_matches(key, valid, n=1, cutoff=0.6)
        where = f"{block}.{key}" if block else key
        hint = f"; did you mean {suggestion[0]!r}?" if suggestion else ""
        if where == "manual_fulltext.unsure_to_fulltext":
            hint = "; it belongs under manual_abstract (full text is the last stage)"
        unknown.append(f"  - {where} is not a criteria.yaml key{hint}\n    valid here: {valid}")

    if not unknown:
        return ConfigError(f"{path} does not satisfy the criteria.yaml schema: {exc}")

    listed = "\n".join(unknown)
    return ConfigError(
        f"{path} contains {len(unknown)} key(s) prismabib does not understand:\n"
        f"{listed}\n"
        "\nUnknown keys are refused rather than ignored on purpose. criteria.yaml is "
        "the whole machine-readable definition of who is eligible for this review, so a "
        "key that is silently dropped is an eligibility rule that silently did not "
        "apply -- and the resulting corpus looks entirely plausible.\n"
        "If you need a criterion prismabib cannot express, record it in your protocol "
        "and apply it during title/abstract screening, where it becomes a logged human "
        "decision with a reason code instead of an invisible one."
    )


def _valid_keys_at(block: str) -> set[str]:
    """The field names valid inside one ``criteria.yaml`` block.

    Args:
        block: Dotted path of the containing block (``""`` for the top
            level, e.g. ``"temporal"`` or ``"doc_types"``).

    Returns:
        The set of accepted field names, or an empty set for a block this
        function does not know about (in which case no suggestion is made
        rather than a misleading one).
    """
    models: dict[str, type[BaseModel]] = {
        "": Criteria,
        "temporal": TemporalCriteria,
        "doc_types": DocTypeCriteria,
        "manual_abstract": ManualAbstractCriteria,
        "manual_fulltext": ManualScreeningCriteria,
    }
    model = models.get(block)
    return set(model.model_fields) if model is not None else set()
