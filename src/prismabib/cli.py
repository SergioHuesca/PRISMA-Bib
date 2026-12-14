"""The ``prismabib`` command-line wrapper (BUILD_PLAN Stage 11, line 1455).

BUILD_PLAN names six non-interactive subcommands -- ``init | search | build |
flow | code | export``. Four of them are implemented here. ``code`` and
``export`` are **deliberately absent** until Stages 8 and 10 build the taxonomy
and reporting layers behind them: a subcommand that exists, accepts its
arguments, and then does nothing real is indistinguishable from a working one
at the point where it matters (a shell script, a methods section, a new user's
first hour), and that is precisely how ``README.md`` came to instruct people to
run a ``prismabib init`` that did not exist. An absent command fails with
"No such command", which is honest; a stub does not.

**Every command here is a thin wrapper.** No decision, no arithmetic, and no
filesystem layout knowledge lives in this module -- each subcommand resolves a
:class:`~prismabib.project.Project`, calls exactly one already-tested library
function, and renders the result. That is a deliberate constraint: anything
this module computed itself would be a second implementation of a number that
§1.4 requires to have exactly one, and it would be a copy that the notebook
path never exercises.

**Errors.** Every exception prismabib raises on purpose descends from
:class:`~prismabib.errors.PrismabibError` (``ConfigError``, ``StoreError``,
``LogError``, ``ValidationError``, the ``SourceError`` family including
``EntitlementError`` and ``QuotaExceededError``, and
:class:`~prismabib.capture.writer.SealedRunError`, which subclasses
``PrismabibError`` directly rather than sitting in the §3.3 tree). Those are
caught here and printed **verbatim** with a non-zero exit -- verbatim because
the library's messages are written to be acted on (which file, which key, which
variable, what to do next), and re-wrapping or truncating them into a tidy
one-liner would throw away the only part a researcher can use. Anything that is
*not* a ``PrismabibError`` is left to traceback: an unexpected exception is a
bug, and a bug that prints one polite line is a bug nobody can report.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Final, NoReturn, cast

import structlog
import typer
from structlog.typing import EventDict, WrappedLogger

from prismabib import __version__
from prismabib.capture.candidate_commands import candidates_app
from prismabib.capture.candidates import CandidateLog
from prismabib.capture.cascade_commands import cascade as _cascade_command
from prismabib.capture.cascade_commands import openalex as _openalex_command
from prismabib.capture.enrich import capture_abstracts
from prismabib.capture.manifest import AbstractRunManifest, RunManifest
from prismabib.capture.manual_commands import register_manual_commands
from prismabib.capture.openalex_search_commands import openalex_search as _openalex_search_command
from prismabib.capture.paging import SplitPlan
from prismabib.capture.progress import CaptureProgress
from prismabib.capture.registrations import (
    REVERSAL_REASONS,
    MatchRule,
    active_registrations,
    load_registration_events,
    register_candidate,
    reverse_registration,
)
from prismabib.capture.search_cap import SearchStoppedError, refuse_cap_on_complete
from prismabib.capture.search_plan import dry_run_plan, format_plan
from prismabib.capture.search_run import run_search
from prismabib.capture.search_standard import standard_summary
from prismabib.capture.writer import check_search_can_start
from prismabib.config import ProjectsRootSettings
from prismabib.credentials import credentials_app, openalex_key_missing
from prismabib.errors import (
    ConfigError,
    LogError,
    PrismabibError,
    QuotaExceededError,
    ValidationError,
)
from prismabib.fulltext.run import FullTextRunSummary, run_fulltext_resolution
from prismabib.gui.launch import register_gui_command
from prismabib.onboarding import (
    create_project,
    next_steps,
    not_sure_notes,
    parse_access_answer,
    source_mode_from_answer,
)
from prismabib.prisma.flow import FlowCounts, compute_flow_counts
from prismabib.prisma.orphans import project_orphaned_decisions
from prismabib.project import Project
from prismabib.report.export import ExportResult, export_project
from prismabib.report.fill import fill_manuscript
from prismabib.report.methods import orphaned_decisions_text
from prismabib.screening.standard_warnings import screening_warnings, warning_lines
from prismabib.search_view import SearchView, is_standard, search_view
from prismabib.source_commands import register_source_commands
from prismabib.source_mode import SourceMode, git_user_name, require_command
from prismabib.store.load import StoreStats, build_store

#: Exit status for a *known* failure -- any :class:`PrismabibError`. One code
#: for all of them on purpose: the message is what tells a human which failure
#: this was, and a per-exception code table would be a second, unversioned
#: contract that nothing in BUILD_PLAN asks for.
_EXIT_KNOWN_ERROR = 1

#: Exit status for an interrupted ``search`` (128 + SIGINT, the shell
#: convention). Distinct from ``_EXIT_KNOWN_ERROR`` because an interrupted
#: capture is not a failed one: Layer 0 keeps every page already written.
_EXIT_INTERRUPTED = 130

app = typer.Typer(
    name="prismabib",
    help=(
        "Reproducible PRISMA + bibliometric review pipeline.\n\n"
        "Run the four non-interactive steps in order:\n\n"
        "  1. init   -- create projects/<slug>/ and the two files you edit\n"
        "  2. search -- capture Scopus into the immutable Layer 0 archive\n"
        "  3. build  -- (re)build the Layer 1 DuckDB store from Layer 0\n"
        "  4. flow   -- print the PRISMA 2020 flow counts\n\n"
        "Screening itself is notebook-only (BUILD_PLAN Stage 7): decisions are "
        "human events, and a CLI is the wrong place to make them."
    ),
    no_args_is_help=True,
    add_completion=False,
)

app.add_typer(candidates_app)
app.command("cascade")(_cascade_command)
app.command("openalex")(_openalex_command)
app.command("openalex-search")(_openalex_search_command)
register_manual_commands(app)
register_source_commands(app)
app.add_typer(credentials_app)

_ROOT_OPTION = typer.Option(
    "--root",
    "-r",
    help=(
        "Projects root to resolve <slug> under. Defaults to PRISMABIB_PROJECTS_ROOT "
        "from the environment or .env (itself defaulting to ./projects)."
    ),
    show_default=False,
)
register_gui_command(app, _ROOT_OPTION)  # after the option: the gui command reuses it


def _echo(line: str = "") -> None:
    """Write one line to stdout -- the command's actual result.

    Args:
        line: The text to write. Never wrapped or re-flowed.
    """
    typer.echo(line)


def _echo_err(line: str = "") -> None:
    """Write one line to stderr -- progress, warnings, and errors.

    Kept off stdout so that ``prismabib flow demo > flow.txt`` captures the
    numbers and nothing else.

    Args:
        line: The text to write. Never wrapped or re-flowed.
    """
    typer.echo(line, err=True)


_QUOTA_RESUME_HINT: Final = (
    "Everything fetched so far is saved. Re-run the same command after the quota resets to resume."
)


def _fail(exc: PrismabibError) -> NoReturn:
    """Report a known prismabib failure and exit non-zero, with no traceback.

    Args:
        exc: The exception to report. Its ``str()`` is printed **verbatim**,
            including newlines -- several of these messages are deliberately
            multi-line (``criteria.yaml``'s unknown-key report, for one) and
            re-wrapping them would destroy the structure that makes them
            readable.

    Raises:
        typer.Exit: Always, with status :data:`_EXIT_KNOWN_ERROR`.
    """
    # The class name is included because the taxonomy is meaningful to anyone
    # reading the docs or filing an issue -- an EntitlementError and a
    # QuotaExceededError call for completely different responses, and §3.3
    # exists so that distinction survives to the surface.
    _echo_err(f"prismabib: {type(exc).__name__}")
    _echo_err(str(exc))
    if isinstance(exc, QuotaExceededError) and not isinstance(exc, SearchStoppedError):
        # search saves per page (cursor.json), enrich per batch and fulltext per
        # record (progress.json); the interrupted run stays unsealed and resumes.
        # A STANDARD search stop words its own consequence (counting, dry run, plan).
        _echo_err(_QUOTA_RESUME_HINT)
    raise typer.Exit(code=_EXIT_KNOWN_ERROR)


@contextmanager
def reporting_errors() -> Iterator[None]:
    """Turn any :class:`PrismabibError` raised inside into a clean CLI failure.

    Yields:
        ``None``; the block runs with prismabib's own exception types handled.

    Raises:
        typer.Exit: If the block raises a :class:`PrismabibError`. Every other
            exception propagates untouched, traceback and all -- see the module
            docstring.
    """
    try:
        yield
    except PrismabibError as exc:
        _fail(exc)


#: The name the command modules import; ``reporting_errors`` is the public one.
_reporting_errors = reporting_errors


def _version_callback(value: bool) -> None:
    """Print the version and exit, for ``prismabib --version``.

    Args:
        value: Whether the flag was given.

    Raises:
        typer.Exit: If ``value`` is true, after printing.
    """
    if value:
        _echo(f"prismabib {__version__}")
        raise typer.Exit()


@app.callback()
def _app_callback(
    # The body never reads `version`; its eager callback does, and then exits. Ruff
    # does not flag it (a docstring-only body is exempt from ARG), so no noqa here.
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            callback=_version_callback,
            is_eager=True,
            help="Show the installed prismabib version and exit.",
        ),
    ] = False,
) -> None:
    """Root callback; exists only to hang ``--version`` off the app."""


# ---------------------------------------------------------------------------
# init
# ---------------------------------------------------------------------------


class _Sources(StrEnum):
    """The three values of ``--sources`` (ADR 0042); the strings are the ``[sources] mode`` values."""

    openalex = "openalex"
    scopus = "scopus"
    both = "scopus+openalex"


class _Views(StrEnum):
    """The two values of ``--search-view``; the strings are the ``[search] view`` values."""

    complete = "COMPLETE"
    standard = "STANDARD"


def _view_value(view: _Views | None) -> SearchView | None:
    return None if view is None else view.value


def _check_view_of_existing(project: Project, asked: _Views | None) -> None:
    """``init`` never rewrites a project: a Search view that contradicts the recorded one is refused."""
    recorded = search_view(project)
    if asked is not None and asked.value != recorded:
        raise ConfigError(
            f"Project {project.slug!r} has Search view {recorded}, not {asked.value}. `init` "
            "never rewrites a project; edit [search] in project.toml before the first search "
            "is sealed."
        )


def _echo_standard_view(project: Project) -> None:
    """Name the Search view at ``init`` only when it is not the default (no new line for COMPLETE)."""
    if is_standard(project):
        _echo("Search view: STANDARD (fixed once a search is sealed; edit [search] before that)")


def _stdin_is_tty() -> bool:
    """Whether ``init`` may ask questions (ADR 0042 Decision 2); a seam for tests."""
    return sys.stdin.isatty()


def _parse_access_answer(text: str) -> str:
    """Normalise an answer to the access question; anything else makes click ask again."""
    try:
        return parse_access_answer(text)
    except ValidationError as exc:
        raise typer.BadParameter(str(exc)) from exc


def _choose_source_mode(sources: _Sources | None) -> tuple[SourceMode, bool]:
    """The mode for a new project and whether the owner answered "not sure".

    ``--sources``, else the question, else a refusal. Nothing is printed here: the caller prints
    the "not sure" notes only after the project has been created.
    """
    if sources is not None:
        return sources.value, False
    if not _stdin_is_tty():
        raise ValidationError(
            "A new project needs --sources {openalex,scopus,scopus+openalex}: there is no "
            "terminal to ask 'Do you have access to Scopus?', and the answer is never "
            "defaulted. Nothing was written."
        )
    # No default: the question has no default answer, and click asks again until y, n or s.
    access = typer.prompt(
        "Do you have access to Scopus? [y/n/not sure]", value_proc=_parse_access_answer
    )
    if access != "yes":
        return source_mode_from_answer(access), access == "not sure"
    fill = typer.confirm("Also fill missing fields of Scopus records from OpenAlex?", default=True)
    return source_mode_from_answer(access, fill_gaps=fill), False


def _choose_actor(actor: str | None) -> str:
    """The named person for the first event: ``--actor``, else ``git config user.name``."""
    name = (actor or "").strip() or git_user_name()
    if name:
        return name
    if _stdin_is_tty():
        name = str(typer.prompt("Your name (recorded as the actor of this choice)")).strip()
        if name:
            return name
    raise ValidationError(
        "A new project needs a named actor for its first source-mode event: pass --actor NAME "
        "or set `git config user.name`. Nothing was written."
    )


@app.command()
def init(
    slug: Annotated[str, typer.Argument(help="Project slug; also the directory name.")],
    title: Annotated[
        str,
        typer.Option(
            "--title", "-t", help="Human-readable project title, written into project.toml."
        ),
    ] = "Untitled review",
    sources: Annotated[
        _Sources | None,
        typer.Option(
            "--sources",
            help=(
                "Source mode of a NEW project; asked interactively when omitted, required "
                "without a terminal. On an existing project it is only checked."
            ),
            show_default=False,
        ),
    ] = None,
    actor: Annotated[
        str | None,
        typer.Option(
            "--actor",
            help="Who made the source-mode choice (default: git config user.name). New projects only.",
            show_default=False,
        ),
    ] = None,
    search_view_option: Annotated[
        _Views | None,
        typer.Option(
            "--search-view",
            help=(
                "Search view of a NEW project: COMPLETE (default) or STANDARD (scopus+openalex "
                "only). Fixed once a search is sealed."
            ),
            show_default=False,
        ),
    ] = None,
    root: Annotated[Path | None, _ROOT_OPTION] = None,
) -> None:
    """Create projects/<slug>/ and tell you which two files to edit next.

    Idempotent: re-running never overwrites project.toml, criteria.yaml, or
    decisions.jsonl -- those hold hand-written methodology and human labour.
    A new project records its source mode (ADR 0042) in project.toml.
    """
    with _reporting_errors():
        # The root is resolved here and passed in explicitly, rather than letting
        # Project.init resolve `None` itself, so that "did this already exist?"
        # is asked about exactly the directory init then writes to. It is asked
        # *before* init because init is idempotent and silent about which
        # happened: telling a returning user "created" when nothing was created,
        # and pointing them at a template they filled in months ago, is the kind
        # of small lie that makes a tool untrustworthy.
        projects_root = root if root is not None else ProjectsRootSettings().prismabib_projects_root
        existed = (projects_root / slug / "project.toml").is_file()
        mode: SourceMode | None = None
        not_sure = False
        actor_name: str | None = None
        if existed:
            # Never prompts and never refuses for a missing flag; only a contradiction is refused.
            recorded = Project(slug=slug, root=projects_root / slug).source_mode
            if sources is not None and sources.value != recorded:
                raise ConfigError(
                    f"Project {slug!r} is in sources mode {recorded!r}, not {sources.value!r}. "
                    f"`init` never rewrites a project; to change the mode run "
                    f"`prismabib sources {slug} --set {sources.value} --actor NAME`."
                )
            _check_view_of_existing(
                Project(slug=slug, root=projects_root / slug), search_view_option
            )
        else:
            mode, not_sure = _choose_source_mode(sources)
            actor_name = _choose_actor(actor)
        if mode is not None:
            project = create_project(
                slug,
                title=title,
                root=projects_root,
                source_mode=mode,
                reviewer=actor_name or "",
                search_view=_view_value(search_view_option),
            )
        else:
            project = Project.init(slug, title=title, root=projects_root)

        _echo(f"{'Reused' if existed else 'Created'} project {slug!r} at {project.root}")
        if mode is not None:
            _echo(
                f"Sources mode: {mode} (recorded by {actor_name}; change it with `prismabib sources`)"
            )
        _echo_standard_view(project)
        if not_sure:
            for note in not_sure_notes(slug):
                _echo(note)
        for line in next_steps(
            slug,
            project.root,
            mode=project.source_mode,
            existed=existed,
            key_missing=openalex_key_missing(),
        ):
            _echo(line)


# ---------------------------------------------------------------------------
# search
# ---------------------------------------------------------------------------


def _render_progress(emit: Callable[[str], None]) -> Callable[[CaptureProgress], None]:
    """Turn the capture's progress callback into the human progress lines of ``search``.

    The callback (:class:`~prismabib.capture.progress.CaptureProgress`) is the one source of
    progress; this only words it.

    Args:
        emit: Where to write each progress line (stderr in practice; a list's ``append`` in tests).

    Returns:
        The ``on_progress`` callback to pass to ``capture_search``.
    """

    def render(progress: CaptureProgress) -> None:
        if progress.event == "started":
            emit(f"Run {progress.run_id} started.")
        elif progress.event == "resumed" and progress.standard:
            emit(
                f"Resuming run {progress.run_id}: {progress.pages_done} page(s) already in "
                "Layer 0 -- they are not read again."
            )
        elif progress.event == "resumed":
            emit(
                f"Resuming run {progress.run_id}: {progress.pages_done} page(s) already in "
                "Layer 0, continuing from the saved cursor -- those pages are not "
                "re-fetched and cost no quota."
            )
        elif progress.event == "page":
            total = progress.total_results
            seen = f"{progress.records_seen:,}" + (f" of {total:,}" if total is not None else "")
            tail = "" if progress.standard else ", cursor saved"
            emit(f"  page {progress.pages_done} written -- {seen} records captured{tail}")
        else:
            emit(f"Run {progress.run_id} sealed; Layer 0 is now immutable.")

    return render


_PROGRESS_EVENTS = frozenset(
    {"capture.run_started", "capture.run_resumed", "capture.page_written", "capture.run_sealed"}
)


def _drop_progress_events(
    _logger: WrappedLogger, _method_name: str, event_dict: EventDict
) -> EventDict:
    """Structlog processor: keep the events the progress lines already say out of the log stream.

    Raises:
        structlog.DropEvent: For one of the four ``capture.*`` progress events.
    """
    if event_dict.get("event") in _PROGRESS_EVENTS:
        raise structlog.DropEvent
    return event_dict


@contextmanager
def _capture_progress(emit: Callable[[str], None]) -> Iterator[Callable[[CaptureProgress], None]]:
    """Silence the ``capture.*`` log events for the block and yield the progress callback.

    Args:
        emit: Where progress lines are written.

    Yields:
        The ``on_progress`` callback for ``capture_search``.
    """
    previous = list(structlog.get_config()["processors"])
    structlog.configure(processors=[_drop_progress_events, *previous])
    try:
        yield _render_progress(emit)
    finally:
        # Restored even on failure: structlog's configuration is process-global,
        # and a CLI that left a processor behind would corrupt the logging of
        # anything sharing the interpreter (notably a test session).
        structlog.configure(processors=previous)


@app.command()
def search(
    slug: Annotated[str, typer.Argument(help="Project slug to capture into.")],
    root: Annotated[Path | None, _ROOT_OPTION] = None,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help=(
                "STANDARD projects only: count the query by year, print the parts and the "
                "planned requests per pass, and write nothing. Sends counting requests only."
            ),
        ),
    ] = False,
    scopus_budget: Annotated[
        int | None,
        typer.Option(
            "--scopus-budget",
            min=1,
            help=(
                "STANDARD projects only: stop this call before a request once this many HTTP "
                "responses were received, counting requests included. Every response counts, "
                "retries included, so a retried request can overshoot the cap by at most 4. "
                "A stop keeps the work, exits non-zero, and the search can resume."
            ),
        ),
    ] = None,
) -> None:
    """Run (or resume) the Scopus capture into the immutable Layer 0 archive.

    Long-running and it spends your weekly Scopus quota. In the COMPLETE Search
    view, interrupting is safe: every page is written to disk as it arrives and
    a cursor is saved after each one, so re-running this command resumes from
    the last page written instead of re-fetching it. In the STANDARD view
    (no cursor) the query is split by year, counted, and each part is read by
    offset; the run is sealed only when it reaches the API's own total.
    """
    with _reporting_errors():
        project = Project.open(slug, root=root)
        require_command(project, "search")  # before the banner: a refusal must not say "Capturing"
        refuse_cap_on_complete(scopus_budget, search_view(project))
        if dry_run:
            for line in format_plan(*dry_run_plan(project, max_requests=scopus_budget)):
                _echo(line)
            return
        check_search_can_start(project)  # every refusal that needs no request comes first
        standard = is_standard(project)

        _echo_err(f"Capturing Scopus for project {slug!r} into {project.raw_dir}")
        _echo_err(_search_banner(slug, standard=standard))
        _echo_err()

        try:
            with _capture_progress(_echo_err) as on_progress:
                manifest = run_search(
                    project, on_progress=on_progress, on_plan=_echo_plan, max_requests=scopus_budget
                )
        except KeyboardInterrupt:
            _echo_err()
            _echo_err(_interrupted_message(slug, standard=standard))
            raise typer.Exit(code=_EXIT_INTERRUPTED) from None

        _echo_err()
        _print_manifest(manifest, slug=slug, raw_dir=project.raw_dir)


def _search_banner(slug: str, *, standard: bool) -> str:
    """What ``search`` says before it spends quota, in the project's Search view."""
    if standard:
        return (
            "This spends weekly Scopus API quota, in the STANDARD view (no cursor): the query is "
            "counted by year, the plan is printed, then each part is read by offset. The run is "
            "sealed only when it reaches the API's own total; otherwise it stays unsealed."
        )
    return (
        "This spends weekly Scopus API quota. Every page is persisted as it arrives "
        "and a cursor is saved after each one, so Ctrl-C loses nothing: re-run "
        f"`prismabib search {slug}` to resume from the last page written."
    )


def _echo_plan(plan: SplitPlan) -> None:
    for line in format_plan(plan):
        _echo_err(line)
    _echo_err()


def _interrupted_message(slug: str, *, standard: bool) -> str:
    if standard:
        return (
            "Interrupted. Every page already read is in Layer 0 and the run is not sealed -- "
            f"re-run `prismabib search {slug}` to resume it: the query is counted again, then "
            "reading continues at the next unread page."
        )
    return (
        "Interrupted. Every page already fetched is in Layer 0 and the cursor is "
        f"saved -- re-run `prismabib search {slug}` to continue from there."
    )


def _print_manifest(manifest: RunManifest, *, slug: str, raw_dir: Path) -> None:
    """Print the sealed run's manifest as a short provenance summary.

    Args:
        manifest: The manifest the search returned.
        slug: The project slug, used for the next-step hint.
        raw_dir: The project's Layer 0 directory.
    """
    _echo(f"Run {manifest.run_id} sealed at {raw_dir / manifest.run_id}")
    _echo(f"  query          {manifest.query}")
    _echo(f"  view           {manifest.view}")
    _echo(f"  total_results  {manifest.total_results:,}  (the PRISMA 'identified' count)")
    _echo(f"  pages          {manifest.pages_fetched:,}")
    _echo(f"  payload_sha256 {manifest.payload_sha256}")
    _echo(f"  client_version {manifest.client_version}")
    _echo(f"  criteria       {manifest.criteria_version}")
    if manifest.view == "STANDARD":
        for line in standard_summary(raw_dir / manifest.run_id):
            _echo(f"  {line}")
    _echo()
    _echo(f"Next: prismabib build {slug}")


# ---------------------------------------------------------------------------
# build
# ---------------------------------------------------------------------------


#: How many skipped-entry references ``prismabib build`` names before it says
#: "and N more". The full list is in the store's ``malformed_entries`` table.
_MAX_LISTED_MALFORMED_ENTRIES: Final = 5


@app.command()
def build(
    slug: Annotated[str, typer.Argument(help="Project slug whose store to build.")],
    rebuild: Annotated[
        bool,
        typer.Option(
            "--rebuild",
            help=(
                "Delete and rebuild the store from Layer 0. Without it, an existing "
                "store is reused as-is and no Layer 0 run captured since is loaded."
            ),
        ),
    ] = False,
    root: Annotated[Path | None, _ROOT_OPTION] = None,
) -> None:
    """(Re)build the Layer 1 DuckDB store from the Layer 0 archive.

    The store is derived data: deleting it and running this again loses
    nothing. Layer 0 is the archive of record.
    """
    with _reporting_errors():
        project = Project.open(slug, root=root)
        stats = build_store(project, rebuild=rebuild)
        _print_store_stats(stats, slug=slug, db_path=project.db_path)
        # The store is built and is the result of this command; a decision log that cannot be
        # read (flow and export already refuse it) must not turn that into a failure.
        try:
            _print_orphans(project)
        except LogError as exc:
            _echo_err(
                "WARNING: orphaned-decision listing skipped: "
                f"the decision log could not be read ({exc})"
            )
        _print_screening_warnings(project)


def _print_orphans(project: Project) -> None:
    """List decisions on records outside ``S_raw`` (ADR 0033 §3); silent when there are none."""
    text = orphaned_decisions_text(project_orphaned_decisions(project))
    if text:
        _echo()
        _echo(text)


def _print_screening_warnings(project: Project) -> None:
    """Warn, on stderr, of the unprocessed and abstract-less records of a STANDARD project."""
    if (warnings := screening_warnings(project)) is not None:
        for line in warning_lines(warnings):
            _echo_err(line)


def _print_store_stats(stats: StoreStats, *, slug: str, db_path: Path) -> None:
    """Print one :class:`StoreStats` as a readable summary.

    Every field of ``stats`` that a reader could act on is rendered here.
    ``malformed_entries_skipped`` in particular: it was reported only through
    a structlog warning that scrolls past above this summary, while
    ``unmapped_country_values`` -- which loses no record at all -- got a
    rendered line. A skipped entry is the more consequential of the two.

    Args:
        stats: The stats :func:`build_store` returned.
        slug: The project slug, used for the next-step hint.
        db_path: Where the store lives.
    """
    _echo(f"{'Rebuilt' if stats.rebuilt else 'Reused existing'} store at {db_path}")
    _echo()
    rows: tuple[tuple[str, int], ...] = (
        ("runs loaded", stats.runs_loaded),
        ("records", stats.records_loaded),
        ("authors", stats.authors_loaded),
        ("affiliations", stats.affiliations_loaded),
        ("venues", stats.venues_loaded),
        ("keywords", stats.keywords_loaded),
        ("record-keyword links", stats.record_keyword_links_loaded),
        ("subject-area links", stats.subject_area_links_loaded),
        ("citation snapshots", stats.citation_snapshots_loaded),
    )
    if stats.openalex_records_loaded:
        # Mode openalex: the works are in openalex_records and add no `venues` rows.
        # `runs loaded` counts only Scopus runs, so show the sealed OpenAlex search runs instead.
        rows = (
            ("search runs loaded", stats.openalex_search_runs_loaded),
            ("records (OpenAlex works)", stats.openalex_records_loaded),
            *(row for row in rows if row[0] not in ("runs loaded", "records", "venues")),
        )
    topic_links = stats.record_keyword_links_by_kind.get("openalex-topic", 0)
    if topic_links:  # ADR 0030 Decision 4: shown only for topic-bearing stores
        rows = (*rows, ("openalex-topic links", topic_links))
    width = max(len(label) for label, _ in rows)
    for label, count in rows:
        _echo(f"  {label:<{width}}  {count:>9,}")

    _echo()
    _echo(
        f"  duplicate DOI groups: {stats.duplicate_doi_groups:,} "
        f"({stats.duplicate_records:,} records). Reported, never applied -- every one of "
        "those rows is still in the store; deduplication is a screening decision."
    )
    if stats.malformed_entries_skipped:
        skipped = stats.malformed_entries_skipped
        # Capped, not truncated to a count: the operator's next question is
        # always *which line*, and Layer 0 is immutable so they can go read
        # it. But a capture with thousands of skips would otherwise print
        # thousands of lines, so the rest are left in the `malformed_entries`
        # table, which is queryable and does not scroll.
        listed = ", ".join(skipped[:_MAX_LISTED_MALFORMED_ENTRIES])
        if len(skipped) > _MAX_LISTED_MALFORMED_ENTRIES:
            listed += f", ... and {len(skipped) - _MAX_LISTED_MALFORMED_ENTRIES:,} more"
        _echo(
            f"  {len(skipped):,} Layer 0 entry/entries could not be parsed into a record "
            "and were skipped, not loaded. That is a count of *entries*, not of records: "
            "one already loaded from an earlier run is still in the store. "
            f"Full list in the store's malformed_entries table. At {listed}"
        )
    if stats.unmapped_country_values:
        _echo(
            f"  {len(stats.unmapped_country_values):,} affiliation country value(s) did not "
            "map to an ISO 3166-1 alpha-3 code and are stored as the original text: "
            + ", ".join(repr(value) for value in stats.unmapped_country_values)
        )
    # `fulltext_assets_loaded` as well as `fulltext_runs_loaded`, because only
    # the first is a table count. `fulltext_runs_loaded` is passed through the
    # load and is 0 on the reuse path, so gating on it alone made this whole
    # block vanish there -- taking the `else` branch below with it, which then
    # described behaviour the code did not have.
    if stats.fulltext_runs_loaded or stats.fulltext_assets_loaded:
        _echo(
            f"  {stats.fulltext_runs_loaded:,} full-text run(s) loaded (prismabib fulltext), "
            f"giving {stats.fulltext_assets_loaded:,} asset row(s) and "
            f"{stats.fulltext_sections_loaded:,} extracted section(s)."
        )
        # Same reasoning as the unmatched-abstract line below: this is the
        # operator's only confirmation that a resolution run reached Layer 1,
        # and `unmatched_fulltext_record_ids` has no table behind it, so a line
        # printed only when non-empty cannot be told from the silence of the
        # reuse path.
        _echo(
            f"  {len(stats.unmatched_fulltext_record_ids):,} full-text record(s) not in "
            "this store's records table."
            if stats.rebuilt
            else "  (whether any full-text record was skipped is only reported with --rebuild.)"
        )
    if stats.abstract_runs_loaded:
        _echo(
            f"  {stats.abstract_runs_loaded:,} abstract-retrieval run(s) loaded "
            f"(prismabib enrich), covering {stats.record_subject_area_coverage_loaded:,} "
            "record/run pair(s) in record_subject_area_coverage."
        )
        # Printed on the rebuild path even when zero. `unmatched_abstract_record_ids`
        # is the one `StoreStats` field with no table behind it, so it is empty on
        # the reuse path for want of anywhere to read it back from -- and a line
        # that appears only when non-empty is indistinguishable from that silence.
        # Saying which of the two this is costs one line and removes the reading
        # ADR 0012 added `malformed_entries` to eliminate: absence read as "nothing
        # was skipped".
        _echo(
            f"  {len(stats.unmatched_abstract_record_ids):,} abstract-run record(s) "
            "not in this store's records table."
            if stats.rebuilt
            else "  (whether any abstract-run record was skipped is only reported with --rebuild.)"
        )
    if stats.unmatched_abstract_record_ids:
        unmatched = stats.unmatched_abstract_record_ids
        # Same "capped, not truncated to a count" discipline as the
        # malformed-entries block above: the full set is not persisted
        # anywhere (see `StoreStats.unmatched_abstract_record_ids`), so this
        # line is the only place to find them at all, but a corpus enriched
        # against a stale record set could still list thousands.
        listed = ", ".join(unmatched[:_MAX_LISTED_MALFORMED_ENTRIES])
        if len(unmatched) > _MAX_LISTED_MALFORMED_ENTRIES:
            listed += f", ... and {len(unmatched) - _MAX_LISTED_MALFORMED_ENTRIES:,} more"
        _echo(
            f"  {len(unmatched):,} abstract-run record(s) are not in this store's records "
            f"table and were skipped, not loaded: {listed}"
        )
    if not stats.rebuilt:
        _echo()
        _echo(
            "  Nothing was loaded: this reused the store that was already there. Run with "
            "--rebuild to fold in any Layer 0 run captured since it was built."
        )
    _echo()
    _echo(f"Next: prismabib flow {slug}")


# ---------------------------------------------------------------------------
# flow
# ---------------------------------------------------------------------------


@app.command()
def flow(
    slug: Annotated[str, typer.Argument(help="Project slug to report on.")],
    root: Annotated[Path | None, _ROOT_OPTION] = None,
) -> None:
    """Print the PRISMA 2020 flow counts, derived fresh from the store and log.

    Nothing here is cached or stored: every number is recomputed from Layer 1
    and decisions.jsonl on each run, so it always reflects screening as it
    stands right now.
    """
    with _reporting_errors():
        project = Project.open(slug, root=root)
        counts = compute_flow_counts(project)
        _print_flow(
            counts,
            slug=slug,
            mode=project.source_mode,
            unsure_to_fulltext=project.criteria.manual_abstract.unsure_to_fulltext,
        )
        _print_orphans(project)
        _warn_if_inconsistent(counts, mode=project.source_mode)
        _print_screening_warnings(project)


@app.command()
def register(
    slug: Annotated[str, typer.Argument(help="Project slug.")],
    candidate_id: Annotated[str, typer.Argument(help="The pasted candidate to register.")],
    reviewer: Annotated[str, typer.Option("--reviewer", help="The named reviewer.")],
    payload: Annotated[
        str,
        typer.Option(
            "--payload",
            help="Sealed OpenAlex response under raw/: openalex/<run>/response-NNNN.jsonl.",
        ),
    ],
    match_rule: Annotated[
        str, typer.Option("--match-rule", help="doi, title_year or near_confirmed.")
    ] = "doi",
    confirm_near: Annotated[
        bool, typer.Option("--confirm-near", help="Confirm a near match (near_confirmed).")
    ] = False,
    root: Annotated[Path | None, _ROOT_OPTION] = None,
) -> None:
    """Register a candidate from an already-captured OpenAlex response (no network).

    Refusals print their reason, exit non-zero, and write nothing.
    """
    with _reporting_errors():
        project = Project.open(slug, root=root)
        require_command(project, "register")
        candidates = CandidateLog(project.root / "decisions" / "candidates.jsonl")
        event = register_candidate(
            project,
            candidates,
            candidate_id=candidate_id,
            reviewer=reviewer,
            payload_file=payload,
            match_rule=cast(MatchRule, match_rule),  # the writer refuses an unknown rule
            confirmed_near=confirm_near,
        )
        _echo(f"registered {event.record_id} (event {event.event_id})")


@app.command("register-batch")
def register_batch_command(
    slug: Annotated[str, typer.Argument(help="Project slug.")],
    file: Annotated[
        Path,
        typer.Option(
            "--file",
            help=(
                "Deduplicated citation-search candidates (CSV: title, year, seed_record_id, "
                "direction, round; optional doi, language)."
            ),
        ),
    ],
    reviewer: Annotated[str, typer.Option("--reviewer", help="The named reviewer.")],
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Print what would be sent to OpenAlex; write nothing."),
    ] = False,
    root: Annotated[Path | None, _ROOT_OPTION] = None,
) -> None:
    """Register a whole citation-search candidate file on the citation_search route (ADR 0050).

    Per row: paste the candidate, look it up in OpenAlex, fall back to Semantic Scholar, then
    register it. Rows it cannot register go to <file>.refused.csv with the reason.
    """
    from prismabib.capture.citation_batch import register_batch

    with _reporting_errors():
        project = Project.open(slug, root=root)
        require_command(project, "register-batch")
        result = register_batch(project, file, reviewer=reviewer, dry_run=dry_run)
        if dry_run:
            _echo(
                f"dry run: would send {result.openalex_dois} DOI(s) and "
                f"{result.openalex_titles} title(s) to OpenAlex; "
                f"{len(result.refused)} row(s) refused before any lookup; nothing written"
            )
            return
        _echo(
            f"registered {len(result.registered)}, refused {len(result.refused)} "
            f"(Semantic Scholar requests {result.semantic_scholar_requests})"
        )
        _echo(f"refused rows: {result.refused_path}")
        _echo(f"Run `prismabib build {slug} --rebuild` to fold the registrations into the flow.")


@app.command("s2capture")
def s2capture(
    slug: Annotated[str, typer.Argument(help="Project slug.")],
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Print what would be sent; send nothing.")
    ] = False,
    root: Annotated[Path | None, _ROOT_OPTION] = None,
) -> None:
    """Look up in Semantic Scholar the candidates OpenAlex did not resolve (ADR 0050).

    Each response is sealed under raw/semanticscholar/. An optional SEMANTIC_SCHOLAR_API_KEY is
    read from the environment and never stored.
    """
    from prismabib.capture.citation_batch import s2_targets
    from prismabib.capture.semantic_scholar import (
        capture_semantic_scholar,
        plan_semantic_scholar,
    )

    with _reporting_errors():
        project = Project.open(slug, root=root)
        require_command(project, "s2capture")
        dois, titles = s2_targets(project)
        if dry_run:
            plan = plan_semantic_scholar(project, dois=dois, titles=titles)
            _echo(
                f"dry run: would send {len(plan)} request(s) to Semantic Scholar; nothing written"
            )
            return
        manifest = capture_semantic_scholar(project, dois=dois, titles=titles)
        if manifest is None:
            _echo("nothing to request")
            return
        found = sum(1 for r in manifest.requests if r.paper_id is not None)
        _echo(
            f"semantic scholar: {len(manifest.requests)} request(s), {found} paper(s) found; "
            f"sealed under raw/semanticscholar/{manifest.run_id}/"
        )


