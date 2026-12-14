"""Unit tests for ``src/prismabib/cli.py`` (BUILD_PLAN Stage 11, line 1455).

These assert on rendered text, which §3.7.3 rule 8 otherwise discourages
("assert on domain objects, not on strings"). The exception it names --
"except in golden tests, where the rendering *is* the subject" -- is exactly
this module's situation: ``cli.py`` computes nothing, so its rendering is the
whole of its behaviour and there is no domain object downstream of it to
compare instead.

Nothing here monkeypatches a ``prismabib.*`` symbol (§3.7.3 rule 1). The
error-path tests raise real prismabib exceptions into the real handler, and
the progress-processor tests feed it real ``capture.*`` event dicts of the
shape ``capture/writer.py`` actually logs.
"""

from __future__ import annotations

import dataclasses
import re
from datetime import UTC, datetime

import pytest
import structlog
import typer
from typer.testing import CliRunner

import prismabib
from prismabib.capture.manifest import AbstractRunManifest, AbstractUnavailable
from prismabib.capture.progress import CaptureProgress
from prismabib.cli import (
    _drop_progress_events,
    _interrupted_message,
    _print_flow,
    _render_progress,
    _reporting_errors,
    _search_banner,
    _warn_if_inconsistent,
    app,
)
from prismabib.errors import ConfigError, QuotaExceededError
from prismabib.prisma.flow import FlowCounts

runner = CliRunner()

#: The subcommands Stage 11 line 1455 names *and* that have a tested
#: library function behind them today. `code` are named there too
#: and are deliberately not implemented (see the cli.py module docstring).
_IMPLEMENTED_COMMANDS = {"init", "search", "build", "flow", "enrich", "fulltext", "export", "fill"}
_IMPLEMENTED_COMMANDS |= {
    "register",
    "reverse",
    "registrations",
    "candidates",
    "cascade",
    "openalex",
    "openalex-search",
}
_IMPLEMENTED_COMMANDS |= {"manual-entry", "manual-reverse", "conflict-resolve", "conflict-reverse"}
_IMPLEMENTED_COMMANDS |= {"sources", "doctor", "credentials", "gui"}
_IMPLEMENTED_COMMANDS |= {"register-batch", "s2capture"}  # ADR 0050


def _counts(**overrides: object) -> FlowCounts:
    """A consistent :class:`FlowCounts` for rendering tests."""
    fields: dict[str, object] = {
        "identified": 1771,
        "duplicates_across_searches": 0,
        "removed_other_reasons": 0,
        "registered": 0,
        "registered_citation_backward": 0,
        "registered_citation_forward": 0,
        "excluded_automated": 412,
        # Sums to excluded_automated, which equation 5 checks -- so this fixture
        # cannot drift into an inconsistent shape without failing.
        "excluded_automated_by_reason": {
            "year": 300,
            "subject_area": 60,
            "doc_type": 40,
            "venue": 12,
        },
        "after_automated": 1359,
        "excluded_language": 27,
        "after_language": 1332,
        "excluded_title_abstract": 1000,
        "unsure_title_abstract": 32,
        "retrieved_fulltext": 300,
        "unsure_forwarded_title_abstract": 0,
        "excluded_fulltext": {"NOT_PRIMARY_RESEARCH": 40, "INACCESSIBLE": 10},
        "unsure_fulltext": 7,
        "included": 243,
    }
    fields.update(overrides)
    return FlowCounts(**fields)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Surface
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_cli__help__lists_every_implemented_command() -> None:
    result = runner.invoke(app, ["--help"])

    assert result.exit_code == 0
    assert set(typer.main.get_command(app).commands) == _IMPLEMENTED_COMMANDS  # type: ignore[attr-defined]


@pytest.mark.unit
@pytest.mark.parametrize("unbuilt", ["code"])
def test_cli__unbuilt_stage_command__is_absent_rather_than_a_stub(unbuilt: str) -> None:
    """A command whose backing stage does not exist must not exist either.

    ``export`` left this list at Stage 10, which is the point of the test:
    a command graduates by being implemented, never by being stubbed. ``code``
    waits for the taxonomy engine (Stage 8) -- "No such command" is honest,
    while a stub that accepts arguments and does nothing is indistinguishable
    from a working one until a researcher trusts its output.
    """
    result = runner.invoke(app, [unbuilt, "demo"])

    assert result.exit_code != 0
    assert unbuilt not in set(typer.main.get_command(app).commands)  # type: ignore[attr-defined]


