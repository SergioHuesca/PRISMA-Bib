"""``prismabib cascade --help`` states the Scopus budget cap's overshoot and its STANDARD use."""

from __future__ import annotations

import pytest
import typer.main

from prismabib.cli import app


@pytest.mark.unit
def test_cascade_help__scopus_budget__says_how_far_a_retry_can_overshoot() -> None:
    # Asserted on the click parameter, not rendered help: rich output varies with
    # colour/width/env (see tests/integration/test_cli.py).
    command = typer.main.get_command(app).commands["cascade"]  # type: ignore[attr-defined]
    option = next(p for p in command.params if "--scopus-budget" in p.opts)
    text = " ".join((option.help or "").split())
    assert "overshoot" in text and "at most 4" in text
    assert "STANDARD" in text and "without --opt-in" in text


@pytest.mark.unit
def test_cascade_help__opt_in__says_a_standard_project_does_not_need_it() -> None:
    command = typer.main.get_command(app).commands["cascade"]  # type: ignore[attr-defined]
    option = next(p for p in command.params if "--opt-in" in p.opts)
    text = " ".join((option.help or "").split())
    assert "STANDARD" in text and "Not needed" in text
    assert "STANDARD" in " ".join((command.help or "").split())