@app.command()
def reverse(
    slug: Annotated[str, typer.Argument(help="Project slug.")],
    event_id: Annotated[str, typer.Argument(help="The register event to reverse.")],
    reviewer: Annotated[str, typer.Option("--reviewer", help="The named reviewer.")],
    reason: Annotated[
        str, typer.Option("--reason", help=f"One of: {', '.join(REVERSAL_REASONS)}.")
    ],
    note: Annotated[
        str | None, typer.Option("--note", help="Required when the reason is 'other'.")
    ] = None,
    root: Annotated[Path | None, _ROOT_OPTION] = None,
) -> None:
    """Reverse an active registration (append-only; the register event stays in the log)."""
    with _reporting_errors():
        project = Project.open(slug, root=root)
        event = reverse_registration(
            project, reverses=event_id, reviewer=reviewer, reason=reason, note=note
        )
        _echo(f"reversed {event.reverses} (event {event.event_id})")


@app.command()
def registrations(
    slug: Annotated[str, typer.Argument(help="Project slug.")],
    root: Annotated[Path | None, _ROOT_OPTION] = None,
) -> None:
    """List active registrations (read-only; never creates the log)."""
    with _reporting_errors():
        project = Project.open(slug, root=root)
        active = active_registrations(load_registration_events(project.registrations_path))
        if not active:
            _echo("none")
        for e in active:
            _echo(
                f"{e.event_id}  {e.record_id}  {e.doi or '-'}  {e.reviewer}  {e.ts.isoformat()}"
                + (
                    f"  citation {e.direction} round {e.round} seed {e.seed_record_id}"
                    if e.route == "citation_search"
                    else ""
                )
            )


