"""The PRISMA 2020 flow diagram, rendered from :class:`FlowCounts` alone.

BUILD_PLAN §Stage 10, acceptance criterion S10-AC4: *"The generated PRISMA
diagram's numbers equal ``FlowCounts`` by test assertion."* That is the whole
contract of this module, and it is why nothing here computes a count. Every
number on the diagram is read from a field; the renderer's only job is
placing them.

**Why hand-written SVG rather than a plotting library.** Two reasons, and the
second is the load-bearing one.

The diagram is boxes, arrows and text -- a plotting library buys nothing for
that shape. More importantly, a rasterised figure is not reproducible across
machines: PNG output embeds font metrics and library versions, so the same
counts render to different bytes on a different box. Stage 11's acceptance
criterion is that *a clean clone on a different machine reproduces the
export*, and a figure that cannot survive that is a figure that has to be
excluded from it. Text SVG with explicit geometry has no such dependency: the
same ``FlowCounts`` produces the same bytes anywhere, which is the property a
citable artefact needs.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Final
from xml.sax.saxutils import escape

if TYPE_CHECKING:
    from collections.abc import Sequence

    from prismabib.prisma.flow import FlowCounts
    from prismabib.source_mode import SourceMode

#: Geometry, in user units. Fixed rather than computed from text length: a
#: layout that depended on the rendered width of a label would depend on the
#: font, and this file exists partly to have no font dependency.
_BOX_WIDTH = 300
_GAP_Y = 42
_LEFT_X = 40
_TOP_Y = 40
_LINE_HEIGHT = 17
_BOX_PADDING_Y = 12
_CANVAS_WIDTH = 760


def _box_height(line_count: int) -> int:
    """The height a box needs to hold ``line_count`` lines of text.

    Args:
        line_count: How many text lines the box will contain.

    Returns:
        The rect height, in user units.

    A box was a fixed 64 units tall, sized by eye for the two- and three-line
    boxes that existed when this file was written. ADR 0016 gave the
    ``after-automated`` box six lines, and the centring arithmetic then put the
    first baseline *above* the rect and the last *below* it: the heading and
    the only non-zero exclusion count were drawn outside the box, struck
    through by the arrows. Every test still passed, because they assert on the
    ``<text>`` elements' content and a byte comparison against a file
    regenerated from the same renderer -- both blind to geometry.

    Deriving the height from the line count means a box cannot overflow no
    matter how many lines a future reason adds.
    """
    return _LINE_HEIGHT * (line_count - 1) + 2 * _BOX_PADDING_Y + _LINE_HEIGHT


#: Reason-key -> figure label. Duplicated deliberately from ``cli.py``'s own
#: table: ``report/`` is importable without the CLI, and the figure's wording
#: is a publication surface that should not change because a terminal string
#: was reworded.
_AUTOMATED_REASON_LABELS: Final[Mapping[str, str]] = {
    "year": "by publication year",
    "subject_area": "by subject area",
    "doc_type": "by document type",
    "venue": "by conference whitelist",
}


def _automated_reason_lines(counts: FlowCounts) -> list[str]:
    """One line per automated-exclusion reason, in precedence order.

    Args:
        counts: The flow counts being drawn.

    Returns:
        A line per reason, including reasons that excluded nothing. A reason
        omitted at zero would make "we did not filter on subject area" and "we
        filtered and it excluded nothing" look identical in the published
        figure, and those are different methodological claims. Order is the
        attribution order (ADR 0016), not alphabetical: a record is charged to
        the first criterion it fails, so "by subject area" means *passed the
        year test and failed this one*, which only the order conveys.
    """
    return [
        f"  {_AUTOMATED_REASON_LABELS[reason]}: {count}"
        for reason, count in counts.excluded_automated_by_reason.items()
    ]


def _identification_note(counts: FlowCounts) -> str:
    """The parenthetical on the "records removed before screening" box.

    Args:
        counts: The flow counts being rendered.

    Returns:
        A breakdown naming both removal reasons, matching equation 1's terms
        so a reader can check the subtraction against the diagram itself.
    """
    return (
        f"duplicates across searches: {counts.duplicates_across_searches}; "
        f"other reasons: {counts.removed_other_reasons}"
    )


def _fulltext_exclusion_note(counts: FlowCounts) -> str:
    """The reason breakdown on the full-text exclusion box.

    PRISMA 2020 requires full-text exclusions to be reported *with reasons*,
    which is why ``excluded_fulltext`` is a mapping rather than an integer.
    Reasons are emitted in sorted order so the diagram is a fixed function of
    the counts -- dict ordering is insertion order, and the insertion order
    here comes from a SQL result set.

    Args:
        counts: The flow counts being rendered.

    Returns:
        ``"CODE: n; CODE: n"``, or a placeholder when no full-text
        exclusions have been recorded.
    """
    if not counts.excluded_fulltext:
        return "no full-text exclusions recorded"
    return "; ".join(f"{code}: {n}" for code, n in sorted(counts.excluded_fulltext.items()))


def _box(x: int, y: int, lines: Sequence[str], *, box_id: str) -> str:
    """One labelled box.

    Args:
        x: Left edge.
        y: Top edge.
        lines: Text lines, rendered top-down and XML-escaped.
        box_id: Stable ``id`` attribute, so a test (or a reader) can address
            a specific box rather than matching on prose.

    Returns:
        SVG markup for the box and its text.
    """
    height = _box_height(len(lines))
    parts = [
        f'<g id="{escape(box_id)}">',
        (
            f'<rect x="{x}" y="{y}" width="{_BOX_WIDTH}" height="{height}" '
            'fill="#ffffff" stroke="#333333" stroke-width="1.5"/>'
        ),
    ]
    first_baseline = y + (height - _LINE_HEIGHT * (len(lines) - 1)) // 2 + 4
    for index, line in enumerate(lines):
        parts.append(
            f'<text x="{x + _BOX_WIDTH // 2}" y="{first_baseline + index * _LINE_HEIGHT}" '
            'text-anchor="middle" font-family="Helvetica, Arial, sans-serif" '
            f'font-size="12">{escape(line)}</text>'
        )
    parts.append("</g>")
    return "".join(parts)


def _arrow(x1: int, y1: int, x2: int, y2: int) -> str:
    """A single arrow between two points.

    Args:
        x1: Start x.
        y1: Start y.
        x2: End x.
        y2: End y.

    Returns:
        SVG markup for the line, with the shared arrowhead marker.
    """
    return (
        f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" '
        'stroke="#333333" stroke-width="1.5" marker-end="url(#arrow)"/>'
    )


def _plain_line(x1: int, y1: int, x2: int, y2: int) -> str:
    """A connector segment with no arrowhead (it joins a line that already has one)."""
    return f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="#333333" stroke-width="1.5"/>'


def _note_text(x: int, y: int, lines: Sequence[str]) -> str:
    """Footnote text lines, left-aligned, with no box."""
    return "".join(
        f'<text x="{x}" y="{y + index * _LINE_HEIGHT}" '
        'font-family="Helvetica, Arial, sans-serif" '
        f'font-size="12">{escape(line)}</text>'
        for index, line in enumerate(lines)
    )


def _other_methods_lines(counts: FlowCounts) -> list[str]:
    """The other-methods box (ADR 0033, ADR 0050).

    Without citation-search registrations the box is exactly as before. With them, one line per
    direction follows the total, and the manual line only when manual registrations exist.
    """
    backward = counts.registered_citation_backward
    forward = counts.registered_citation_forward
    lines = [f"Records identified from other methods (n = {counts.registered})"]
    manual_line = "reviewer registrations from a manual Google Scholar search"
    if not backward and not forward:
        return [*lines, manual_line]
    manual = counts.registered - backward - forward
    return [
        *lines,
        f"citation searching, backward (n = {backward})",
        f"citation searching, forward (n = {forward})",
        *([f"{manual_line} (n = {manual})"] if manual else []),
    ]


def _title_abstract_leftover(counts: FlowCounts, *, unsure_to_fulltext: bool) -> list[str]:
    """The title/abstract box's exclusion line(s).

    With ADR 0049's opt-in the leftover gets its own line: "undone or not yet screened"
    does not fit beside the exclusion count inside the box's fixed width.
    """
    excluded = f"excluded at title/abstract: {counts.excluded_title_abstract}"
    if unsure_to_fulltext:
        return [excluded, f"undone or not yet screened: {counts.unsure_title_abstract}"]
    return [f"{excluded}; unsure: {counts.unsure_title_abstract}"]


def flow_diagram_svg(
    counts: FlowCounts,
    *,
    title: str,
    orphaned_decisions: int = 0,
    mode: SourceMode = "scopus+openalex",
    unsure_to_fulltext: bool = False,
) -> str:
    """Render ``counts`` as a PRISMA 2020 flow diagram.

    Args:
        counts: The counts to render. Every number on the diagram comes from
            one of its fields; this function computes none of them, which is
            what makes S10-AC4 assertable rather than aspirational.
        title: The project title, placed above the diagram.
        orphaned_decisions: How many current decisions name a record outside
            ``S_raw`` (ADR 0033 §3), shown as a count beside the diagram. Not
            a :class:`FlowCounts` field and not an arithmetic term.
        mode: The project's source mode (ADR 0042). Only ``openalex`` changes the output, by
            naming OpenAlex in the identification box; both Scopus modes keep the Scopus label.
        unsure_to_fulltext: The project's ``manual_abstract.unsure_to_fulltext``
            (ADR 0049). On, the title/abstract leftover is labelled "undone or
            not yet screened", because a chosen unsure was forwarded.

    Returns:
        A complete SVG document as text. The same ``counts`` and ``title``
        always produce identical bytes -- no timestamps, no font metrics, no
        dictionary ordering (see :func:`_fulltext_exclusion_note`).
    """
    source = "OpenAlex" if mode == "openalex" else "Scopus"
    stages: list[tuple[str, list[str]]] = [
        (
            "identification",
            [f"Records identified from {source} (n = {counts.identified})"],
        ),
        (
            "removed-before-screening",
            [
                (
                    "Records removed before screening (n = "
                    f"{counts.duplicates_across_searches + counts.removed_other_reasons})"
                ),
                _identification_note(counts),
            ],
        ),
        (
            "after-automated",
            [
                f"Records after automated filters (n = {counts.after_automated})",
                f"excluded by automated filters: {counts.excluded_automated}",
                *_automated_reason_lines(counts),
            ],
        ),
        (
            "after-language",
            [
                f"Records screened (n = {counts.after_language})",
                f"excluded by language: {counts.excluded_language}",
            ],
        ),
        (
            "title-abstract",
            [
                f"Reports sought for retrieval (n = {counts.retrieved_fulltext})",
                # ADR 0049: drawn only when non-zero, like `registered`, so a project
                # without the opt-in renders the same bytes as before the field existed.
                *(
                    [f"of which unsure at title/abstract: {counts.unsure_forwarded_title_abstract}"]
                    if counts.unsure_forwarded_title_abstract
                    else []
                ),
                *_title_abstract_leftover(counts, unsure_to_fulltext=unsure_to_fulltext),
            ],
        ),
        (
            "fulltext",
            [
                f"Studies included in review (n = {counts.included})",
                f"unsure at full text: {counts.unsure_fulltext}",
                _fulltext_exclusion_note(counts),
            ],
        ),
    ]
    # ADR 0029 §3 / ADR 0033: "other methods" is a PARALLEL input (PRISMA 2020 draws it as a
    # second column), not a stage in the Scopus chain. Absent when nothing was registered, so a
    # Scopus-only project renders the same bytes as before the field existed (the ADRs do not
    # say whether it is drawn at zero).
    side_lines = _other_methods_lines(counts) if counts.registered else None

    body: list[str] = []
    y = _TOP_Y
    centre = _LEFT_X + _BOX_WIDTH // 2
    for index, (box_id, lines) in enumerate(stages):
        box_height = _box_height(len(lines))
        row_height = box_height
        body.append(_box(_LEFT_X, y, lines, box_id=box_id))
        if index == 0 and side_lines is not None:
            side_x = _LEFT_X + _BOX_WIDTH + 60
            side_centre = side_x + _BOX_WIDTH // 2
            side_height = _box_height(len(side_lines))
            row_height = max(box_height, side_height)
            body.append(_box(side_x, y, side_lines, box_id="identification-other-methods"))
            # Its own connector: down, then across to join the main arrow into the next stage.
            join_y = y + row_height + _GAP_Y // 2
            body.append(_plain_line(side_centre, y + side_height, side_centre, join_y))
            body.append(_plain_line(side_centre, join_y, centre, join_y))
        if index < len(stages) - 1:
            body.append(_arrow(centre, y + box_height, centre, y + row_height + _GAP_Y))
        y += row_height + _GAP_Y

    height = y + 20
    if orphaned_decisions:
        # A free-standing footnote: orphans are downstream of nothing, so no arrow.
        note_y = y - _GAP_Y + 30
        note = [
            f"Orphaned decisions (n = {orphaned_decisions})",
            "not counted above; see methods",
        ]
        body.append(f'<g id="orphaned-decisions">{_note_text(_LEFT_X, note_y, note)}</g>')
        height = note_y + _LINE_HEIGHT * len(note) + 20
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{_CANVAS_WIDTH}" height="{height}" '
        f'viewBox="0 0 {_CANVAS_WIDTH} {height}">'
        "<defs>"
        '<marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" '
        'markerHeight="6" orient="auto-start-reverse">'
        '<path d="M 0 0 L 10 5 L 0 10 z" fill="#333333"/>'
        "</marker>"
        "</defs>"
        f"<title>{escape(title)} — PRISMA 2020 flow</title>"
        f'<text x="{_LEFT_X}" y="24" font-family="Helvetica, Arial, sans-serif" '
        f'font-size="14" font-weight="bold">{escape(title)}</text>'
        f"{''.join(body)}"
        "</svg>\n"
    )


__all__ = ["flow_diagram_svg"]
