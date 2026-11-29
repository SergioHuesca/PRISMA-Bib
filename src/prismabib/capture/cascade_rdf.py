"""Which records the RDF cascade of a STANDARD project asks for (#490 Decision 19).

The targets are read from the raw, sealed STANDARD search runs, so they do not depend on a
store or on which fields a record lacks. A record already holding an answer (``value``,
``absent`` or ``not_found``) in a sealed RDF run or in the run to resume is left out; a
refused or malformed answer is not an answer. Records are returned as bare Scopus ids (the
digits of the EID), in the order the searches listed them.
"""

from __future__ import annotations

import json
from typing import Final

from prismabib.capture.cascade import resumable_rdf_run
from prismabib.capture.enrich import _sealed_search_run_dirs  # pyright: ignore[reportPrivateUsage]
from prismabib.capture.layout import RUN_MANIFEST_FILENAME, SCOPUS_CASCADE_DIRNAME, is_sealed
from prismabib.capture.manifest import CascadeRequest, CascadeRunManifest, RunManifest
from prismabib.errors import ValidationError
from prismabib.project import Project
from prismabib.sources.scopus import RDF_MEDIA_TYPE

_EID_PREFIX: Final = "2-s2.0-"
HELD_OUTCOMES: Final = frozenset({"value", "absent", "not_found"})


def _is_eid(value: object) -> bool:
    return isinstance(value, str) and value.startswith(_EID_PREFIX)


def _page_eids(where: str, text: str) -> list[str]:
    entries = [json.loads(line) for line in text.splitlines() if line.strip()]
    eids = [e.get("eid") for e in entries if "error" not in e]
    if not all(map(_is_eid, eids)):
        raise ValidationError(f"{where}: a search entry has no EID; no request made.")
    return [e.removeprefix(_EID_PREFIX) for e in eids]


def search_scopus_ids(project: Project) -> list[str]:
    """Every distinct record of the project's sealed STANDARD search runs, in listing order.

    Raises:
        ValidationError: If a sealed run names a page that is missing, or an entry has no EID
            (a damaged capture must not shrink the target list quietly).
    """
    found: dict[str, None] = {}
    for run_dir in _sealed_search_run_dirs(project.raw_dir):
        manifest = RunManifest.model_validate_json(
            (run_dir / RUN_MANIFEST_FILENAME).read_text(encoding="utf-8")
        )
        if manifest.view != "STANDARD":
            continue
        for filename in manifest.payload_files:
            page = run_dir / filename
            if not page.is_file():
                raise ValidationError(
                    f"Search run {manifest.run_id} lacks {filename}; no request made."
                )
            ids = _page_eids(f"{manifest.run_id}/{filename}", page.read_text(encoding="utf-8"))
            found.update(dict.fromkeys(ids))
    return list(found)


def _held_in(requests: list[CascadeRequest]) -> set[str]:
    return {o.identifier for r in requests for o in r.outcomes if o.outcome in HELD_OUTCOMES}


def held_scopus_ids(project: Project) -> set[str]:
    """Records a sealed RDF run, or the run to resume, answered with a held outcome."""
    base = project.raw_dir / SCOPUS_CASCADE_DIRNAME
    held: set[str] = set()
    for run_dir in sorted(base.iterdir()) if base.is_dir() else []:
        if not run_dir.is_dir() or not is_sealed(run_dir):
            continue
        manifest = CascadeRunManifest.model_validate_json(
            (run_dir / RUN_MANIFEST_FILENAME).read_text(encoding="utf-8")
        )
        if manifest.response_media_type == RDF_MEDIA_TYPE:
            held |= _held_in(manifest.requests)
    if (resumable := resumable_rdf_run(project)) is not None:
        held |= _held_in(resumable[1].requests)
    return held


def rdf_targets(project: Project) -> list[str]:
    """The bare Scopus ids the RDF step still has to ask for."""
    held = held_scopus_ids(project)
    return [i for i in search_scopus_ids(project) if i not in held]


__all__ = ["HELD_OUTCOMES", "held_scopus_ids", "rdf_targets", "search_scopus_ids"]