@app.command()
def enrich(
    slug: Annotated[str, typer.Argument(help="Project slug to enrich.")],
    budget: Annotated[
        int | None,
        typer.Option(
            "--budget",
            help=(
                "Stop after this many paid requests; cache replays are free "
                "(a multiple of 100; see below)."
            ),
        ),
    ] = None,
    root: Annotated[Path | None, _ROOT_OPTION] = None,
) -> None:
    """Fetch subject areas from Scopus Abstract Retrieval into Layer 0.

    Only needed when ``criteria.yaml`` restricts ``subject_areas``. Neither
    Search view returns subject-area codes (``view=COMPLETE`` and ``STANDARD``
    alike), so that restriction cannot be applied to records captured by search
    alone. The engine refuses to run rather than silently pass every record (ADR
    0011); in a COMPLETE project this command is what makes it enforceable.

    In a STANDARD project the subject areas come from the RDF cascade
    (``prismabib cascade``) and this command is refused: the restriction applies
    once every record has an answer.

    **This is a different Scopus entitlement from Search ``view=COMPLETE``, and
    a key entitled for one is commonly not entitled for the other.** The first
    record is fetched as a probe, so an unentitled key costs one call rather
    than one per record.

    Costs one call per record against your weekly quota. ``--budget`` spends a
    known slice and counts paid network requests only: a record replayed from
    the run's ``_http/`` cache is free and uses none of it. Pass a multiple of
    100 (the batch size), because only completed batches are durable and a
    remainder below a batch boundary is fetched, discarded, and requested
    again next time.

    Resumable: a run interrupted part-way is continued by re-running this
    command, and already-fetched records are not re-paid for.
    """
    with _reporting_errors():
        project = Project.open(slug, root=root)
        manifest = capture_abstracts(project, budget=budget)
        _print_abstract_manifest(manifest, slug=slug)


