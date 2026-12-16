"""Generated tables: one truth, three renderings.

BUILD_PLAN §Stage 10 requires every table as CSV, LaTeX ``booktabs`` and
Markdown, and the golden test
``test_tables__markdown_csv_and_latex__contain_identical_values`` states the
property that matters: the three files are renderings of one :class:`Table`,
never three formatters that happen to agree today.

**Scope (ADR 0015).** BUILD_PLAN also lists a taxonomy distribution, a
dataset/benchmark usage table and a research-gap table. Those read Stage 8 and
Stage 9 output, which does not exist -- the amended plan moved this stage ahead
of 6-9 on purpose. The four tables here are the ones Layer 1 and the decision
log can support today, and they are enough for every Stage 10 acceptance
criterion.

The renderers are module-level functions rather than methods on :class:`Table`.
That is deliberate: mutmut does not mutate the body of a decorated class, so a
method on a ``@dataclass`` generates no mutants at all -- the trap that hid
``FlowCounts.assert_consistent``'s mutants until Stage 10 went looking.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from prismabib.bibliometrics.citations import citation_distribution
from prismabib.bibliometrics.venues import top_venues
from prismabib.report.numbers import TOP_N
from prismabib.stage import PrismaStage
from prismabib.store.db import connect
from prismabib.store.load import Corpus

if TYPE_CHECKING:
    import duckdb

    from prismabib.project import Project


@dataclass(frozen=True)
class Table:
    """One generated table, independent of how it is rendered.

    Attributes:
        slug: Filename stem, used for every rendering of this table.
        caption: One-line description, used as the LaTeX caption and the
            Markdown heading.
        columns: Column headers, in order.
        rows: Row values, each the same length as ``columns``. Values are
            scalars for the same reason ``numbers.json``'s are.
    """

    slug: str
    caption: str
    columns: tuple[str, ...]
    rows: tuple[tuple[Any, ...], ...]


def _cell(value: Any) -> str:
    """Render one value as text, identically for every output format.

    Args:
        value: A scalar from a :class:`Table` row.

    Returns:
        Its string form. Floats are fixed to two decimals so that CSV,
        Markdown and LaTeX cannot disagree about precision -- the golden test
        compares the three, and a difference of formatting would read as a
        difference of value.
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return f"{value:.2f}"
    return str(value)


def _csv_safe(value: Any) -> str:
    """Render a cell, neutralising spreadsheet formulas in text values.

    Only ``str`` values are prefixed (OWASP CSV injection); numbers, such as a
    legitimately negative one, stay numeric.
    """
    text = _cell(value)
    if isinstance(value, str) and text.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + text
    return text


def _md_cell(value: Any) -> str:
    """Render a cell safe inside a Markdown pipe table."""
    return " ".join(_cell(value).replace("|", "\\|").splitlines())


