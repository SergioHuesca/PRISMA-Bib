# ADR 0050: Citation-search registrations

## Status

Accepted, 2026-12-14. Amends [ADR 0029](0029-reviewer-registration-of-a-candidate-as-a-record.md) ("nothing registers in batch"; "only level 4 (OpenAlex)"), [ADR 0032](0032-registered-records-table-and-classification-map.md) (the classification map, version 2 added beside version 1) and [ADR 0033](0033-flowcounts-registered-count-and-orphaned-decisions.md) (two `FlowCounts` fields), for registrations on the new `citation_search` route only. A registration on the `manual_search` route, and every project that never uses the new route, keeps the older records as written. The build specification and the older records are not edited. Spec: issue #543; tickets #544 to #547.

## Context

A review whose protocol includes citation searching (PRISMA 2020 "identification of studies via other methods") must screen what citation searching finds with the same tool, rules and decision log as the database records. Reviewer registration (ADR 0029) is the only way an outside paper enters screening, and it was designed for a few papers from a manual Google Scholar search. Four of its rules stop it from carrying a citation-searching arm:

1. It refuses OpenAlex works of type `preprint`, `dissertation` and `report`, which citation searching in computer vision finds often.
2. It requires a DOI, which some theses and workshop papers lack.
3. A registered record passes the automated set A, including the subject-area, document-type and conference-whitelist filters. Those filters narrowed the database search; they are not eligibility criteria. A chased paper from a subject area outside the list would be removed silently and counted in the database arm's `excluded_automated`.
4. It registers one paper at a time and labels every registration "a manual Google Scholar search", so 400 candidates take 400 calls and the flow names neither the direction nor the seed.

## Decision