def _print_abstract_manifest(manifest: AbstractRunManifest, *, slug: str) -> None:
    """Render an Abstract Retrieval run.

    Args:
        manifest: The run's manifest.
        slug: The project slug, for the heading.
    """
    _echo(f"\nEnriched {slug}")
    _echo(f"  run id                  {manifest.run_id:>26}")
    _echo(f"  records requested       {manifest.records_requested:>26,}")
    _echo(f"  records fetched         {manifest.records_fetched:>26,}")
    # A record is *accounted for* whether it was fetched or recorded as
    # unavailable. Comparing `records_fetched` against `records_requested`
    # alone reports a completed run as UNSEALED as soon as one record is
    # withdrawn (404) or unentitled (403) -- which is ordinary -- and sends
    # the reader to re-run a finished job, paying quota for nothing.
    accounted = manifest.records_fetched + len(manifest.unavailable)
    if accounted < manifest.records_requested:
        _echo(
            f"  unavailable             {len(manifest.unavailable):>26,}"
            "\n\n  Run is UNSEALED -- the budget stopped it short. Re-run `prismabib "
            "enrich`\n  to continue; fetched records are not re-paid for."
        )
    else:
        if manifest.unavailable:
            _echo(f"  unavailable             {len(manifest.unavailable):>26,}")
        _echo("\n  Run sealed. Re-run `prismabib build` to load the subject areas.")