def to_csv(table: Table) -> str:
    """Render ``table`` as CSV.

    Args:
        table: The table to render.

    Returns:
        CSV text with a header row, ``\\n`` line endings on every platform
        (``csv`` defaults to ``\\r\\n``, which would make the exported bytes
        differ between a Windows and a Linux run and break Stage 11's
        reproducibility criterion).
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(table.columns)
    for row in table.rows:
        writer.writerow([_csv_safe(value) for value in row])
    return buffer.getvalue()


def to_markdown(table: Table) -> str:
    """Render ``table`` as a Markdown pipe table.

    Args:
        table: The table to render.

    Returns:
        Markdown text, headed by the caption.
    """
    lines = [f"### {table.caption}", "", "| " + " | ".join(table.columns) + " |"]
    lines.append("| " + " | ".join("---" for _ in table.columns) + " |")
    for row in table.rows:
        lines.append("| " + " | ".join(_md_cell(value) for value in row) + " |")
    return "\n".join(lines) + "\n"


def latex_escape(text: str) -> str:
    """Escape the characters LaTeX would otherwise interpret.

    Args:
        text: A rendered cell.

    Returns:
        The same text, safe inside a tabular cell. Venue names really do
        contain ``&`` -- "Robotics & Automation" -- so an unescaped table is
        one that fails to compile on a realistic corpus rather than a
        contrived one.
    """
    replacements = {
        "\\": r"\textbackslash{}",
        "&": r"\&",
        "%": r"\%",
        "$": r"\$",
        "#": r"\#",
        "_": r"\_",
        "{": r"\{",
        "}": r"\}",
        "~": r"\textasciitilde{}",
        "^": r"\textasciicircum{}",
    }
    return "".join(replacements.get(character, character) for character in text)


def to_latex(table: Table) -> str:
    """Render ``table`` as a LaTeX ``booktabs`` table.

    Args:
        table: The table to render.

    Returns:
        A complete ``table`` environment. ``booktabs`` rules only -- no
        vertical lines -- which is what the package is for and what a journal
        template expects.
    """
    column_spec = "l" * len(table.columns)
    lines = [
        r"\begin{table}[htbp]",
        r"\centering",
        f"\\caption{{{latex_escape(table.caption)}}}",
        f"\\label{{tab:{table.slug.replace('_', '-')}}}",
        f"\\begin{{tabular}}{{{column_spec}}}",
        r"\toprule",
        " & ".join(latex_escape(column) for column in table.columns) + r" \\",
        r"\midrule",
    ]
    lines.extend(
        " & ".join(latex_escape(_cell(value)) for value in row) + r" \\" for row in table.rows
    )
    lines.extend([r"\bottomrule", r"\end{tabular}", r"\end{table}"])
    return "\n".join(lines) + "\n"


def eligibility_criteria_table(project: Project) -> Table:
    """The eligibility criteria as a reader-checkable matrix.

    PRISMA 2020 item 5 requires the eligibility criteria to be reported. This
    renders them from ``criteria.yaml`` rather than from prose, so the table
    in the manuscript cannot drift from the criteria the engine actually
    applied.

    Args:
        project: The project whose criteria to tabulate.

    Returns:
        A criterion/value table, one row per declared restriction.
    """
    criteria = project.criteria
    rows: list[tuple[Any, ...]] = [
        ("Criteria version", criteria.version),
        ("Year range", f"{criteria.temporal.year_start}-{criteria.temporal.year_end}"),
        ("Languages", ", ".join(criteria.languages) or "(unrestricted)"),
        ("Document types", ", ".join(criteria.doc_types.include) or "(unrestricted)"),
        ("Subject areas", ", ".join(criteria.subject_areas) or "(unrestricted)"),
        (
            "Conference whitelist",
            ", ".join(criteria.doc_types.conference_whitelist) or "(unrestricted)",
        ),
    ]
    return Table(
        slug="eligibility_criteria",
        caption="Eligibility criteria applied by the automated filters",
        columns=("Criterion", "Value"),
        rows=tuple(rows),
    )


def top_venues_table(connection: duckdb.DuckDBPyConnection) -> Table:
    """The most frequent publication venues, after name normalisation.

    Args:
        connection: An open, read-only Layer 1 connection.

    Returns:
        Venue, type and record count, ordered by count then name so the
        ordering is total and does not depend on the engine's tie-breaking.
    """
    # ADR 0022 Decision 5: delegates to `bibliometrics.venues.top_venues`
    # (over `PrismaStage.RAW`, this table's historical scope -- it has never
    # filtered by PRISMA stage) rather than grouping by exact `v.name`
    # itself, and matches `numbers._venue_numbers`'s own re-pointing to the
    # same function -- so this table and `{{venues.top1.count}}` can never
    # disagree about what "a venue" is. `citation_statistics_table` already
    # avoids the equivalent drift for citations by reading `numbers` rather
    # than re-querying; this is the same principle one query earlier.
    #
    # `venue_type` is reported per normalised group: the single type when
    # every raw variant agrees, "mixed" when Scopus disagrees with itself.
    # Naming the disagreement is more useful to a reader than silently
    # picking one of the two -- see `bibliometrics/venues.py::_group_venues`.
    corpus = Corpus(connection)
    result = top_venues(corpus, stage=PrismaStage.RAW, top_n=TOP_N)
    return Table(
        slug="top_venues",
        caption=f"Top {TOP_N} venues by record count",
        columns=("Venue", "Type", "Records"),
        rows=tuple(
            (row["venue"], row["venue_type"], int(row["count"]))
            for row in result.data.iter_rows(named=True)
        ),
    )


def top_cited_table(connection: duckdb.DuckDBPyConnection) -> Table:
    """The most-cited records, by their latest citation snapshot.

    Args:
        connection: An open, read-only Layer 1 connection.

    Returns:
        Record id, year, title and citation count. The title is included
        because a table of ids is not something a reader can check.
    """
    # ADR 0022 Decision 5's principle, applied to the one citation number its
    # original re-pointing missed: Stage 10's numbers come from the
    # bibliometrics engine, not from a second query over the same rows.
    #
    # The two had already diverged. This query had no PRISMA-stage filter at
    # all, while `citation_distribution` respects the stage a caller asks for
    # -- so on a corpus whose screening has not run, the exported table
    # listed ten most-cited records beside a figure 6 whose bar panel was
    # empty. Same bundle, same corpus, no error, and no way for a reader to
    # tell which one answers "the most-cited papers in this review".
    #
    # `PrismaStage.RAW` preserves this function's historical, unfiltered
    # scope exactly, the way the venue re-pointing did -- the drift being
    # fixed is *two definitions*, not this table's choice of set.
    corpus = Corpus(connection)
    result = citation_distribution(corpus, stage=PrismaStage.RAW, top_n=TOP_N)
    return Table(
        slug="top_cited",
        caption=f"Top {TOP_N} most-cited records",
        columns=("Record", "Year", "Title", "Cited by"),
        # `head(TOP_N)` here rather than in the engine: `citation_distribution`
        # deliberately never truncates `data` to `top_n` (its docstring says
        # so), because the histogram panel needs every record. Selecting rows
        # off an already-sorted frame is not a computation.
        rows=tuple(
            (row["record_id"], int(row["year"]), row["title"], int(row["cited_by_count"]))
            for row in result.data.head(TOP_N).to_dicts()
        ),
    )


def citation_statistics_table(numbers: dict[str, Any]) -> Table:
    """Citation statistics, rendered from the numbers map.

    Built from ``numbers`` rather than from a second query on purpose: a
    table and a ``numbers.json`` entry that disagreed about the median would
    be exactly the drift this stage exists to prevent, and computing both
    from one source makes that disagreement impossible rather than unlikely.

    Args:
        numbers: The mapping from :func:`~prismabib.report.numbers.numbers_map`.

    Returns:
        A statistic/value table.
    """
    rows: list[tuple[Any, ...]] = [
        ("Records with a citation snapshot", numbers["citations.records_with_a_snapshot"]),
        ("Total citations", numbers["citations.total"]),
        ("Median citations", numbers["citations.median"]),
        ("Maximum citations", numbers["citations.max"]),
    ]
    return Table(
        slug="citation_statistics",
        caption="Citation statistics over the latest snapshot per record",
        columns=("Statistic", "Value"),
        rows=tuple(rows),
    )


_PROVENANCE_COLUMNS = tuple(
    f"{field}_{suffix}"
    for field in ("abstract", "authors", "affiliations", "keywords")
    for suffix in ("source", "level", "outcome", "payload_ref")
)


def _export_cell(name: str, value: Any) -> Any:
    """NULL as the empty string (never the text ``None``); an empty payload ref as ``unavailable``."""
    if value is None:
        return "unavailable" if name.endswith("_payload_ref") else ""
    return value


#: ADR 0050: how a citation-search registration was found. Exported only when the project has
#: one, so a project without citation searching exports the same bytes as before.
_CITATION_COLUMNS: tuple[str, ...] = ("route", "direction", "seed_record_id", "round", "source")


def records_provenance_table(connection: duckdb.DuckDBPyConnection) -> Table:
    """The records export: identifying columns plus the 16 provenance columns (ADR 0041 D3).

    With any citation-search registration (ADR 0050) the five citation columns follow.
    """
    row = connection.execute(
        "SELECT count(*) FROM registered_records WHERE route = 'citation_search'"
    ).fetchone()
    citation = _CITATION_COLUMNS if row is not None and row[0] else ()
    columns = ("record_id", "origin", "doi", "title", "year", *_PROVENANCE_COLUMNS, *citation)
    rows = connection.execute(
        f"SELECT {', '.join(columns)} FROM records_all ORDER BY record_id"
    ).fetchall()
    return Table(
        slug="records",
        caption="Records with per-field provenance",
        columns=columns,
        rows=tuple(
            tuple(_export_cell(n, v) for n, v in zip(columns, row, strict=True)) for row in rows
        ),
    )


def candidate_doi_corrections_table(project: Project) -> Table | None:
    """One row per candidate DOI correction (ADR 0051), oldest first; ``None`` when there is none.

    The export writes it only when the project has a correction, so a project without one
    exports byte for byte as before.
    """
    from prismabib.capture.candidates import CandidateLog

    log = CandidateLog(project.root / "decisions" / "candidates.jsonl")
    corrections = log.load_corrections()
    if not corrections:
        return None
    columns = ("candidate_id", "old_doi", "new_doi", "reviewer", "reason", "corrected_at")
    return Table(
        slug="candidate_doi_corrections",
        caption="Candidate DOI corrections",
        columns=columns,
        rows=tuple(
            (
                c.candidate_id,
                c.old_doi,
                c.new_doi,
                c.reviewer,
                c.reason,
                c.corrected_at.isoformat(),
            )
            for c in corrections
        ),
    )


def provenance_conflicts_table(connection: duckdb.DuckDBPyConnection) -> Table:
    """One row per ``provenance_conflicts`` row, open or resolved (ADR 0041 D2)."""
    columns = (
        "record_id",
        "field",
        "status",
        "resolved_side",
        "resolution_event_id",
        "scopus_level",
        "scopus_source",
        "scopus_payload_ref",
        "scopus_value",
        "openalex_payload_ref",
        "openalex_value",
    )
    rows = connection.execute(
        f"SELECT {', '.join(columns)} FROM provenance_conflicts ORDER BY record_id, field"
    ).fetchall()
    return Table(
        slug="provenance_conflicts",
        caption="Field provenance conflicts",
        columns=columns,
        rows=tuple(tuple("" if v is None else v for v in row) for row in rows),
    )


def build_tables(project: Project, numbers: dict[str, Any]) -> tuple[Table, ...]:
    """Every table this stage can generate, in a stable order.

    Args:
        project: The project to tabulate.
        numbers: The mapping from :func:`~prismabib.report.numbers.numbers_map`.

    Returns:
        The tables, ordered as a reader would meet them: what was eligible,
        then where the corpus was published, then how it is cited, then --
        for a project that has run ``prismabib fulltext`` and rebuilt its
        store -- the two Stage 6 full-text coverage tables (S06-AC3,
        ADR 0019), by resolver and by publisher, so an entitlement-driven
        skew is visible in the same exported bundle as everything else
        rather than requiring a separate tool. Both render with zero rows,
        never omitted, for a project that has not run full-text resolution
        yet -- an absent table would read as "no bias to report" rather
        than "not run".
    """
    # Local import: `prismabib.fulltext.coverage` imports `Table` from this module,
    # so importing it at module scope here would be a circular import at process
    # start. Deferred exactly the way `prismabib.store.load` defers its own import
    # of `prismabib.prisma.engine` for the same reason (see that module's
    # docstring) -- by the time `build_tables` is actually called, both modules are
    # already fully loaded.
    from prismabib.fulltext.coverage import coverage_tables

    connection = connect(project, read_only=True)
    try:
        coverage_by_resolver, coverage_by_publisher = coverage_tables(connection)
        return (
            eligibility_criteria_table(project),
            top_venues_table(connection),
            citation_statistics_table(numbers),
            top_cited_table(connection),
            coverage_by_resolver,
            coverage_by_publisher,
        )
    finally:
        connection.close()


__all__ = [
    "Table",
    "build_tables",
    "candidate_doi_corrections_table",
    "citation_statistics_table",
    "eligibility_criteria_table",
    "latex_escape",
    "to_csv",
    "to_latex",
    "to_markdown",
    "top_cited_table",
    "top_venues_table",
]
