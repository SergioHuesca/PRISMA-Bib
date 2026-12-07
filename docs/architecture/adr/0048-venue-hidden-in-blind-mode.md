# ADR 0048: Venue is hidden in blind mode

## Status

Accepted, 2026-12-07. Amends design requirement 6 of the frozen build specification (line 1074), which lists the venue among the fields the screening view shows. The build specification is not edited. Neither are older records, including [ADR 0004](0004-panel-for-in-notebook-ui.md), which describes blind mode without the venue. This record is the deviation from the build specification. Spec: issue #527.

## Context

Blind mode hides author names and citation counts while a Reviewer screens, to reduce prestige bias. The review protocol hides venues for the same reason, because a journal or conference name can sway a decision. A pilot before title and abstract screening showed that the venue was still visible in blind mode.

Design requirement 6 of the build specification (line 1074) lists the venue among the visible fields: "Title, abstract, venue, year, doc type, author keywords. Nothing else. Citation count and author names are hidden by default." The venue therefore needs this record.

## Decision

The venue moves from the always-visible fields to the fields that blind mode hides, together with author names and citation counts.

- With blind mode on, the view model has no venue key. The key is absent, not blank.
- With blind mode off, the view model shows the venue, as it shows the author names and citation counts.
- Title, abstract, year, document type and author keywords stay visible in blind mode. Year and document type stay because the eligibility criteria need them.

The blind mode checkbox is labelled "Blind mode: hide venues, author names, citation counts and other reviewers' Decisions". The default of blind mode does not change.

## Consequences

- Venue-based eligibility is applied before screening. `doc_types.conference_whitelist` in `criteria.yaml` is applied automatically to the automated set, so hiding the venue on screen stops no criterion from being applied.
- The decision log does not change. Decisions already logged are not affected.
- The build specification, [ADR 0004](0004-panel-for-in-notebook-ui.md) and the other older records are not edited. Following the precedent of [ADR 0047](0047-standard-search-view.md), this record is the only place the change is written down.
- Changing any part of this record requires a new ADR.