# ---------------------------------------------------------------------------
# fulltext
# ---------------------------------------------------------------------------


@app.command()
def fulltext(
    slug: Annotated[str, typer.Argument(help="Project slug to resolve full text for.")],
    budget: Annotated[
        int | None,
        typer.Option(
            "--budget",
            help="Attempt at most this many not-yet-resolved records this run.",
        ),
    ] = None,
    root: Annotated[Path | None, _ROOT_OPTION] = None,
) -> None:
    """Resolve full text for the records sought for full-text retrieval (M_abs).

    Chain, first hit wins (BUILD_PLAN Stage 6 / ADR 0019):

    \b
      1. ScienceDirect  -- entitled Elsevier content, XML via Article Retrieval
      2. Open access     -- DOI -> OA location (Unpaywall), PDF fetch
      3. Manual drop      -- projects/<slug>/fulltext/manual/<record_id>.pdf,
                            with `:` replaced by `_` in the filename
                            (scopus_2-s2.0-85100000201.pdf): a colon cannot
                            appear in a Windows filename

    A ScienceDirect refusal (HTTP 403) is recorded as an entitlement gap and
    the chain moves on to the next resolver -- it never marks a record
    inaccessible by itself. A record the whole chain exhausts is reported
    here as a candidate, never decided: only a human, during full-text
    screening and after confirming no institutional route exists, may log
    it ``INACCESSIBLE``.

    Resumable: an already-resolved record is never re-attempted. ``--budget``
    bounds how many *not yet resolved* records this invocation attempts.
    If a resolver's quota is exhausted the run stops, unsealed; re-running
    resumes it.

    This writes Layer 0 only (a sealed run under
    ``projects/<slug>/fulltext/runs/``), exactly like ``prismabib enrich``:
    run ``prismabib build <slug> --rebuild`` afterward to fold the results
    into ``fulltext_assets``/``fulltext_sections`` and see them reflected in
    ``prismabib export``'s coverage tables.
    """
    with _reporting_errors():
        project = Project.open(slug, root=root)
        summary = run_fulltext_resolution(project, budget=budget)
        _print_fulltext_summary(summary, slug=slug)


