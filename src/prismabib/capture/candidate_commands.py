"""``prismabib candidates add``: store Google Scholar rows the user pasted (ADR 0041, PR5).

Pure intake into the candidate log: no HTTP, no Scholar contact, and no ``records`` row.
DOI enrichment and registration are separate, later steps. ``prismabib candidates correct-doi``
(ADR 0051) replaces a stored DOI that is wrong, with a reason.
"""

from __future__ import annotations

import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import typer

from prismabib.capture.candidates import (
    CandidateEvent,
    CandidateLog,
    normalise_doi,
    parse_pasted_rows,
)
from prismabib.errors import ValidationError
from prismabib.project import Project

candidates_app = typer.Typer(
    name="candidates",
    help="Candidates pasted from Google Scholar (no network).",
    no_args_is_help=True,
)


@candidates_app.command("add")
def add(
    slug: Annotated[str, typer.Argument(help="Project slug.")],
    reviewer: Annotated[str, typer.Option("--reviewer", help="The named reviewer.")],
    file: Annotated[
        Path | None,
        typer.Option("--file", help="Read the pasted rows from this file instead of stdin."),
    ] = None,
    root: Annotated[Path | None, typer.Option("--root", "-r", show_default=False)] = None,
) -> None:
    """Add pasted ``title<TAB|,>year[<TAB|,>doi]`` rows as candidates (no network).

    Nothing is written unless every row parses.
    """
    # Imported here: cli.py imports this module to register the group.
    from prismabib.cli import _echo, _reporting_errors

    with _reporting_errors():
        if not reviewer.strip():
            raise ValidationError("--reviewer must not be blank")
        try:
            # utf-8-sig on both paths: a BOM must not turn the header into data, and stdin must
            # not follow the Windows code page.
            raw = file.read_bytes() if file else sys.stdin.buffer.read()
            text = raw.decode("utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            raise ValidationError(
                f"cannot read the pasted rows from {file or 'stdin'}: {exc}"
            ) from exc
        rows = parse_pasted_rows(text)
        if not rows:
            raise ValidationError("no rows to add: paste at least one 'title, year' line")
        project = Project.open(slug, root=root)
        log = CandidateLog(project.root / "decisions" / "candidates.jsonl")
        now = datetime.now(UTC)
        results = Counter(
            log.add(CandidateEvent.from_row(row, reviewer=reviewer, pasted_at=now)) for row in rows
        )
        _echo(
            f"added {results['added']}, enriched {results['enriched']}, "
            f"already present {results['already_present']}, conflict {results['conflict']}"
        )


@candidates_app.command("correct-doi")
def correct_doi(
    slug: Annotated[str, typer.Argument(help="Project slug.")],
    candidate_id: Annotated[str, typer.Argument(help="The candidate whose DOI is wrong.")],
    doi: Annotated[str, typer.Option("--doi", help="The correct DOI.")],
    reason: Annotated[str, typer.Option("--reason", help="Why the stored DOI is wrong.")],
    reviewer: Annotated[str, typer.Option("--reviewer", help="The named reviewer.")],
    root: Annotated[Path | None, typer.Option("--root", "-r", show_default=False)] = None,
) -> None:
    """Correct the stored DOI of a candidate (ADR 0051; no network).

    Refused while the candidate has an active registration: reverse the registration first.
    """
    # Imported here: cli.py imports this module to register the group.
    from prismabib.capture.registrations import correct_candidate_doi
    from prismabib.cli import _echo, _reporting_errors

    with _reporting_errors():
        new_doi = normalise_doi(doi)
        if new_doi is None:
            raise ValidationError("--doi must not be blank")
        project = Project.open(slug, root=root)
        log = CandidateLog(project.root / "decisions" / "candidates.jsonl")
        event = correct_candidate_doi(
            project,
            log,
            candidate_id=candidate_id,
            new_doi=new_doi,
            reviewer=reviewer,
            reason=reason,
        )
        _echo(f"corrected the DOI of {candidate_id}: {event.old_doi} -> {event.new_doi}")
