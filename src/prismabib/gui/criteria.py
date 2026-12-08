"""The Criteria form: guided entry that writes the Project's criteria.yaml."""

from __future__ import annotations

import panel as pn  # widget layer only

from prismabib.gui import criteria_model as cm
from prismabib.gui import palette, service
from prismabib.project import Project

_LABELS = {
    "version": "Criteria version (MAJOR.MINOR.PATCH)",
    "temporal.year_start": "Include from year",
    "temporal.year_end": "Include up to year",
    "subject_areas": "Include subject areas (four-letter codes, one per line; empty = any)",
    "doc_types.include": "Include document types (codes such as ar, re, cp; empty = any)",
    "doc_types.conference_whitelist": "Conference proceedings to keep (name fragments)",
    "languages": "Include languages (empty = any)",
    "manual_abstract.exclude_reason_codes": "Reason codes for excluding at abstract screening (CODE or CODE: meaning, one per line)",
    "manual_fulltext.exclude_reason_codes": "Reason codes for excluding at full-text screening (CODE or CODE: meaning, one per line)",
}


def build_criteria(project: Project, session: service.Session | None = None) -> pn.Column:
    """Edit the Project's Criteria; read-only with the reason once a Decision is logged.

    ``session`` is the window's held write lock; a bare screen takes one per save.
    """
    title = pn.pane.Markdown("## Criteria")
    status = pn.pane.Markdown("")
    try:
        values = cm.form_from_criteria(project.criteria)
    except Exception as exc:  # noqa: BLE001 - a hand edit gone wrong is shown as a sentence
        msg = service.translate(exc)
        status.object = f"**{msg.sentence}** Fix criteria.yaml, then reopen this step."
        return pn.Column(title, status)
    try:
        loaded = [(project.root / "criteria.yaml").read_bytes()]  # what this form was filled from
    except OSError:
        status.object = "**criteria.yaml could not be read.** Check that no other program has it open, then reopen this step."
        return pn.Column(title, status)
    lock = service.locks(project)["criteria"]
    widgets: dict[str, pn.widgets.Widget] = {}
    errors: dict[str, pn.pane.Markdown] = {}
    rows: list[pn.viewable.Viewable] = [title]
    if lock:
        rows.append(pn.pane.Markdown(f"**Read-only.** {lock}"))
    # A locked Subject areas field keeps the file's value on save (see `subject_areas_note`).
    reason = cm.subject_areas_note(project)
    notes = {"subject_areas": reason} if reason else {}
    # A one-option group, not a Checkbox, so a screen reader hears the label (#383).
    forward_label = "Send Unsure records to full-text screening"
    forward = pn.widgets.CheckBoxGroup(
        name=forward_label,
        options=[forward_label],
        value=[forward_label] if values[cm.UNSURE_TO_FULLTEXT] == "true" else [],
        disabled=bool(lock),
        stylesheets=[palette.FIELD_CSS],
    )
    for key in cm.FIELDS:
        cls = pn.widgets.TextAreaInput if key in cm.LIST_FIELDS else pn.widgets.TextInput
        widgets[key] = cls(
            name=_LABELS[key],
            value=values[key],
            disabled=bool(lock) or key in notes,
            stylesheets=[palette.FIELD_CSS],
        )
        errors[key] = pn.pane.Markdown(notes.get(key, ""))
        rows += [widgets[key], errors[key]]
        if key == "manual_abstract.exclude_reason_codes":  # ADR 0049, beside its stage's codes
            rows.append(forward)
    save = pn.widgets.Button(name="Save Criteria", button_type="primary", disabled=bool(lock))

    def submit(_: object) -> None:
        for key, pane in errors.items():
            pane.object = notes.get(key, "")
        status.object = ""
        try:
            form = {k: str(w.value or "") for k, w in widgets.items()}
            form[cm.UNSURE_TO_FULLTEXT] = str(bool(forward.value)).lower()  # [] or [label]
            criteria = cm.criteria_from_form(form)
            before = set(service.criteria_backups(project))
            with service.session_for(project, session) as active:
                path = service.save_criteria(active, criteria, loaded=loaded[0])
            loaded[0] = path.read_bytes()  # a second save is checked against this one
            made = [p for p in service.criteria_backups(project) if p not in before]
        except cm.CriteriaFormError as exc:
            for key, message in exc.fields.items():
                (errors.get(key) or status).object = f"**{message}**"
            status.object = status.object or "**Some entries need correcting.**"
            return
        except Exception as exc:  # noqa: BLE001 - every failure is shown as a sentence
            msg = service.translate(exc)
            status.object = f"**{msg.sentence}** {msg.next_step}"
            return
        status.object = f"Criteria version {criteria.version} saved to criteria.yaml."
        if made:
            status.object += (
                f" The original file, with its comments and layout, was kept as "
                f"`{made[-1].name}` next to it."
            )

    save.on_click(submit)
    return pn.Column(*rows, save, status, sizing_mode="stretch_width")