def _print_fulltext_summary(summary: FullTextRunSummary, *, slug: str) -> None:
    """Render a full-text resolution run.

    Args:
        summary: What :func:`~prismabib.fulltext.run.run_fulltext_resolution` did.
        slug: The project slug, for the heading.
    """
    _echo(f"\nResolved full text for {slug}")
    # `records_resolved` counts *this call*. A resumed run that finds nothing
    # new prints "resolved 0" while the corpus may be most of the way done --
    # read plainly, that says the tool failed. The cumulative line is what the
    # operator is actually asking about, so it is stated outright.
    #
    # `records_already_resolved` is measured by the run, never derived here as
    # `considered - attempted`: a `--budget` cap shrinks `attempted` too, and
    # the subtraction then reports records as already having full text that
    # have never been fetched -- turning an under-informative line into an
    # affirmatively false one.
    already_resolved = summary.records_already_resolved
    _echo(f"  records considered      {summary.records_considered:>26,}")
    _echo(f"  already had full text   {already_resolved:>26,}")
    _echo(f"  records attempted       {summary.records_attempted:>26,}")
    _echo(f"  resolved this run       {summary.records_resolved:>26,}")
    # `records_resolved_this_run`, not `records_resolved`: the latter counts
    # this call alone, so a budget-bounded run resumed four times reported the
    # same total every time while the corpus filled up behind it. The two terms
    # are disjoint -- sealed runs, and the current unsealed one.
    _echo(
        f"  TOTAL with full text    "
        f"{already_resolved + summary.records_resolved_this_run:>19,}"
        f" of {summary.records_considered:,}"
    )

    if summary.resolved_by_resolver:
        _echo("\n  resolved, by resolver:")
        for resolver_name, count in sorted(summary.resolved_by_resolver.items()):
            _echo(f"    {resolver_name:<24} {count:>10,}")

    if summary.refused_by_resolver:
        # Layer 0's raw count: how often each resolver said no. Whether a
        # given refusal counts as *that publisher's* entitlement gap is
        # derived at build time (ADR 0021 Decision 1b), so this number is an
        # upper bound on the gap and the label must not call it one -- a
        # ScienceDirect 403 on an IEEE paper is counted here and is not an
        # entitlement gap for anyone.
        _echo("\n  refused by the resolver -- NOT an absent paper -- by resolver:")
        for resolver_name, count in sorted(summary.refused_by_resolver.items()):
            _echo(f"    {resolver_name:<24} {count:>10,}")
        _echo(
            "    (an upper bound: how many of these are a publisher's actual\n"
            "     entitlement gap is attributed by `prismabib build`, and reported\n"
            "     by the coverage tables)"
        )

    if summary.unresolved_record_ids:
        _echo(
            f"\n  {len(summary.unresolved_record_ids):,} record(s) exhausted the chain with no "
            "full text found.\n  That is not a verdict: only a human may mark one "
            "INACCESSIBLE, during full-text\n  screening, after confirming no institutional "
            "route exists."
        )

    if summary.failed_record_ids:
        _echo(
            f"\n  {len(summary.failed_record_ids):,} record(s) hit an unexpected error mid-chain "
            "(an upstream\n  outage, a network timeout) and were not fully attempted. Whatever "
            "was\n  learned before the failure is saved; re-run this command to retry them."
        )

    if summary.sealed:
        _echo(
            "\n  Run sealed. Re-run `prismabib build <slug> --rebuild` to load full text into "
            "the store."
        )
    else:
        _echo(
            "\n  Run is UNSEALED -- the budget or an exhausted quota stopped it short. "
            "Re-run `prismabib fulltext` to\n  continue; already-attempted records are not re-paid for."
        )


