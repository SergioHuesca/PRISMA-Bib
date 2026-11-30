# ADR 0047: The STANDARD Search view

## Status

Accepted, 2026-11-30. Applies to projects whose Search view is `STANDARD` only. For those projects it amends parts of [ADR 0011](0011-abstract-retrieval-for-subject-areas.md), [ADR 0018](0018-abstract-runs-in-layer-1.md), [ADR 0028](0028-field-level-fallback-cascade.md), [ADR 0041](0041-field-level-provenance-and-cascade-completion.md) and [ADR 0042](0042-source-modes-and-openalex-as-a-primary-source.md). The section "Amendments" lists each part. The older records are not edited, and no note is added to them. The frozen build specification is not edited. This record is the deviation from it. `COMPLETE` projects are unchanged. Spec: issue #490.

## Context

The `search` command always asks for the Search view `COMPLETE`. A key may be able to read `STANDARD` and not `COMPLETE`. With such a key, no search can run, so no review can start.

These facts were measured with one key. Other keys and institutions may get different results. The evidence is on the [Scopus views](../../reference/scopus-views.md) page.

- `COMPLETE` is refused with HTTP 401.
- `STANDARD` is accepted only without the `cursor` parameter. Every cursor request was refused with HTTP 403.
- The page size ceiling is 25, and `start` plus `count` must not exceed 5,000.
- A single offset pass can lose records. Splitting the query by publication year and reading each part again reached the API's own total, on the sets read. The largest set read had 6,602 records. No larger set was read.
- Abstract Retrieval `META`, asked for as RDF/XML, returned an ordered author list, affiliations with Scopus ids, author keywords and ASJC subject areas. On 200 records, all 200 responses parsed. No route returned the abstract.
- No RDF affiliation carried a country field. A name search found a country name inside 17 of 306 affiliation names.

