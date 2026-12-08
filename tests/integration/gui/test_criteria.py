"""The Criteria form, headless (ticket #326)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

pytest.importorskip("panel")

import panel as pn

from prismabib.errors import StepLockedError, ValidationError
from prismabib.gui import service
from prismabib.gui.criteria import build_criteria
from prismabib.gui.criteria_model import (
    STANDARD_SUBJECT_REASON,
    UNSURE_TO_FULLTEXT,
    CriteriaFormError,
    criteria_from_form,
    form_from_criteria,
    subject_areas_note,
)
from prismabib.gui.new_project import build_stepper
from prismabib.gui.query_form_model import ENRICHMENT_REASON
from prismabib.project import Project, scaffold_criteria
from tests.integration.gui.helpers import text as _text
from tests.integration.gui.test_home import unlabelled_controls
from tests.store_helpers import make_entry, write_sealed_run

pytestmark = pytest.mark.integration


@pytest.fixture
def project(tmp_path: Path) -> Project:
    return service.create_project(
        "demo", title="Demo", root=tmp_path, source_mode="openalex", reviewer="Ada"
    )


def _w(view: pn.Column, label: str) -> pn.widgets.Widget:
    return next(w for w in view.select(pn.widgets.Widget) if (w.name or "").startswith(label))


def _log_decision(project: Project) -> None:
    project.decisions_path.parent.mkdir(exist_ok=True)
    line = json.dumps({"schema_version": service.CURRENT_PROJECT_VERSION}) + "\n"
    project.decisions_path.write_text(line, encoding="utf-8")


def test_form__saved__writes_criteria_the_library_reads_back(project: Project) -> None:
    view = build_criteria(project)
    _w(view, "Include languages").value = "English"
    _w(view, "Include from year").value = "2015"
    _w(view, "Reason codes for excluding at abstract").value = "OFF_TOPIC\nTOO_OLD"
    _w(view, "Save Criteria").clicks += 1

    saved = project.criteria
    assert saved.languages == ["English"]
    assert saved.temporal.year_start == 2015
    assert saved.manual_abstract.exclude_reason_codes == ["OFF_TOPIC", "TOO_OLD"]
    assert "saved" in _text(view)
    assert not (project.root / "criteria.yaml.tmp").exists()


FORWARD = "Send Unsure records to full-text screening"


def test_form__forward_unsure_ticked__saved_and_shown_ticked_again(project: Project) -> None:
    """ADR 0049 (#534): the checkbox writes the key, and a reopened form shows it."""
    view = build_criteria(project)
    assert _w(view, FORWARD).value == []
    _w(view, FORWARD).value = [FORWARD]
    _w(view, "Save Criteria").clicks += 1

    assert project.criteria.manual_abstract.unsure_to_fulltext is True
    assert "unsure_to_fulltext: true" in (project.root / "criteria.yaml").read_text("utf-8")
    assert _w(build_criteria(project), FORWARD).value == [FORWARD]


def test_form__forward_unsure_left_unticked__writes_no_key(project: Project) -> None:
    """Guard: the default is not written, so older files keep their bytes."""
    view = build_criteria(project)
    _w(view, "Save Criteria").clicks += 1

    assert "unsure_to_fulltext" not in (project.root / "criteria.yaml").read_text("utf-8")


def test_model__forward_unsure__survives_a_form_round_trip(project: Project) -> None:
    on = criteria_from_form(form_from_criteria(project.criteria) | {UNSURE_TO_FULLTEXT: "true"})

    assert form_from_criteria(on)[UNSURE_TO_FULLTEXT] == "true"
    assert criteria_from_form(form_from_criteria(on)).manual_abstract.unsure_to_fulltext is True


HAND_EDITED = """\
# my protocol, version 2 -- do not lose this comment
version: 0.2.0   # bumped after the pilot
temporal:
  year_start: 2010
  year_end: 2024
subject_areas: []   # none on purpose
doc_types:
  include: [ar]
  conference_whitelist: []
languages: []
manual_abstract:
  exclude_reason_codes: [OFF_TOPIC]
manual_fulltext:
  exclude_reason_codes: [NO_FULL_TEXT]
"""
BACKUP = "criteria.yaml.before-app"


def _hand_edit(project: Project, text: str = HAND_EDITED) -> bytes:
    data = text.encode("utf-8")
    (project.root / "criteria.yaml").write_bytes(data)
    return data


def test_form__saving_over_a_hand_edited_file__keeps_the_original_byte_for_byte(
    project: Project,
) -> None:
    original = _hand_edit(project)
    view = build_criteria(project)
    _w(view, "Include languages").value = "English"
    _w(view, "Save Criteria").clicks += 1

    assert (project.root / BACKUP).read_bytes() == original
    assert project.criteria.languages == ["English"]
    assert BACKUP in _text(view) and "original" in _text(view)  # the screen says where it is


def test_form__second_hand_edit__is_backed_up_too_and_no_backup_is_overwritten(
    project: Project,
) -> None:
    original = _hand_edit(project)
    view = build_criteria(project)
    _w(view, "Save Criteria").clicks += 1
    second = _hand_edit(project, HAND_EDITED.replace("my protocol", "my newer protocol"))
    view = build_criteria(project)
    _w(view, "Save Criteria").clicks += 1
    third = _hand_edit(project, HAND_EDITED.replace("my protocol", "my third protocol"))
    view = build_criteria(project)
    _w(view, "Save Criteria").clicks += 1

    assert (project.root / BACKUP).read_bytes() == original  # the first one is never touched
    assert (project.root / f"{BACKUP}.1").read_bytes() == second
    assert (project.root / f"{BACKUP}.2").read_bytes() == third
    assert f"{BACKUP}.2" in _text(view)  # the screen names the backup actually made


def test_layer__every_backup_name_taken__refuses_instead_of_overwriting(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "_BACKUP_LIMIT", 2)
    edited = _hand_edit(project)
    (project.root / BACKUP).write_bytes(b"first")
    (project.root / f"{BACKUP}.1").write_bytes(b"second")
    with (
        service.open_session("demo", root=project.root.parent) as session,
        pytest.raises(ValidationError, match="backup"),
    ):
        service.save_criteria(session, project.criteria)

    assert (project.root / "criteria.yaml").read_bytes() == edited  # nothing was written
    assert (project.root / BACKUP).read_bytes() == b"first"
    assert (project.root / f"{BACKUP}.1").read_bytes() == b"second"


def test_form__file_unreadable_when_opened__shows_a_sentence_not_an_error(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = Path.read_bytes

    def denied(self: Path) -> bytes:
        if self.name == "criteria.yaml":
            raise PermissionError(13, "Access is denied")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", denied)

    view = build_criteria(project)

    assert "criteria.yaml" in _text(view) and "could not be read" in _text(view)
    assert not view.select(pn.widgets.Button)


def test_form__file_edited_while_the_form_is_open__save_is_refused_and_writes_nothing(
    project: Project,
) -> None:
    layer_save = build_criteria(project)  # opened on the scaffold
    edited = _hand_edit(project)  # a hand edit made while the form is open
    _w(layer_save, "Include languages").value = "English"
    _w(layer_save, "Save Criteria").clicks += 1

    assert (project.root / "criteria.yaml").read_bytes() == edited
    assert not list(project.root.glob("criteria.yaml.before-app*"))
    assert "changed since" in _text(layer_save) and "reopen" in _text(layer_save).lower()


def test_form__saved_twice_without_outside_edits__second_save_is_accepted(
    project: Project,
) -> None:
    view = build_criteria(project)
    _w(view, "Include languages").value = "English"
    _w(view, "Save Criteria").clicks += 1
    _w(view, "Include languages").value = "French"
    _w(view, "Save Criteria").clicks += 1

    assert project.criteria.languages == ["French"]


def test_layer__loaded_bytes_differ_from_the_file__refused(project: Project) -> None:
    loaded = (project.root / "criteria.yaml").read_bytes()
    edited = _hand_edit(project)
    with (
        service.open_session("demo", root=project.root.parent) as session,
        pytest.raises(ValidationError, match="changed since"),
    ):
        service.save_criteria(session, project.criteria, loaded=loaded)
    assert (project.root / "criteria.yaml").read_bytes() == edited


def test_form__saving_over_a_file_the_app_wrote__makes_no_backup(project: Project) -> None:
    view = build_criteria(project)
    _w(view, "Save Criteria").clicks += 1  # the scaffold's comments go; the backup keeps them
    (project.root / BACKUP).unlink()

    view = build_criteria(project)
    _w(view, "Include languages").value = "English"
    _w(view, "Save Criteria").clicks += 1

    assert not (project.root / BACKUP).exists()
    assert BACKUP not in _text(view)


def test_layer__saving_an_unreadable_hand_edit__keeps_it_too(project: Project) -> None:
    broken = _hand_edit(project, "version: [")
    with service.open_session("demo", root=project.root.parent) as session:
        service.save_criteria(session, criteria_from_form(form_from_criteria(scaffold_criteria())))

    assert (project.root / BACKUP).read_bytes() == broken


def test_form__invalid_rule__message_sits_beside_its_field_and_nothing_is_written(
    project: Project,
) -> None:
    before = (project.root / "criteria.yaml").read_bytes()
    view = build_criteria(project)
    _w(view, "Include subject areas").value = "NOPE"
    _w(view, "Include from year").value = "abc"
    _w(view, "Save Criteria").clicks += 1

    items = list(view)
    after_subject = items[items.index(_w(view, "Include subject areas")) + 1]
    after_year = items[items.index(_w(view, "Include from year")) + 1]
    assert "NOPE" in str(after_subject.object)
    assert "integer" in str(after_year.object)
    assert (project.root / "criteria.yaml").read_bytes() == before


def test_form__year_window_reversed__error_is_beside_the_end_year(project: Project) -> None:
    form = form_from_criteria(project.criteria) | {
        "temporal.year_start": "2020",
        "temporal.year_end": "2010",
    }
    with pytest.raises(CriteriaFormError) as caught:
        criteria_from_form(form)
    assert set(caught.value.fields) == {"temporal.year_end"}


def test_form__hand_edited_file__loads_into_the_form(project: Project) -> None:
    path = project.root / "criteria.yaml"
    path.write_text(
        path.read_text(encoding="utf-8").replace("version: 0.1.0", "version: 3.4.5"),
        encoding="utf-8",
    )
    assert _w(build_criteria(project), "Criteria version").value == "3.4.5"


def test_form__broken_hand_edit__shows_a_sentence_not_a_traceback(project: Project) -> None:
    (project.root / "criteria.yaml").write_text("version: [", encoding="utf-8")
    view = build_criteria(project)
    assert "criteria.yaml" in _text(view)
    assert not view.select(pn.widgets.Button)


def test_form__decision_logged__is_read_only_with_the_reason(project: Project) -> None:
    _log_decision(project)
    view = build_criteria(project)
    assert "Decision has been logged" in _text(view)
    assert all(w.disabled for w in view.select(pn.widgets.Widget))


def test_layer__decision_logged__refuses_a_save(project: Project) -> None:
    _log_decision(project)
    before = (project.root / "criteria.yaml").read_bytes()
    with (
        service.open_session("demo", root=project.root.parent) as session,
        pytest.raises(StepLockedError, match="Decision"),
    ):
        service.save_criteria(session, project.criteria)
    assert (project.root / "criteria.yaml").read_bytes() == before


def test_form__another_window_holds_the_lock__save_says_so(project: Project) -> None:
    other = service.Session(project)
    view = build_criteria(project)
    _w(view, "Save Criteria").clicks += 1
    assert "Another window" in _text(view)
    other.close()


def test_form__every_control_has_a_label(project: Project) -> None:
    assert unlabelled_controls(build_criteria(project)) == []


def test_stepper__criteria_step__shows_the_form(project: Project) -> None:
    view = build_stepper(project)
    button = next(b for b in view.select(pn.widgets.Button) if b.name.startswith("Criteria"))
    button.clicks += 1
    assert any(w.name == "Save Criteria" for w in view.select(pn.widgets.Button))


def _scopus_project(tmp_path: Path, mode: str) -> Project:
    return service.create_project(
        "scopus-demo",
        title="Demo",
        root=tmp_path,
        source_mode=mode,  # type: ignore[arg-type]
        reviewer="Ada",
    )


@pytest.mark.parametrize("mode", ["scopus", "scopus+openalex"])
def test_form__scopus_mode__subject_areas_is_disabled_with_the_query_screens_reason(
    tmp_path: Path, mode: str
) -> None:
    view = build_criteria(_scopus_project(tmp_path, mode))
    assert _w(view, "Include subject areas").disabled
    assert ENRICHMENT_REASON in _text(view)


def test_form__openalex_mode__subject_areas_stays_enabled(project: Project) -> None:  # guard
    view = build_criteria(project)
    assert not _w(view, "Include subject areas").disabled
    assert ENRICHMENT_REASON not in _text(view)


@pytest.mark.parametrize("mode", ["scopus", "scopus+openalex"])
def test_form__scopus_mode_save__keeps_the_files_subject_areas(tmp_path: Path, mode: str) -> None:
    project = _scopus_project(tmp_path, mode)
    path = project.root / "criteria.yaml"
    text = path.read_text(encoding="utf-8").replace(
        "subject_areas: []", "subject_areas: [MEDI, PSYC]"
    )
    path.write_text(text, encoding="utf-8")
    assert project.criteria.subject_areas == ["MEDI", "PSYC"]
    view = build_criteria(project)
    _w(view, "Include languages").value = "English"
    _w(view, "Save Criteria").clicks += 1
    assert project.criteria.languages == ["English"]
    assert project.criteria.subject_areas == ["MEDI", "PSYC"]  # new check: no equivalent on main


# -- STANDARD projects (#507): subject areas unlock once a search is sealed ---------------------


def _standard_project(tmp_path: Path, *, sealed: bool) -> Project:
    project = service.create_project(
        "std-demo",
        title="Demo",
        root=tmp_path,
        source_mode="scopus+openalex",
        reviewer="Ada",
        search_view="STANDARD",
    )
    if sealed:
        write_sealed_run(
            project.raw_dir,
            "20260101T000000Z-aaaaaaaa",
            [make_entry(eid="2-s2.0-9000000001", title="Study", doi="10.1000/s1")],
            started_at=datetime(2026, 1, 1, tzinfo=UTC),
            view="STANDARD",
        )
    return project


def test_note__each_kind_of_project__gives_its_own_reason_or_none(tmp_path: Path) -> None:
    """Fails if a STANDARD project gets the Enrichment text, or if COMPLETE stops getting it."""
    complete = _scopus_project(tmp_path / "c", "scopus+openalex")
    unsealed = _standard_project(tmp_path / "u", sealed=False)
    sealed = _standard_project(tmp_path / "s", sealed=True)

    assert subject_areas_note(complete) == ENRICHMENT_REASON
    assert subject_areas_note(unsealed) == STANDARD_SUBJECT_REASON
    assert subject_areas_note(sealed) is None
    assert "Enrichment" not in STANDARD_SUBJECT_REASON
    assert "STANDARD" in STANDARD_SUBJECT_REASON


def test_note__openalex_mode__is_none(project: Project) -> None:
    """Fails if the OpenAlex mode (where the field is editable) gets a reason."""
    assert subject_areas_note(project) is None


def test_form__standard_without_a_sealed_search__subject_areas_disabled_with_a_true_reason(
    tmp_path: Path,
) -> None:
    """Fails while the screen shows the Enrichment text, which is wrong for STANDARD."""
    view = build_criteria(_standard_project(tmp_path, sealed=False))

    assert _w(view, "Include subject areas").disabled
    assert STANDARD_SUBJECT_REASON in _text(view)
    assert ENRICHMENT_REASON not in _text(view)


def test_form__standard_with_a_sealed_search__subject_areas_is_editable_and_saved(
    tmp_path: Path,
) -> None:
    """Fails while every Scopus mode keeps the field locked, so no restriction can be set."""
    project = _standard_project(tmp_path, sealed=True)
    view = build_criteria(project)

    assert not _w(view, "Include subject areas").disabled
    assert ENRICHMENT_REASON not in _text(view)
    assert STANDARD_SUBJECT_REASON not in _text(view)

    _w(view, "Include subject areas").value = "MEDI\nPSYC"
    _w(view, "Save Criteria").clicks += 1

    assert project.criteria.subject_areas == ["MEDI", "PSYC"]


def test_form__standard_unsealed_save__keeps_the_files_subject_areas(tmp_path: Path) -> None:
    """Fails if saving a locked field drops the value the file already holds."""
    project = _standard_project(tmp_path, sealed=False)
    path = project.root / "criteria.yaml"
    path.write_text(
        path.read_text(encoding="utf-8").replace("subject_areas: []", "subject_areas: [MEDI]"),
        encoding="utf-8",
    )
    view = build_criteria(project)
    _w(view, "Include languages").value = "English"
    _w(view, "Save Criteria").clicks += 1

    assert project.criteria.subject_areas == ["MEDI"]


# --- Reason code meanings (#529) ---

LABELLED = {"E1": "Off topic, not the target task.", "E8": "Not in English."}


def test_form__labelled_reasons__every_meaning_survives_a_save(project: Project) -> None:
    form = form_from_criteria(project.criteria) | {
        "manual_abstract.exclude_reason_codes": (
            "E1: Off topic, not the target task.\nE2\nE8: Not in English."
        ),
    }
    with service.open_session("demo", root=project.root.parent) as session:
        service.save_criteria(session, criteria_from_form(form))

    saved = project.criteria.manual_abstract
    assert saved.exclude_reason_codes == ["E1", "E2", "E8"]
    assert saved.reason_meanings == LABELLED
    assert form_from_criteria(project.criteria)["manual_abstract.exclude_reason_codes"] == (
        "E1: Off topic, not the target task.\nE2\nE8: Not in English."
    )


def test_form__malformed_labelled_reason__message_sits_beside_its_field(project: Project) -> None:
    view = build_criteria(project)
    field = _w(view, "Reason codes for excluding at abstract")
    field.value = "E1: Off topic.\nE1: Not a study."
    _w(view, "Save Criteria").clicks += 1

    items = list(view)
    assert "two different meanings" in str(items[items.index(field) + 1].object)


def test_save__plain_codes__writes_the_same_bytes_as_before(project: Project) -> None:
    """Files the app wrote before #529 must still count as written by the app."""
    criteria = criteria_from_form(form_from_criteria(scaffold_criteria()))
    old = service._CRITERIA_HEADER + yaml.safe_dump(criteria.model_dump(), sort_keys=False)

    assert service._criteria_text(criteria) == old
    assert service._written_by_the_app(old.encode("utf-8"))


def test_save__non_ascii_meaning__is_written_readable(project: Project) -> None:
    form = form_from_criteria(project.criteria) | {
        "manual_abstract.exclude_reason_codes": "E8: No está en inglés."
    }

    text = service._criteria_text(criteria_from_form(form))

    assert "No está en inglés." in text
    assert service._written_by_the_app(text.encode("utf-8"))