@app.command()
def export(
    slug: Annotated[str, typer.Argument(help="Project slug to export.")],
    root: Annotated[Path | None, _ROOT_OPTION] = None,
) -> None:
    """Write every citable artefact to ``projects/<slug>/exports/``.

    The PRISMA diagram and its source CSV, every table as CSV/Markdown/LaTeX,
    ``numbers.json`` (the scalars a manuscript may cite) and ``manifest.json``
    (criteria version, run ids, package version, git SHA).

    Exporting from a dirty working tree, or from a commit no remote branch
    contains, is allowed but flagged -- in the manifest and on stderr. Both
    make a number untraceable: the first because the recorded SHA does not
    describe the code that ran, the second because a reader cannot fetch it.
    """
    with _reporting_errors():
        project = Project.open(slug, root=root)
        result = export_project(project)
        _print_export(result, slug=slug)


def _print_export(result: ExportResult, *, slug: str) -> None:
    """Render an export result.

    Args:
        result: What :func:`~prismabib.report.export.export_project` wrote.
        slug: The project slug, for the heading.
    """
    _echo(f"\nExported {slug} to {result.root}")
    _echo(f"  figures                 {len(result.figures):>9}")
    _echo(f"  table renderings        {len(result.tables):>9}")
    _echo(f"  numbers.json keys       {len(result.numbers):>9}")
    # `str(commit)[:12] or "(none)"` does not work: `str(None)` is `"None"`,
    # which is truthy, so the fallback was dead and the summary printed the
    # word "None" in exactly the case it exists to explain.
    commit = result.manifest["git_commit"]
    _echo(f"  git commit              {(commit[:12] if commit else '(none)'):>9}")
    if result.manifest["dirty"]:
        _echo(
            "\n  WARNING: exported from a dirty working tree. manifest.json records "
            "dirty=true;\n  the recorded commit does not describe the code that produced "
            "these numbers."
        )
    elif not result.manifest["commit_is_pushed"]:
        _echo(
            "\n  WARNING: the recorded commit is on no remote branch. A reader cannot "
            "fetch\n  the code these numbers came from; push before citing them."
        )


@app.command()
def fill(
    manuscript: Annotated[Path, typer.Argument(help="Markdown or LaTeX file to fill.")],
    numbers: Annotated[Path, typer.Argument(help="numbers.json from `prismabib export`.")],
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", help="Write here instead of stdout."),
    ] = None,
    latex: Annotated[
        bool | None,
        typer.Option(
            "--latex/--no-latex",
            help="Escape LaTeX specials in string values (default: on for .tex).",
        ),
    ] = None,
) -> None:
    """Substitute ``{{key}}`` placeholders in a manuscript from ``numbers.json``.

    Exits non-zero if the manuscript cites a key ``numbers.json`` does not
    define, **or** if ``numbers.json`` defines a key the manuscript never
    cites. Both are drift: the first loses a number from a sentence, the
    second means a number stopped being cited and the claim it supported may
    have gone with it.

    Placeholders inside fenced code blocks are left alone, so a methods paper
    can document its own substitution syntax.
    """
    with _reporting_errors():
        mapping = json.loads(numbers.read_text(encoding="utf-8"))
        # A `.tex` manuscript gets LaTeX escaping on string values: venue names
        # carry `&`, which aborts pdflatex at the sentence citing them. Chosen
        # by suffix rather than sniffed from the content, so the behaviour is
        # predictable and `--latex/--no-latex` can override it.
        escape = manuscript.suffix.lower() == ".tex" if latex is None else latex
        filled = fill_manuscript(
            manuscript.read_text(encoding="utf-8"), mapping, escape_latex=escape
        )
        if output is None:
            # `typer.echo` would add a trailing newline the manuscript did not
            # have; `fill` is meant to be redirectable into a build pipeline, so
            # its stdout must be the document byte-for-byte.
            sys.stdout.write(filled)
        else:
            output.write_text(filled, encoding="utf-8", newline="\n")
            _echo(f"filled {manuscript} -> {output}")