On 2026-11-27 the Scopus views page recorded a no-go for offset paging (ticket #467), because offset paging was outside the project's specification. This record reverses that no-go for `STANDARD` projects.

The frozen build specification says two things that this conflicts with:

- The Stage 2 Scopus client contract requires `view=COMPLETE`, and says "Implement cursor from the start" and "Persist the cursor after every page". Its risk 1 says "Fail loudly, never degrade".
- Its Stage 2 criteria say a refused `COMPLETE` search "never falls back to `STANDARD`".

## Decision

### The Search view setting

A project has one Search view: `COMPLETE` (the default) or `STANDARD`. A project with no setting is `COMPLETE`. The setting is chosen when the project is created, in the CLI or the GUI. It can be changed until the first search is sealed. After that it is fixed.

There is no fallback. A refused `COMPLETE` search stays an error. Its message names the Search view setting. The view never changes on its own.

A `STANDARD` search needs the source mode `scopus+openalex` and an OpenAlex key. Both are checked before any Scopus request.

### Offset paging, without confirmation from Elsevier

Offset paging is adopted without written confirmation from Elsevier. A `STANDARD` project never sends a `cursor` parameter. No attempt is made to get around the cursor refusal.

- The query is split by publication year into parts. A part holds at most 1,000 records. A single year of up to 5,000 records is one part. A single year above 5,000 records refuses the search and names the year.
- Each part is read by offset, 25 records a page, with `start` plus `count` never above 5,000.
- A part is read again, at most 5 passes a call, alternating the default order and the load-date order, until its distinct records equal its total.
- A run is sealed only when every part is complete and the distinct records of all parts equal the total of the unsplit query. Completeness means distinct records equal the API's own total. There is no outside reference.
- An incomplete run is never sealed. It stays resumable. A run whose total changes is discarded, and its pages are kept.
- No `STANDARD` search response is served from the HTTP response cache.
- After the parts are counted, and before any page is read, the planned requests are printed. `search` takes `--dry-run`, which prints the plan and writes nothing, and `--scopus-budget`, an optional cap on the requests of the call. Both are refused for a `COMPLETE` search. The GUI offers neither.
- A record returned again within one search is a Repeated entry. It is counted in the paging record. It is never a Duplicate and is never added to Identified.

The deviation from the frozen build specification is this. A `STANDARD` project reads by offset, never by cursor. Its records come from a view that is not `COMPLETE`. That is the "never degrade" rule, broken by an explicit project setting, never by a silent fallback.

### The 6,602 bound

Completeness was measured only up to 6,602 records. A larger search is allowed to run. The CLI, the GUI search screen, the paging record and the methods text mark it as beyond the measured size.

### The cascade fills what `STANDARD` lacks

`cascade` asks Abstract Retrieval `META` as RDF, one request per record, for every record of the sealed `STANDARD` searches that holds no RDF answer. No opt-in is needed. A request cap, `--scopus-budget`, is optional.

Known limit: if the first record requested is embargoed and nothing has been answered, that call aborts. The next call starts with a different record, because a refused record is asked after records never asked. RDF supplies authors, author keywords, affiliations and subject areas. OpenAlex runs after the RDF step, as before. The abstract comes only from OpenAlex or manual entry.

### Data shape

- RDF authors and author keywords load with the source `scopus-meta` at level 3. The `records` CHECK constraints in `schema.sql` are widened to allow that pair for `authors` and `keywords`.
- A `STANDARD` search entry supplies affiliations only among the provenance-tracked fields. They load with the source `scopus-standard` at level 2. Their payload reference addresses the search page entry. It reuses the level-1 page address form, `<run_id>/page-NNNN.jsonl#<line>`, and is not a new syntax. The level column tells a level-2 reference from a level-1 one. Each search affiliation gets a synthetic id built from that reference and its position. Search affiliations are counted per record entry, not per institution.
- Where a search entry and RDF both give affiliations, the search values win, because they carry a country.
- RDF-only affiliations load without a country. The owner kept this rule after the measurement found country names inside 17 of 306 affiliation names. No country is read from an affiliation name.
- The store stamp does not change.

### Terms of use

No clause on splitting queries was found in the API Service Agreement, or in the parts of the other pages read. The agreement asks users to avoid excessive and unnecessary use. The Use Policies for academic research forbid mining the entire dataset and limit how long a research dataset may be kept. One policy page was only partly read. This is not legal advice. The owner has decided to proceed on it.

### Owner decisions of 2026-11-28

- The RDF cascade stops a call after 10 HTTP 404 responses in a row when no record of the project is answered. The run stays unsealed. Those 404s are not held and are asked again.
- A `STANDARD` project refuses every source mode other than `scopus+openalex`.
- A `STANDARD` search stopped by the request cap or the weekly quota exits non-zero. The work is kept, and the message says the search can resume.
- The OpenAlex lookup by title for records without a DOI stays, after the RDF step.

### Amendments

Each amendment applies to `STANDARD` projects only.

**ADR 0011.**

- Subject areas come from Abstract Retrieval `META` as RDF, through `cascade`, not from `FULL` through `enrich`. `enrich` refuses and names `cascade`.
- The first-record entitlement probe is replaced. A 401 or 403 on the first RDF request aborts the call only when no record of the project is answered. Otherwise the refusal is recorded and the run continues.
- ADR 0011 says `META` as JSON carries subject areas. The measurement found none. That difference is not resolved here, and nothing here depends on it.

**ADR 0018.**

- Coverage rows are written from RDF answers. Their run id is the cascade run, which has no `abstract_runs` row.
- A refused answer writes `not_entitled` and a `not_found` answer writes `not_found`. Both count as covered. A malformed answer writes no row.
- The incomplete-coverage refusal applies whenever a subject-area restriction is set, whether or not an abstract run exists. The order is cascade, then build, then the restriction.

**ADR 0028.**

- Decision 1: level 2 is the search entry itself, not a request batched by DOI. Level 3 is `META` as RDF for every record without a held answer, not only records missing affiliations. Level 3 supplies authors, author keywords and affiliations. No JSON `META` request is made.
- Decision 7: a new search may use `STANDARD`, when the project's Search view says so.
- Resolved item 1: a refusal in the RDF step is recorded without an opt-in run, under the abort rule above.
- Resolved item 4: there is no opt-in. The cascade run manifest records the trigger `search_view`.

**ADR 0041.**

- Decision 1, 1a and 1e: level 3 (`scopus-meta`) supplies authors and keywords as well as affiliations. The first-author field of a search entry never becomes an author list.
- Decision 1b: RDF author keywords fill `keywords` at level 3. They are kept apart from OpenAlex topics.
- Decision 1c: the RDF step targets every record of the sealed `STANDARD` searches without a held RDF answer, whatever fields it lacks. OpenAlex targets are computed from the store rebuilt after that step.
- Decision 2: search affiliations win over RDF affiliations for the same record. RDF-only affiliations have no country, so they never conflict on country.
- Decision 3: the allowed sources of `authors` and `keywords` include `scopus-meta` at level 3. Level 2 gains the search page payload reference form above.
- Decision 5: the level 1 counts are zero. Two optional `methods.` keys state the Search view and the `STANDARD` sentence. The cascade sentence has its own clause list, and never names `COMPLETE`.
- Decision 6: RDF runs are cascade runs. A false opt-in flag is valid only with the trigger `search_view`. Responses are stored unchanged, as RDF, with a digest. Held answers are `value`, `absent` and `not_found`. `malformed` is a new outcome and is asked again. A cap or quota stop seals the run. An interrupted, cancelled or aborted run is resumed.
- Decision 7: `--opt-in` is refused as not needed. `--scopus-budget` is valid without it. The order is the RDF step, a build, OpenAlex, then a build.
- Decision 9: candidates are not asked at levels 2 and 3, because no DOI-batched or JSON `META` request is made.

**ADR 0042.**

- Decision 1, with the Decision 3 source-mode rule: a `STANDARD` project cannot move to `scopus` or `openalex`.
- Decision 3: the `cascade` row runs the RDF step with no opt-in. The `enrich` row is refused.
- Decision 6: the methods state the Search view, the parts and passes, what completeness means, the 6,602 bound when exceeded, and where each kind of data came from. The flow diagram layout does not change.

### What does not change

`COMPLETE` projects keep their store tables, numbers, methods text and flow diagram. The one exception applies to every project: an unfinished run with no pages is no longer resumed or shown. The frozen search run manifest model is unchanged. The API key is in no stored file and no log.

## Consequences

A reviewer whose key cannot read `COMPLETE` can run a review. Their records have no abstract from Scopus, and RDF-only affiliations take no part in country analyses. The methods say both. Completeness rests on the API's own total and is measured only up to 6,602 records. A part that does not complete leaves the run unsealed, and the reviewer decides what to do. The rule relies on alternating sort orders. In the measured read, the largest set reached its total only after a finer re-read of one year, which this rule does not do. Changing any part of this record requires a new ADR.

## Evidence

- A `STANDARD` page is asked by offset, with no `cursor` — tests/integration/sources/test_scopus_search_page.py::test_search_page__asks_standard_by_offset_with_no_cursor_and_the_default_order
- `start` plus `count` above 5,000 is refused before any request — tests/integration/sources/test_scopus_search_page.py::test_search_page__start_plus_count_above_5000__is_refused_before_any_request
- No search page is served from a cache — tests/integration/sources/test_scopus_search_page.py::test_search_page__is_not_served_from_a_cache
- A refused `COMPLETE` search names the Search view setting — tests/integration/sources/test_scopus_search_refusals.py::test_search__403__names_the_search_view_setting_and_the_entitlement
- A run seals at the unsplit total — tests/integration/capture/test_search_standard.py::test_search__reads_each_part_once_and_seals_at_the_unsplit_total
- A lost record leaves the run unsealed — tests/integration/capture/test_search_standard.py::test_search__a_record_the_service_loses__is_not_sealed_and_no_reader_takes_it
- A search above 6,602 records runs and is marked — tests/integration/capture/test_search_standard.py::test_search__above_6602_records__is_allowed_and_marked_in_the_record
- A changed total discards the run and keeps its pages — tests/integration/capture/test_search_standard_resume.py::test_search__a_changed_total_in_the_recount__discards_the_run_and_keeps_its_pages
- A Repeated entry is counted and never identified — tests/integration/capture/test_search_standard_passes.py::test_search__a_repeated_entry__is_counted_and_never_identified
- A `STANDARD` project refuses any other source mode — tests/integration/test_search_view.py::test_sources_set__standard_project__refuses_any_other_mode
- A `STANDARD` search without an OpenAlex key is refused before any request — tests/integration/test_search_view.py::test_capture_search__standard_without_openalex_key__refused_before_any_request
- RDF authors load as `scopus-meta`, in order — tests/integration/store/test_load_rdf_values.py::test_authors__rdf_answer__load_as_scopus_meta_in_order_with_their_scopus_ids
- The first-author field never becomes an author list — tests/integration/store/test_load_rdf_values.py::test_authors__the_first_author_field_and_no_rdf__are_unavailable
- RDF keywords load apart from topics — tests/integration/store/test_load_rdf_values.py::test_keywords__rdf_answer__load_as_author_keywords_apart_from_topics
- RDF-only affiliations have no country — tests/integration/store/test_load_rdf_values.py::test_affiliations__rdf_only__keep_the_scopus_id_and_have_no_country
- Search affiliations win over RDF — tests/integration/store/test_load_rdf_values.py::test_affiliations__search_and_rdf__the_search_wins
- Search affiliations get synthetic ids — tests/integration/store/test_load_standard.py::test_load__search_affiliations__get_synthetic_ids_from_reference_and_position
- The widened CHECK accepts each allowed pair — tests/unit/store/test_provenance_schema.py::test_records__every_allowed_source_level_pair__is_accepted
- `--opt-in` is refused as not needed — tests/integration/test_standard_cascade.py::test_cascade__opt_in__is_refused_as_not_needed_before_any_request
- A first RDF refusal with nothing answered aborts — tests/integration/capture/test_cascade_rdf_refusals.py::test_refusal__first_request_with_nothing_held__aborts_after_one_request_unsealed
- The 404 stop — tests/integration/capture/test_cascade_rdf_refusals.py::test_not_found_stop__ten_404s_in_a_row_with_nothing_answered__stops_the_call
- `enrich` refuses and names `cascade` — tests/integration/capture/test_enrich_standard.py::test_capture_abstracts__standard_project__refuses_naming_cascade_and_sends_nothing
- A later refusal never erases a subject-area success — tests/integration/store/test_load_rdf_subject_areas.py::test_subject_areas__later_refusal__never_erases_an_earlier_success
- `COMPLETE` outputs match their golden — tests/golden/report/test_complete_project.py::test_complete_project__numbers__match_golden