1. **Route.** A `register` event gains `route`: `manual_search` (the default, today's behaviour) or `citation_search`. A `citation_search` event carries `direction` (`backward` or `forward`), `seed_record_id` and `round` (1 to 3); the three are required on that route and refused on the other. Fields left at their defaults are not written, so a manual registration's line is byte-identical to before. A `citation_search` event is `schema_version` 2; every other event (manual registration, reversal, supersede) is still written as version 1, and the log reads both.

2. **Classification map version 2.** Version 2 maps three more OpenAlex work types and changes nothing else:

   **(b) Work type, version 2 additions**

   | OpenAlex `type` | `doc_type` |
   |---|---|
   | `dissertation` | `dissertation` |
   | `preprint` | `preprint` |
   | `report` | `report` |

   A `citation_search` registration is classified under version 2 and records it; a `manual_search` registration is classified under version 1 and records it, so a manual registration of a preprint is still refused. `MAP_VERSION` is `2` and `MAP_SHA256` is the version 2 digest; `KNOWN_MAPS` pins both, and an event naming version 1 keeps loading against the version 1 tables. On the citation route an OpenAlex topic the map cannot place leaves the subject empty instead of refusing, because the route applies no subject test.

3. **Without a DOI.** On `citation_search`, a work without a DOI is registrable when it was matched by `title_year` (or `near_confirmed`) against exactly one work. Its OpenAlex work id is its identity for duplicate checks.

4. **Seed and round.** The writer refuses a `seed_record_id` that is not in the included set C of the current snapshot, a round above 1 whose seed is not an active `citation_search` registration of the round before it, and a round 1 whose seed is a `citation_search` registration (so a `scopus:` seed is round 1 only, and the exported chain of rounds is consistent).

5. **Duplicates.** The duplicate checks also compare OpenAlex work ids, Semantic Scholar paper ids, and arXiv ids (an arXiv DOI `10.48550/arxiv.<id>` names one), across Scopus records, OpenAlex search records and active registrations. A DOI-less registration is matched by normalised title and year, as `title_year` already is.

6. **A Scopus record removed by subject area only.** On `citation_search`, a paper that a Scopus record holds is registrable when exactly one Layer 1 record holds it and the automated set excluded that record under `subject_area` (and only then; with two such records the loader would supersede the registration by the one the event does not name, so that is refused). The event records that record in `scopus_excluded_duplicate`. The Scopus record stays where it is, excluded under subject area in the database arm; the registration is screened in the other-methods arm. The loader's supersede step (ADR 0029 §6) does not supersede the registration by that record, only by another record that holds the paper. A match on any other record (one in A, or one excluded by year, document type or the conference whitelist) is refused as before.

7. **Automated set.** A `citation_search` record takes the `year` test only, then the language test. Subject area, document type and the conference whitelist are not applied, and it is never counted in `excluded_automated` or its breakdown. A year failure on this route cannot come from the batch command, which refuses such rows; it can only come from a changed criteria file, and then equation 5 of `assert_consistent` fails rather than counting it. The subject-area coverage guard (ADR 0018) leaves these records out.

8. **Semantic Scholar as a fallback source.** When OpenAlex does not resolve a candidate, the candidate can be registered from a sealed Semantic Scholar Graph API response (`/graph/v1/paper/DOI:<doi>` or `/graph/v1/paper/search/match`), captured by `prismabib s2capture` or inside `register-batch` under `raw/semanticscholar/<run>/response-NNNN.jsonl` exactly as ADR 0031 does for OpenAlex (one response per file, SHA-256 in the manifest and the event; an optional `SEMANTIC_SCHOLAR_API_KEY` sent as a header and never stored). The event names `source: semantic_scholar`, keeps `source_level` 4, and its payload address names the `paperId` in place of the OpenAlex id. This widens ADR 0029's "only level 4 (OpenAlex)" for this route only; a manual-route event naming `semantic_scholar` is refused. The paper is classified by `classify_s2_paper` through a closed table, pinned as `s2-1` with its own digest:

   | `publicationTypes` (first of, in this order) | `doc_type` | `venue_type` |
   |---|---|---|
   | `Review` | `review` | `journal` |
   | `Conference` | `conference paper` | `conference` |
   | `JournalArticle` | `article` | `journal` |
   | none of these, with an arXiv id | `preprint` | `other` |
   | none of these, no arXiv id | refused | |

   The venue name is `journal.name`, then `venue`, then `publicationVenue.name`, then `arXiv` when only an arXiv id exists; otherwise the paper is refused (ADR 0032 Decision 5 still holds). Semantic Scholar has no subject area and no language: the route skips the subject test, and a missing language passes. Authors come from `authors[].name`; affiliations and keywords are left empty, and the abstract and authors carry the provenance source `semantic_scholar`.

9. **Batch command.** `prismabib register-batch <slug> --file <csv> --reviewer <name> [--dry-run]` registers a whole deduplicated candidate file. This supersedes ADR 0029's "nothing registers in batch" for this command only. Columns: `title`, `year`, `seed_record_id`, `direction`, `round`, and optionally `doi` and `language`. Rows whose year is outside the temporal window, or whose language is not listed, are refused before any lookup. Per remaining row: `candidates add`, the OpenAlex lookup (sealed under `raw/openalex/`), the Semantic Scholar fallback for rows OpenAlex did not resolve, then `register_candidate` on the `citation_search` route, one event per row through `append_if`. Unresolved, refused, duplicate, DOI-conflict and near-match rows go to `<csv>.refused.csv` with the reason, and so do the fallback rows when the Semantic Scholar lookup fails (the OpenAlex-resolved rows still register). A near match is corrected in the file and run again: the registration view and `prismabib register` write the `manual_search` route only. `--dry-run` prints what it would send to OpenAlex and writes nothing.

10. **Counts.** `FlowCounts` gains two integer fields with no defaults, declared after `registered`: `registered_citation_backward` and `registered_citation_forward`. `registered` stays the total. `assert_consistent` checks that the two sum to at most `registered`. `numbers.json` gains the keys `flow.registered_citation_backward` and `flow.registered_citation_forward` for every project; `prismabib fill` treats them as optional, so an older template still fills. As [ADR 0033](0033-flowcounts-registered-count-and-orphaned-decisions.md) and [ADR 0049](0049-unsure-to-fulltext-opt-in.md) did, this record makes the addition to the frozen `FlowCounts` contract.

11. **Labels.** When a citation-search registration exists, the diagram's other-methods box reads "Records identified from other methods (n = N)", then "citation searching, backward (n = B)" and "citation searching, forward (n = F)", and the manual line, with its count, only when manual registrations exist. The CLI `flow` report, the GUI flow table and the methods sentence follow. Without one, every label and the diagram's bytes are unchanged. The full separate PRISMA 2020 other-methods column stays out of scope.

12. **Layer 1 and exports.** `registered_records` gains `route`, `direction`, `seed_record_id`, `round`, `source` and `semantic_scholar_id`; `doi` and `openalex_id` become nullable. `records_all` gains `route`, `direction`, `seed_record_id`, `round` and `source` as its last columns (NULL for Scopus and OpenAlex search rows). `exports/records.csv` gains the same five columns only when the project has a citation-search registration, so a project without one exports the same bytes.

## Consequences

- A project that never uses the route sees the same registrations log bytes, sets, labels, diagram and exports. Its `numbers.json` gains the two new keys, which are always 0 for it. Its Layer 1 store gains the new columns at the next rebuild.
- Chased preprints, theses and reports are screened instead of refused, and chased papers outside the subject areas reach screening instead of being removed unseen.
- A paper that the database search removed by subject area can be screened once, in the other-methods arm, while the database arm still counts it under subject area.
- The build specification, ADR 0029, ADR 0032, ADR 0033 and the other older records are not edited. This record is the only place the change is written down.
- Changing any part of this record requires a new ADR.
