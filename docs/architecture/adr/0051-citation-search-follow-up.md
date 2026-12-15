# ADR 0051: Citation-search follow-up: type fallback, manual entry on registered records, DOI correction

## Status

Accepted, 2026-12-15. Amends [ADR 0050](0050-citation-search-registrations.md) (the classification rule of the `citation_search` route: classification map version 3), [ADR 0041](0041-field-level-provenance-and-cascade-completion.md) Decision 4 (the records a manual entry may name) and [ADR 0028](0028-field-level-fallback-cascade.md) Decision 5 (a candidate's DOI can now be corrected, not only enriched). The manual route, every project that never meets these cases and the older records are unchanged. Spec: issue #550 and the amendment comment on #551; tickets #551, #552 and #553.

## Context

Round 1 of citation searching in the first real review that used ADR 0050 met three gaps.

1. **No OpenAlex type.** Some candidates resolved to exactly one OpenAlex work but were refused because the work has no `type` (or one outside the map). The Semantic Scholar fallback of ADR 0050 runs only when OpenAlex does not resolve the candidate, so such a work never reached it. Four of them also have no source on `primary_location`: two are PubPub works whose arXiv copy is a second location, one is an ACM workshop paper with an arXiv location, and one is an ACM paper with no other location.
2. **No manual abstract on registered records.** Many registered records have no abstract in OpenAlex or Semantic Scholar. The review's protocol sends a record without an abstract to full text, and the review handles this, as in its database arm, by entering an approved abstract by hand (ADR 0041 Decision 4). `manual-entry` accepted only `scopus:` and `openalex:` ids.
3. **A wrong DOI in a candidate.** A cited reference carried a wrong DOI. Once pasted, the candidate keeps the first DOI, and a later paste with the right one is refused as a conflict, so one valid paper could not be registered.

## Decision

1. **Type fallback, citation route only.** When a `citation_search` registration from OpenAlex meets a work whose `type` the map refuses (missing or unmapped), the doc type is taken from the first of these steps that gives one:

   - (a) the Semantic Scholar paper with the work's DOI or arXiv id: its `publicationTypes` through table (a) below, in its order (`Conference` before `JournalArticle`); a paper carrying neither gives no type;
   - (b) the OpenAlex source type: `primary_location.source.type`, or, when the primary location has no source, the first of `locations` (in OpenAlex order) that has one; `repository` applies only to a work with an arXiv id;
   - (c) the OpenAlex `type_crossref`.

   If none applies, the work is refused, and the message names every attempt. Only the type is borrowed: title, year, venue and subject stay OpenAlex's. The manual route is unchanged.

   **Fallback tables** (classification map version 3)

   | Step | Value | `doc_type` |
   |---|---|---|
   | (a) | `Conference` | `conference paper` |
   | (a) | `JournalArticle` | `article` |
   | (b) | `journal` | `article` |
   | (b) | `conference` | `conference paper` |
   | (b) | `repository` | `preprint` |
   | (c) | `proceedings-article` | `conference paper` |
   | (c) | `journal-article` | `article` |

   **End of fallback tables.** `repository` applies only to a work with an arXiv id.

2. **The arXiv id of a work** is the one its arXiv DOI (`10.48550/arxiv.<id>`) names, else the one an `arxiv.org/abs/<id>` or `arxiv.org/pdf/<id>` address names in the `landing_page_url` or `pdf_url` of any location. Semantic Scholar is asked by DOI and by arXiv id (`/paper/ARXIV:<id>`), and the response is sealed under `raw/semanticscholar/` as ADR 0050 does.

3. **Venue on the citation route.** Under map version 3 a work whose primary location has no source takes its venue type and name from the first location that has one, as step (b) does. Without this, the works of Context item 1 would be refused for the venue even after their type is found. A work with no source anywhere is still refused (ADR 0032 Decision 5).

4. **Classification map version 3.** Version 3 is version 2 plus the three fallback tables (and the list of source types that need an arXiv id). `MAP_VERSION` is `3`; `KNOWN_MAPS` pins versions 1, 2 and 3. A new citation registration is classified under version 3. An event naming version 2 keeps loading against the version 2 tables, with no fallback, and the loader re-derives each event under the version it names.

5. **Event fields.** A `register` event gains `type_source` (`openalex`, `semantic_scholar`, `openalex_source_type` or `openalex_type_crossref`; absent means `openalex`) and `type_payload_ref` (the sealed Semantic Scholar response the type was borrowed from: file, line 0 and `paperId`), required with `semantic_scholar` and refused otherwise. Both are allowed only on `citation_search`, from OpenAlex, under map version 3. `schema_version` stays 2, and an event that does not use them is written as before. The loader re-derives the type from the stored bodies and fails the build when it does not match `type_source`.

6. **OpenAlex select.** DOI and title lookups also ask for `locations` and `type_crossref`. The works search of ADR 0042 keeps its select. `register-batch` asks OpenAlex again, with the current select, for a row whose work needs the fallback and whose body was captured without these fields, and asks Semantic Scholar for the type in the same lookup as the rows OpenAlex does not resolve. If that lookup fails, those rows are refused with the upstream reason rather than registered without step (a).

7. **Manual entry on registered records.** `manual-entry` accepts a `registered:` record id for a field the registration's own body lacks (`abstract`, `authors`, `affiliations`), with the rules of ADR 0041 Decision 4: a named reviewer, only an unavailable field, one active entry per record and field, reversible. `registered_records` stores the provenance of these three fields in the same four columns per field as `openalex_records` (`_source`, `_level`, `_outcome`, `_payload_ref`), filled by the loader from the body and then from the active manual entries (`manual`, level 5, `decisions/manual_entries.jsonl#<event>`). `records_all` reads them, so `exports/records.csv` labels a manual abstract `manual`. A manual author or affiliation entry fills `authors_json` or `affiliations_json` with the typed names. An entry on a registration that was reversed or superseded is counted as `manual_orphaned` in the build report and never folded, as orphaned decisions are (ADR 0033).

8. **DOI correction.** A named reviewer can correct the DOI of a pasted candidate with a required free-text reason: `prismabib candidates correct-doi <slug> <candidate_id> --doi <new> --reason <text> --reviewer <name>`. The event (`DoiCorrectionEvent`: `candidate_id`, `old_doi`, `new_doi`, `reviewer`, `reason`, `corrected_at`, `schema_version` 1) is appended to `decisions/candidates.corrections.jsonl`, beside the enrichment and conflict logs. The newest correction sets the candidate's effective DOI; nothing is rewritten. A correction is refused while the candidate has an active registration (reverse it first, ADR 0029), when the new DOI equals the current one, when `old_doi` is no longer the current DOI, without a reason, and for a candidate with no DOI (paste it with one instead). A later paste or batch row with the new DOI is `already_present`, not a conflict. `exports/candidate_doi_corrections.csv` lists every correction with its old and new DOI; it is written only when the project has one.

## Consequences

- With none of these cases present, counts, `numbers.json`, `records.csv`, the diagrams and the methods text are byte-identical. The `registered_records` table gains twelve columns, so its checksum changes; a store built before this change must be rebuilt (`prismabib build <slug> --rebuild`) before a manual entry can name a registered record, and the refusal says so.
- A project that writes a version 3 event, a `type_source` or a correction cannot be read by older code.
- The fallback widens what the citation route classifies. Each borrowed type is recorded with its source, so a review can report how many registered records were typed by each step.
- A work with no source in any location is still refused, even when its type is found.

## Alternatives considered

- **Borrow the venue from Semantic Scholar too.** Rejected: the spec borrows only the type, and two sources for one record's metadata would make the record view harder to audit.
- **Use the `s2-1` type precedence (Review, Conference, JournalArticle).** Rejected for the fallback: the amendment from the review's data asks for `Conference` first, because Semantic Scholar often lists `JournalArticle` beside it for proceedings papers. The `s2-1` table still classifies a paper registered from Semantic Scholar itself.
- **Bump the store schema stamp.** Rejected, as in ADR 0050: every project would have to rebuild for a change most never use. The manual-entry writer refuses with a rebuild instruction instead.