@pytest.mark.unit
def test_cli__version_flag__reports_the_installed_version() -> None:
    result = runner.invoke(app, ["--version"])

    assert result.exit_code == 0
    assert result.stdout.strip() == f"prismabib {prismabib.__version__}"


# ---------------------------------------------------------------------------
# Error handling -- requirement 1: a known error never tracebacks
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_reporting_errors__known_error__prints_the_message_verbatim(
    capsys: pytest.CaptureFixture[str],
) -> None:
    message = (
        "criteria.yaml contains 1 key(s) prismabib does not understand:\n"
        "  - language is not a criteria.yaml key; did you mean 'languages'?\n"
        "    valid here: ['doc_types', 'languages']"
    )

    with pytest.raises(typer.Exit) as raised, _reporting_errors():
        raise ConfigError(message)

    captured = capsys.readouterr()
    assert raised.value.exit_code == 1
    assert message in captured.err
    assert "Traceback" not in captured.err


@pytest.mark.unit
def test_reporting_errors__known_error__names_the_exception_type(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(typer.Exit), _reporting_errors():
        raise ConfigError("boom")

    assert capsys.readouterr().err == "prismabib: ConfigError\nboom\n"


@pytest.mark.unit
def test_reporting_errors__quota_exceeded__says_the_run_is_saved_and_resumable(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(typer.Exit) as raised, _reporting_errors():
        raise QuotaExceededError("quota gone")

    err = capsys.readouterr().err
    assert raised.value.exit_code == 1
    assert err == (
        "prismabib: QuotaExceededError\nquota gone\n"
        "Everything fetched so far is saved. Re-run the same command after the quota "
        "resets to resume.\n"
    )


@pytest.mark.unit
def test_reporting_errors__other_known_error__has_no_resume_hint(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(typer.Exit), _reporting_errors():
        raise ConfigError("boom")

    assert "resume" not in capsys.readouterr().err


@pytest.mark.unit
def test_reporting_errors__unexpected_exception__is_left_to_traceback() -> None:
    with pytest.raises(RuntimeError, match="not a prismabib error"), _reporting_errors():
        raise RuntimeError("not a prismabib error")


# ---------------------------------------------------------------------------
# search progress -- requirement 4: progress, and visibly resumable
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_capture_progress__page_written__renders_a_progress_line() -> None:
    lines: list[str] = []
    render = _render_progress(lines.append)

    render(CaptureProgress("page", "20260115T090000Z-abcdef12", 1, 25, 1771))

    assert lines == ["  page 1 written -- 25 of 1,771 records captured, cursor saved"]


@pytest.mark.unit
def test_capture_progress__successive_pages__accumulate_records_captured() -> None:
    lines: list[str] = []
    render = _render_progress(lines.append)

    for done in range(1, 4):
        render(CaptureProgress("page", "r", done, 25 * done, 1771))

    assert lines[-1] == "  page 3 written -- 75 of 1,771 records captured, cursor saved"


@pytest.mark.unit
def test_capture_progress__resumed_run__says_the_pages_already_held_cost_no_quota() -> None:
    lines: list[str] = []
    render = _render_progress(lines.append)

    render(CaptureProgress("resumed", "20260115T090000Z-abcdef12", 40, 0, None))

    assert lines == [
        (
            "Resuming run 20260115T090000Z-abcdef12: 40 page(s) already in Layer 0, "
            "continuing from the saved cursor -- those pages are not re-fetched and "
            "cost no quota."
        )
    ]


@pytest.mark.unit
def test_capture_progress__started_and_sealed__render_their_lines() -> None:
    lines: list[str] = []
    render = _render_progress(lines.append)

    render(CaptureProgress("started", "r1", 0, 0, None))
    render(CaptureProgress("sealed", "r1", 3, 75, 75))

    assert lines == ["Run r1 started.", "Run r1 sealed; Layer 0 is now immutable."]


@pytest.mark.unit
def test_capture_progress__standard_page__does_not_claim_a_saved_cursor() -> None:
    lines: list[str] = []
    render = _render_progress(lines.append)

    render(CaptureProgress("page", "r", 1, 25, 1771, standard=True))

    assert lines == ["  page 1 written -- 25 of 1,771 records captured"]


@pytest.mark.unit
@pytest.mark.parametrize("standard", [False, True])
def test_search_wording__names_the_view_it_reads_in(standard: bool) -> None:
    banner = _search_banner("demo", standard=standard)
    assert ("STANDARD view (no cursor)" in banner) is standard
    assert ("cursor is saved" in banner) is not standard
    interrupted = _interrupted_message("demo", standard=standard)
    assert ("not sealed" in interrupted) is standard


@pytest.mark.unit
def test_capture_progress__progress_events__are_dropped_from_the_log_and_others_pass() -> None:
    with pytest.raises(structlog.DropEvent):
        _drop_progress_events(None, "info", {"event": "capture.page_written"})
    event = {"event": "scopus.quota", "remaining": 4999}

    assert _drop_progress_events(None, "info", dict(event)) == event


# ---------------------------------------------------------------------------
# flow rendering -- requirement 3: readable, with unsure and reason codes
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_print_flow__counts__reports_every_unsure_bucket(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _print_flow(_counts(), slug="demo")

    out = capsys.readouterr().out
    assert "  unsure or not yet screened                           32" in out
    assert "  unsure or not yet screened                            7" in out
    assert "never resolves to inclusion" in out
    assert "of which unsure" not in out


@pytest.mark.unit
def test_print_flow__unsure_to_fulltext_on__labels_the_forwarded_unsures(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """ADR 0049: the leftover is undone or unscreened, and the forwarded count is shown."""
    _print_flow(_counts(unsure_forwarded_title_abstract=40), slug="demo", unsure_to_fulltext=True)

    out = capsys.readouterr().out
    assert "  undone or not yet screened                           32" in out
    assert "  sought for full-text retrieval                      300" in out
    assert "      of which unsure at title/abstract                40" in out
    assert "unsure goes to full-text screening and stays in the queue" in out
    assert "  unsure or not yet screened                            7" in out  # full text


@pytest.mark.unit
@pytest.mark.parametrize(
    ("mode", "label", "command"),
    [
        ("scopus", "records identified (Scopus total_results)", "prismabib search"),
        ("scopus+openalex", "records identified (Scopus total_results)", "prismabib search"),
        ("openalex", "records identified (OpenAlex meta.count)", "prismabib openalex-search"),
    ],
)
def test_cli__flow_and_search_text__mode_aware(
    capsys: pytest.CaptureFixture[str], mode: str, label: str, command: str
) -> None:
    """ADR 0042 Verification 66: the identified label and the equation-1 guidance follow the mode."""
    _print_flow(_counts(), slug="demo", mode=mode)  # type: ignore[arg-type]
    printed = capsys.readouterr().out
    unbalanced = dataclasses.replace(_counts(), identified=_counts().identified + 1)
    _warn_if_inconsistent(unbalanced, mode=mode)  # type: ignore[arg-type]
    warned = capsys.readouterr().err

    assert f"  {label:<46}" in printed
    assert f"last `{command}` finished" in warned


@pytest.mark.unit
def test_print_flow__excluded_fulltext__breaks_down_by_reason_code_sorted(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _print_flow(_counts(), slug="demo")

    out = capsys.readouterr().out
    reason_lines = [line for line in out.splitlines() if "reason " in line]
    assert [line.split()[1] for line in reason_lines] == [
        "INACCESSIBLE",
        "NOT_PRIMARY_RESEARCH",
    ]
    assert "reason INACCESSIBLE" in out
    assert "10" in reason_lines[0]


@pytest.mark.unit
def test_print_flow__no_fulltext_exclusions__says_so_instead_of_printing_an_empty_dict(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _print_flow(_counts(excluded_fulltext={}, unsure_fulltext=57), slug="demo")

    out = capsys.readouterr().out
    assert "(no full-text exclusion reason codes logged)" in out
    assert "{" not in out


@pytest.mark.unit
def test_print_flow__large_counts__are_thousands_separated_not_repr(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _print_flow(_counts(), slug="demo")

    out = capsys.readouterr().out
    assert "1,771" in out
    assert "FlowCounts(" not in out


def _abstract_manifest(
    *,
    records_requested: int,
    records_fetched: int,
    unavailable: list[AbstractUnavailable],
) -> AbstractRunManifest:
    """A minimal :class:`AbstractRunManifest` for rendering tests (helper, not a test)."""
    return AbstractRunManifest(
        run_id="20260901T000000Z-deadbeef",
        started_at=datetime(2026, 9, 1, tzinfo=UTC),
        finished_at=datetime(2026, 9, 1, tzinfo=UTC),
        endpoint="https://api.elsevier.com/content/abstract/eid/{scopus_id}",
        view="FULL",
        source_run_ids=["20260826T064957Z-63236ef3"],
        missing_source_payload_files=[],
        records_requested=records_requested,
        records_fetched=records_fetched,
        unavailable=unavailable,
        payload_files=["abstracts-0000.jsonl"],
        payload_sha256="0" * 64,
        client_version="test",
        criteria_version="1.0.0",
    )


@pytest.mark.unit
def test_print_abstract_manifest__sealed_run_with_unavailable_records__is_not_called_unsealed() -> (
    None
):
    """A withdrawn record must not make a finished run look interrupted.

    ``records_fetched < records_requested`` is true of every *sealed* run that
    met a withdrawn (404) or unentitled (403) record, which is ordinary. Using
    it as the seal test told the reader to re-run a completed enrichment --
    paying a second time, against a weekly quota, for work already done.

    A record is accounted for whether it was fetched or recorded unavailable.
    """
    from prismabib.cli import _print_abstract_manifest

    manifest = _abstract_manifest(
        records_requested=100,
        records_fetched=97,
        unavailable=[
            AbstractUnavailable(record_id=f"scopus:2-s2.0-{n}", http_status=404, reason="not_found")
            for n in range(3)
        ],
    )

    result = runner.invoke(app, ["--help"])  # keep typer's context happy
    assert result.exit_code == 0

    import io
    from contextlib import redirect_stdout

    buffer = io.StringIO()
    with redirect_stdout(buffer):
        _print_abstract_manifest(manifest, slug="demo")
    output = buffer.getvalue()

    assert "Run sealed" in output
    assert "UNSEALED" not in output
    assert "unavailable" in output


@pytest.mark.unit
def test_print_abstract_manifest__budget_stopped_run__is_called_unsealed() -> None:
    """The control: a genuinely short run must still say so.

    Without it, a seal test that always said "sealed" would satisfy the test
    above while hiding the state that actually needs a re-run.
    """
    import io
    from contextlib import redirect_stdout

    from prismabib.cli import _print_abstract_manifest

    manifest = _abstract_manifest(records_requested=100, records_fetched=40, unavailable=[])

    buffer = io.StringIO()
    with redirect_stdout(buffer):
        _print_abstract_manifest(manifest, slug="demo")

    assert "UNSEALED" in buffer.getvalue()


#: The automated-exclusion lines ``_print_flow`` must produce for ``_counts()``,
#: written out as literals.
#:
#: Deriving them from ``_AUTOMATED_REASON_LABELS`` or from
#: ``AUTOMATED_EXCLUSION_PRECEDENCE`` is what the first version of this test did,
#: and swapping two entries in that table still passed: the expectation was
#: restating the thing under test, so it agreed with itself. A restated constant
#: cannot catch a change in what it restates. These strings and numbers are
#: therefore transcribed by hand from ``_counts()`` and from what the label
#: should say, and a label change must be made here too -- deliberately.
_EXPECTED_AUTOMATED_LINES = [
    ("by publication year", 300),
    ("by subject area", 60),
    ("by document type", 40),
    ("by conference whitelist", 12),
]


@pytest.mark.unit
def test_print_flow__automated_exclusions__each_count_under_its_own_label(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Each automated-exclusion count is printed under its own reason label, in order.

    ``_counts()``'s reason values are pairwise distinct (300/60/40/12), so this
    pins *identity*, not just presence: swapping two entries in
    ``_AUTOMATED_REASON_LABELS`` left all 813 tests green before this existed,
    and ``prismabib flow`` then reported the 300 records excluded by the year
    window under the subject-area label -- the precise claim ADR 0016 was
    written to make checkable, inverted.

    Order is asserted because under precedence "by subject area" means *passed
    the year test and failed this one*; the order is what makes the number mean
    that.
    """
    _print_flow(_counts(), slug="demo")

    out = capsys.readouterr().out
    printed = [
        (label, count)
        for label, count in _EXPECTED_AUTOMATED_LINES
        if re.search(rf"{re.escape(label)}\s+{count:,}(?!\d)", out)
    ]

    assert printed == _EXPECTED_AUTOMATED_LINES, (
        "an automated-exclusion count is missing, or printed under the wrong label; "
        f"output was:\n{out}"
    )
    assert sum(count for _, count in _EXPECTED_AUTOMATED_LINES) == _counts().excluded_automated