#: Human-readable labels for the automated-exclusion reasons, in the order
#: :data:`~prismabib.prisma.engine.AUTOMATED_EXCLUSION_PRECEDENCE` attributes
#: them. The order is part of what the number means -- "excluded by subject
#: area" is *passed the year test and failed the subject test* -- so the
#: printed order matches the attribution order rather than being alphabetical.
_AUTOMATED_REASON_LABELS: Final[Mapping[str, str]] = {
    "year": "by publication year",
    "subject_area": "by subject area",
    "doc_type": "by document type",
    "venue": "by conference whitelist",
}


def _print_flow(
    counts: FlowCounts,
    *,
    slug: str,
    mode: SourceMode = "scopus+openalex",
    unsure_to_fulltext: bool = False,
) -> None:
    """Render :class:`FlowCounts` as a readable PRISMA 2020 summary.

    Args:
        counts: The counts to render.
        slug: The project slug, for the heading.
        mode: The project's source mode; ``openalex`` names OpenAlex's ``meta.count`` as the
            identified count (ADR 0042), the Scopus modes keep ``total_results``.
        unsure_to_fulltext: The project's ``manual_abstract.unsure_to_fulltext``
            (ADR 0049): on, a chosen title/abstract unsure is counted in "sought
            for full-text retrieval", and the lines say so.
    """

    def row(label: str, value: str) -> None:
        _echo(f"  {label:<46}{value:>9}")

    def minus(count: int) -> str:
        """A subtraction, rendered so that zero reads as zero and not ``-0``."""
        return f"-{count:,}" if count else "0"

    _echo(f"PRISMA 2020 flow -- project {slug!r}")
    _echo()
    _echo("Identification")
    source = "OpenAlex meta.count" if mode == "openalex" else "Scopus total_results"
    row(f"records identified ({source})", f"{counts.identified:,}")
    if counts.registered:  # a separate line, never added into `identified` (ADR 0033)
        row("registered by a reviewer (other methods)", f"{counts.registered:,}")
        # ADR 0050: the citation-search part, split by direction, only when there is one.
        if counts.registered_citation_backward or counts.registered_citation_forward:
            row("  citation searching, backward", f"{counts.registered_citation_backward:,}")
            row("  citation searching, forward", f"{counts.registered_citation_forward:,}")
    _echo()
    # PRISMA 2020 puts these before screening, not inside it: they are records
    # that never reached a screening decision at all. Rendered even when zero,
    # because a reader checking a published diagram needs to see that the line
    # was considered and came to nothing, not guess whether it was omitted.
    _echo("Removed before screening")
    row("duplicates across searches", minus(counts.duplicates_across_searches))
    row("other reasons (unreadable capture entries)", minus(counts.removed_other_reasons))
    _echo()
    _echo("Screening -- automated, from criteria.yaml")
    row("excluded by automated criteria", minus(counts.excluded_automated))
    # Broken out by precedence (ADR 0016): each record is attributed to the first
    # criterion it fails, so these sum to the line above rather than
    # double-counting a record that fails several. PRISMA 2020 asks for exclusions
    # to be reported with reasons, and a single combined figure cannot be.
    # Plain counts, not `minus()`: these are a breakdown *of* the line above,
    # not four further subtractions. Rendered with minus signs under a fifth
    # minus-signed line, a reader who subtracts every signed line from
    # `identified` gets a wrong `remaining` -- and indentation is too weak a
    # cue to carry that distinction on its own.
    for reason, count in counts.excluded_automated_by_reason.items():
        row(f"    {_AUTOMATED_REASON_LABELS[reason]}", f"{count:,}")
    row("remaining", f"{counts.after_automated:,}")
    row("excluded by language", minus(counts.excluded_language))
    row("remaining, to title/abstract screening", f"{counts.after_language:,}")
    _echo()
    _echo("Screening -- title/abstract, from logged human decisions")
    row("excluded", minus(counts.excluded_title_abstract))
    if unsure_to_fulltext:
        row("undone or not yet screened", f"{counts.unsure_title_abstract:,}")
        _echo("      (unsure goes to full-text screening and stays in the queue)")
    else:
        row("unsure or not yet screened", f"{counts.unsure_title_abstract:,}")
        _echo("      (unsure never resolves to inclusion; it stays in the queue)")
    row("sought for full-text retrieval", f"{counts.retrieved_fulltext:,}")
    if counts.unsure_forwarded_title_abstract:  # ADR 0049: part of the line above
        row("    of which unsure at title/abstract", f"{counts.unsure_forwarded_title_abstract:,}")
    _echo()
    _echo("Eligibility -- full text, from logged human decisions")
    row("excluded", minus(sum(counts.excluded_fulltext.values())))
    if counts.excluded_fulltext:
        # Iterated in sorted reason-code order, matching the order
        # `_excluded_by_reason` fixes so two machines print the same report
        # (§3.7.3 rule 3: never rely on set ordering).
        for reason, count in sorted(counts.excluded_fulltext.items()):
            row(f"    reason {reason}", f"{count:,}")
    else:
        _echo("      (no full-text exclusion reason codes logged)")
    row("unsure or not yet screened", f"{counts.unsure_fulltext:,}")
    _echo("      (unsure never resolves to inclusion; it stays in the queue)")
    _echo()
    _echo("Included")
    row("included studies", f"{counts.included:,}")


def _warn_if_inconsistent(counts: FlowCounts, *, mode: SourceMode = "scopus+openalex") -> None:
    """Warn on stderr if the diagram's arithmetic does not close.

    :func:`~prismabib.prisma.flow.compute_flow_counts` deliberately does not
    call :meth:`FlowCounts.assert_consistent` itself, so that a genuine
    disagreement is returned for a caller to inspect rather than raised from a
    function whose job is only to compute. This is that caller: it reports the
    disagreement in full and still prints the numbers, and it exits ``0``.

    Exiting non-zero would be wrong here. The identity this function can
    realistically catch is equation 1, which compares Scopus's own
    ``total_results`` (summed over the project's distinct searches), plus the
    active registrations and less the records removed before screening,
    against the ``S_raw`` rows actually in Layer 1 (Scopus ``records`` and
    registrations together, ADR 0032), and an
    *incomplete but perfectly valid* capture (a run interrupted, a build not yet
    re-run) breaks it. That is a state a researcher needs to see
    described, in the middle of a report they can still read -- not one that
    should make a reporting command look like it crashed.

    Args:
        counts: The counts just printed.
        mode: The project's source mode; it names the search command to re-run (ADR 0042).
    """
    try:
        counts.assert_consistent()
    except PrismabibError as exc:
        command = "prismabib openalex-search" if mode == "openalex" else "prismabib search"
        _echo_err()
        _echo_err("WARNING: these counts do not close into a consistent diagram.")
        _echo_err(str(exc))
        _echo_err(
            "Do not publish this diagram until the discrepancy is explained. The usual "
            "cause is a Layer 0 capture that is incomplete, or a store built before the "
            f"last `{command}` finished -- re-run `prismabib build <slug> --rebuild`."
        )


def main() -> None:
    """Console-script entry point (``[project.scripts]`` in pyproject.toml)."""
    app()


if __name__ == "__main__":  # pragma: no cover
    main()
