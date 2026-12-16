# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **Search view `STANDARD` (#490, [ADR 0047](docs/architecture/adr/0047-standard-search-view.md)).** A project chooses its Search view when it is created: `COMPLETE` (the default, unchanged) or `STANDARD`, with `init --search-view` in the CLI and the Search view choice in the app. It is stored as `[search] view` in `project.toml`, and it is fixed once a search is sealed. A `STANDARD` project needs source mode `scopus+openalex` and an OpenAlex key, and it never switches view on a refusal. A 401 or 403 on a search names the Search view setting.
- **`STANDARD` search reads by offset.** The query is split by publication year, each part is read by offset in pages of 25 with no cursor, and each part is read again, up to 5 passes, until its distinct records equal the API's total. A run is sealed only when every part and the whole query are complete. An incomplete run stays unsealed and resumable, and a run whose total changes is marked discarded. `search --dry-run` prints the plan, and `search --scopus-budget N` caps the HTTP responses of one call, and it is accepted only in a `STANDARD` project (overshoot up to 4, because retries count). `cascade --scopus-budget N` caps the RDF responses of one call in a `STANDARD` project, with no `--opt-in`; in a `COMPLETE` project it still needs `--opt-in`. A stop by the cap or the weekly quota exits non-zero, keeps the work and can resume. A result set above 6,602 records, the largest size measured, runs, but its completeness was not measured. In the measured read, the largest set reached Scopus's own total only after a finer re-read of one year, which this method does not do, so a set of that size may stay unsealed. Each sealed run has a paging record. The paging and the 6,602 bound were measured on one key, and offset paging was adopted without written confirmation from Elsevier.
- **`STANDARD` cascade reads Scopus RDF.** One Abstract Retrieval `META` request per record, as RDF/XML, with no opt-in. It fills authors (source `scopus-meta`, level 3), author keywords (`scopus-meta`, level 3), subject areas and affiliations. Search affiliations load at level 2 (`scopus-standard`). RDF affiliations load without a country. Refused and not-found answers are recorded, and malformed answers are asked again. Subject-area restrictions work in the CLI and the app, and they wait until every record has an answer. Screening shows warnings, which never block, for records the cascade has not processed and records with no abstract.
- **Known limits of the `STANDARD` view.** One key only: the measurements used one key, in one institution. The difference with ADR 0011 on `META` as JSON subject areas is unresolved. An embargoed first record aborts the call when nothing has been answered; the next call starts with a different record. A set above the 6,602 bound runs, but its completeness was not measured (see the paging bullet). RDF-only affiliations have no country. Affiliation counts are per record entry, not per institution. The terms of use were read in part only. This is not legal advice. Check the current Elsevier terms before you run a `STANDARD` search.
- **Unsure records can go to full-text screening, by opt-in (#531, [ADR 0049](docs/architecture/adr/0049-unsure-to-fulltext-opt-in.md)).** With `manual_abstract.unsure_to_fulltext: true` in `criteria.yaml`, a title/abstract unsure that a Reviewer chose sends the record on to full-text screening. An undo never does. The default is off, so a project that does not set it keeps its results. `numbers.json` gains `flow.unsure_forwarded_title_abstract`, which is 0 when the setting is off. The Criteria form has a checkbox for the setting, locked once a Decision exists, as the other Criteria fields are.
- **Citation search registrations (#543, #544, #545, #546, #547, [ADR 0050](docs/architecture/adr/0050-citation-search-registrations.md)).** A registration now has a route: `manual_search`, as before, or `citation_search`, with a direction (`backward` or `forward`), a `seed_record_id` and a round from 1 to 3. On the citation route, classification map version 2 also accepts preprints, dissertations and reports; a paper with no DOI can be registered on a title-and-year match; and the record skips the subject-area, document-type and conference-whitelist tests (year and language still apply). A duplicate of a Scopus record excluded only by subject area can be registered; the event names it in `scopus_excluded_duplicate`, and that Scopus record does not supersede it. A paper OpenAlex does not hold can be registered from a sealed Semantic Scholar response (`prismabib s2capture`, `raw/semanticscholar/`, optional `SEMANTIC_SCHOLAR_API_KEY`), with its own fixed type table (`s2-1`); duplicates are also found by arXiv id. `prismabib register-batch <slug> --file <csv> --reviewer <name> [--dry-run]` registers a whole citation-search candidate file and writes the rows it cannot register to `<csv>.refused.csv` with the reason. `FlowCounts` gains `registered_citation_backward` and `registered_citation_forward` after `registered`, `numbers.json` gains `flow.registered_citation_backward` and `flow.registered_citation_forward` (0 without the route), and the diagram reads "citation searching, backward (n = B)" and "citation searching, forward (n = F)". `exports/records.csv` gains `route`, `direction`, `seed_record_id`, `round` and `source` when a project has a citation-search registration. A project that does not use the route keeps its registrations, exports, diagram and methods text byte for byte; only the two zero keys are added to `numbers.json`.
- **Citation-search follow-up (#550, #551, #552, #553, [ADR 0051](docs/architecture/adr/0051-citation-search-follow-up.md)).** A citation-search work OpenAlex holds with no usable `type` is now classified by a fallback instead of refused: the Semantic Scholar paper with its DOI or arXiv id (`Conference`, then `JournalArticle`), then its OpenAlex source type (primary location, else the first location with a source; `repository` only with an arXiv id), then `type_crossref`. Classification map version 3 holds the fallback tables; version 2 events keep loading. The event records `type_source` and, for Semantic Scholar, `type_payload_ref`. OpenAlex DOI and title lookups also select `locations` and `type_crossref`, and Semantic Scholar can be asked by arXiv id. `manual-entry` accepts `registered:` record ids for a missing abstract, authors or affiliations; `registered_records` gains the provenance columns of those three fields. `prismabib candidates correct-doi` corrects a candidate's stored DOI with a reason (`decisions/candidates.corrections.jsonl`, listed in `exports/candidate_doi_corrections.csv` when there is one). A project that meets none of these cases keeps its counts, exports and diagrams byte for byte; the `registered_records` checksum changes because of the new columns.

- **`GLOSSARY.md`**, the project's domain vocabulary, at the repository root. Its terms for records, reports, studies and included studies follow PRISMA 2020 (the statement paper and the Explanation & Elaboration glossary, which do not use the word "corpus"). It separates a build stage from a screening stage, and unsure from unscreened.
- **Glossary: Enrichment and Cascade.** "Enrichment" is fetching only the subject-area codes of every record from Scopus Abstract Retrieval, so a subject-area restriction can be applied; "Cascade" is filling a record's missing abstract, authors, affiliations and keywords (not subject-area codes) from Scopus STANDARD, then Scopus META, then OpenAlex. When the two Scopus steps run, they supply affiliations only. In a `STANDARD` Search view the cascade asks Scopus RDF instead, and it also fills subject areas (#490). Records with no DOI are first looked up in OpenAlex by title. "OpenAlex enrichment" names the cascade, not enrichment. (#284, #286)

- **A beginner's guide to the app**, a single offline page in English and Spanish at `docs/guide/prismabib-for-beginners.html`, with screenshots of the eight key screens. A test checks its bold labels and commands against the app, and a script regenerates the screenshots. (#425, #426, #427, #428, #429, #430, #431, #432, #433)

### Changed

- **Blind mode hides the venue (#528, [ADR 0048](docs/architecture/adr/0048-venue-hidden-in-blind-mode.md)).** The screener's blind view model has no venue, as it has no author names or citation counts; `blind=False` shows all three. Year and document type stay visible. Venue eligibility (`doc_types.conference_whitelist`) is still applied before screening. The blind checkbox reads "Blind mode: hide venues, author names, citation counts and other reviewers' Decisions".
- **Reason codes can carry their meaning, and keys follow the code number (#529).** An `exclude_reason_codes` item in `criteria.yaml` may be `- E8: Not in English.`; plain codes load as before, and only labelled items get the new checks, so older criteria versions still replay. Reason buttons read `8: E8 Not in English.`, and `?` lists each reason key with its code and meaning. When every code of a stage ends in its own digit 1 to 9 with none repeated, that digit is the key (E8 is key 8 even with no E7); otherwise keys follow the declared order, as before. The Criteria form shows and keeps meanings, and `criteria.yaml` is saved as readable UTF-8; plain-code files are written byte for byte as before. **A project whose codes end in their own digits gets new keys**; the buttons and `?` show them.

- **Public text states the Search view.** The COMPLETE-only statements in the README, the docs index, Getting Started, the how-to pages, Limitations, the PRISMA mapping, the data model, the provenance and overview pages and the evaluation page now say which Search view they describe. In a `STANDARD` project, the `enrich` refusal names `cascade`, and a refused search names the Search view setting. Scopus views records the reversal of the 2026-11-27 no-go as a dated note; the measurements are unchanged. The COMPLETE behaviour, store tables, numbers, methods text and flow diagram are unchanged. One exception applies to every project: an unfinished run with no pages is no longer resumed or shown.

- **Architecture overview, Layer 1.** Authors and affiliations are no longer described as "resolved and deduplicated": the loader keeps one row per source author id and performs no disambiguation. Citations are no longer described as coming from the ScienceDirect API: each snapshot comes from the citation count in the search response. Documentation only; no code or number changes.
- **The strict docs build now fails on a link to a section that does not exist.** `mkdocs.yml` sets `validation: anchors: warn`; strict mode turns the warning into a failure, so the required `docs` check and the Pages deploy both stop on a broken in-page anchor. Before, mkdocs printed it at INFO level and the build passed. Four headings that links point at now carry fixed ids instead of ids generated from their text: "What is built today" (`#what-is-built-today`), "Subject Areas" and "Terms and Compound Terms" in the query tutorial, and the `subject_areas` section of Limitations (`#subject-areas`). Visible heading text is unchanged. If your own link to the old generated ids stops working, point it at the fixed ids. The docs extra now requires mkdocs 1.6 or later, the first release that has `validation`. (#284, #285)

- **The weekly mutation scope is the prisma package.** The taxonomy package, the taxonomy suites in the test selection and `src/prismabib/log.py` (the append-only log moved out of `prisma/`, ADR 0029) are out of `[tool.mutmut]`, and the workflow header says the same. No manual run (#405, nine used) finished a kill rate in 60 minutes: not with taxonomy (run 7), not with `log.py` added (run 8), and not on the prisma package alone (run 9, cut off at 756 of 820 mutants), so the weekly job may still be cut off at the step limit and taxonomy and `log.py` have no gate until their follow-up issues are resolved. The weekly job was cancelled at its 180-minute limit on every scheduled run since 2026-09-14, after taxonomy joined the scope; the cause is not established: manual bisect runs (#405) showed timeouts spread over `flow.py`, `engine.py`, `orphans.py` and the append-only log, not one file or function, so no file is exempt, and dropping the property suite changed nothing. `[tool.mutmut]` now sets `timeout_multiplier = 3` (the mutmut default is 15) and the "Mutation run" step has a 60-minute limit. A timeout counts as caught, so a rate read at 3 is not comparable with the 87.14% read at 15. The 180-minute job limit is unchanged, and the weekly summary now lists the count of mutants never checked beside the kill rate. [ADR 0045](docs/architecture/adr/0045-weekly-mutation-scope-is-the-prisma-package.md) supersedes the scope part of ADR 0009; the rest of ADR 0009 stands. The strict docs build now also fails on a page missing from the nav (`validation.nav.omitted_files: warn`), so an ADR nobody listed cannot merge. (#363)

- **The manuscript filler follows the CommonMark fence rule.** A line indented four or more spaces no longer opens or closes a fence (so a fenced block indented that far, including one nested inside a list item, is no longer treated as a fence and the placeholders inside it are filled), a closing fence must be at least as long as the opener, and a backtick fence line whose info string contains a backtick is not a fence. (#357)

- **Chip inputs and the New Project checkbox now have accessible names.** The search input of each chip box (Search terms, Compound terms, Subject areas) is named by its visible label, also once a chip is added, and the empty box shows that label as a hint, also next to chips. The New Project option "Also fill missing fields of Scopus records from OpenAlex" is now a one-option checkbox group, so a screen reader announces its label; its look, ring and Tab order are unchanged. A real-browser sweep over every screen fails on any text box, checkbox or combo box whose accessible name is empty, "null" or "undefined". (#381, #382, #383, #384)

- **Search `STANDARD` paging measured on a live key: no-go.** Cursor paging is refused under `STANDARD` for the tested key, so the spec tracked as #466 did not go ahead at that date. Reversed on 2026-11-30 by #490, which adopts offset paging (see the `STANDARD` bullets under Added). The measurement (#466, #467) is recorded in [Scopus views](docs/reference/scopus-views.md), which also corrects earlier statements that did not consider cursor paging. Documentation only; no code changes.

- **[Scopus views](docs/reference/scopus-views.md) gains a dated section on reading a whole `STANDARD` result set without a cursor (2026-11-27).** It records the limits found, the records lost in single passes, the splitting tests and a five-step procedure marked as not implemented in prismabib, with the query strings and request counts. Documentation only; no code or request changed. (#487, #488)

- **[Scopus views](docs/reference/scopus-views.md) gains a dated section on RDF for 200 records (2026-11-27).** Aggregate counts only. All 200 Abstract Retrieval RDF responses parsed; authors, author ids, subject codes and affiliations are present in most records; no response carries an abstract or a separate country field. The agent's decision is GO for the build in spec #490. The country question went to the owner, who kept Decision 18. Documentation only; no code or request changed. (#491)

### Fixed

- **Eight links, reported by mkdocs as seven warnings, jumped nowhere.** Five pointed at the Limitations section on `subject_areas`, which had been renamed when abstract runs were loaded into Layer 1 (v0.15.0); the links were in Getting Started, Run a New Review, PRISMA Mapping, and twice in Amend Eligibility Criteria. One on the home page pointed at "what is built today" under its v1.0.0 id; the 1.1.0 release had changed the heading. Two in the query tutorial pointed at section names that did not exist as ids. All now resolve. The four passages on the `subject_areas` restriction (Getting Started, Run a New Review, Amend Eligibility Criteria, PRISMA Mapping) also gain one clause each: run `prismabib enrich` first and the filter works once it has covered every record, it needs a different Scopus entitlement from Search, and Limitations explains the completeness rule. The clauses are about the Scopus modes only. (#284, #285, #287)
- **Amend Eligibility Criteria leads with `prismabib enrich` for a wider subject area, two older home-page ids land on the right section, and the Cascade entry says the Scopus steps supply affiliations only.** The answer to "our subject area is broader than I thought" and its `subject_areas` troubleshooting row now name enrichment first and no longer say the restriction cannot be done; screening by hand stays as the alternative. The older home-page ids `#what-is-built-today-v110` and `#what-is-built-today-v100` now also land on "What is built today" (the section keeps its fixed id `#what-is-built-today`). The Cascade glossary entry and its Changelog bullet now say the two Scopus steps supply affiliations only. (#289, #290, #291, #292)
- **Glossary: a Corpus entry, and the Cascade Changelog bullet states the Scopus limit as its own sentence.** The new **Corpus** entry names the code handle for a project's records at a chosen stage, and says prose writes "records" or "included studies" instead. The Cascade bullet now reads "When the two Scopus steps run, they supply affiliations only" as a separate sentence, in the Glossary's wording. Docs prose now says "records" or "included studies" where it said "corpus"; the word stays only in code names and the Corpus browser tab. The architecture, methodology, reference and testing pages get the same rewording. A fast test now fails when prose reintroduces the word. (#294, #295, #296, #297, #298)

## [1.1.0] — 2026-11-05

**This release is of the software, with a second path that does not need a Scopus key.** A
project now has one source mode, recorded as `[sources] mode` in `project.toml`. `scopus` is the
Scopus search, with no field-level cascade. `scopus+openalex` is the Scopus search with the
cascade, where OpenAlex fills missing fields; every project created before this release has this
mode and keeps its behaviour. `openalex` is an OpenAlex works search, with no Scopus call and no
Scopus key read. It needs a free OpenAlex key, `OPENALEX_API_KEY`. On 2026-11-03 OpenAlex refused
an anonymous search request as rate-limited, so a keyless search cannot capture a review, and
`openalex-search` refuses to start one without the key. In mode `openalex` OpenAlex is the primary
source: `prismabib openalex-search` captures works into sealed Layer 0 runs, Layer 1 holds them in their own tables, the flow equation
counts them, and the analyses and reports read them. The decision record is
[ADR 0042](docs/architecture/adr/0042-source-modes-and-openalex-as-a-primary-source.md). The
release also adds `prismabib credentials` (`set`, `status`, `test`, `clear`), the Connect Scopus
panel and its notebook, `prismabib doctor`, a first-run guide in Getting Started that starts from
the access question, a `clean-install` job in CI, and the peer evaluation kit in
`docs/evaluation/`.

**This release does not claim that a usability evaluation has been done.** The peer sessions in
`docs/evaluation/` have not taken place, so nothing in this release is a participant's result.
Four things are unverified. The screening keys in a browser: the tests check the serialised model
of the Connect Scopus panel, not a browser or a Jupyter session. A first-run time of about 25
minutes (`docs/getting-started.md:178`), an estimate and not a measurement. macOS and Linux behaviour on a participant's own machine. The Windows 11 path is the
one exercised. The `clean-install` job also runs on Ubuntu, but that is a CI runner, not a user's
computer, and the job is not a required check until it has passed on `main`. In mode `openalex`
the metadata is OpenAlex's own, not the publisher's: abstracts are rebuilt from OpenAlex's
inverted index, subject areas come from the primary topic, keywords are OpenAlex topics, and the
author and institution ids are OpenAlex's. See
[Limitations](docs/methodology/limitations.md) before you use this mode for a review.

### Upgrading from 1.0.0

Each item below is taken from the code or from an entry in this section.

- **A script that creates a project must pass `--sources`.** On a new project, `prismabib init`
  with no terminal refuses without `--sources {openalex,scopus,scopus+openalex}` and writes
  nothing. It also needs a named actor, from `--actor NAME` or `git config user.name`. In a
  terminal, `init` asks "Do you have access to Scopus?"; `not sure` records mode `openalex`.
  Existing projects are not asked again.
- **A store built before this release is refused until you rebuild it.** The store now has
  schema 2 and a stamp, `store/build_stamp.json`. A store with no stamp is refused in every mode
  with "Run `prismabib build <slug> --rebuild`". Nothing is re-fetched: the rebuild reads Layer 0.
- **Scopus-touching commands are refused in mode `openalex`.** `search`, `enrich`, `openalex`
  and `conflict-resolve` are refused, each with its reason. `credentials test scopus --project
  <slug>` and `doctor --check-scopus <slug>` are refused in mode `openalex`. A plain
  `credentials test scopus`, with no `--project`, runs in any mode and makes one Scopus request.
  `cascade` still runs in mode `openalex`, for candidates only, and refuses `--opt-in` and
  `--scopus-budget`. `openalex-search` is refused in `scopus` and `scopus+openalex`.
- **Which modes refuse what.** A project without a `[sources]` table is `scopus+openalex`. It is
  not refused `search`, `enrich`, `openalex`, `cascade` or `conflict-resolve`, but it is refused
  `openalex-search`. A project in mode `scopus`, new or changed with `sources --set`, also refuses
  `cascade`, `openalex`, `register` and `conflict-resolve`, which need OpenAlex records.
- **`openalex-search` needs a new environment variable.** `OPENALEX_API_KEY` is read by
  `openalex-search`, which refuses to start without it (`src/prismabib/config.py:152-163`), and
  the `cascade` and `openalex` OpenAlex lookups use it when it is set. Store it with
  `prismabib credentials set openalex`. This mode needs no Scopus key.
- **`Settings.scopus_api_key` is optional.** Its type is now `SecretStr | None`, and it is checked
  only when a Scopus command runs. The OpenAlex, Unpaywall, Crossref and ScienceDirect clients no
  longer need it. Code that reads the attribute must handle `None`.
- **`numbers.json` changes for every project, and the source sentence is the one mode-dependent
  key.** `methods.source_sentence` is written only for an explicit `scopus` or `openalex` project
  with a search run. Legacy and `scopus+openalex` projects get no such key, so the source sentence
  does not change their output. Compared with 1.0.0, though, every project gains keys,
  including `flow.registered`, `citations.registered_unavailable`, `methods.registered_sentence`,
  `methods.orphaned_decisions_text`, `methods.venue_unnamed_sentence`, and the cascade keys
  `methods.cascade_sentence`, `methods.cascade_conflicts_open`,
  `methods.cascade_conflicts_resolved` and `methods.cascade.<field>.*`. The bytes of
  `numbers.json` therefore differ from 1.0.0 for every project.
- **A template needs one new required key.** `fill` requires `citations.registered_unavailable`.
  The `methods.*` keys are optional.
- **Venue counts can change.** A Scopus record with no `prism:publicationName` is no longer
  counted as a venue named `''`, so `venues.total` and the top-venues table can change. The
  count of such records is in `methods.venue_unnamed_sentence`.
- **OpenAlex captures from before this release cannot back a registration.** The OpenAlex
  `select` now requests `type`, `primary_location` and `primary_topic`, and a capture made before
  this release lacks them. Capture again before you register from it.
- **Quota and budget behaviour.** `enrich --budget` counts only requests that reach the network.
  An exhausted quota ends `prismabib fulltext` with exit status 1. A quota reset more than an hour
  away raises `QuotaExceededError` instead of waiting. A new `search` or `enrich` run no longer
  replays a warm `raw/_cache`, so re-running it spends the query's full quota. `raw/_cache/` and
  `fulltext/_cache/` are never read again and can be deleted.
- **Coding output can change.** Taxonomy rule patterns match case-insensitively, and
  `TAXONOMY_ENGINE_BEHAVIOUR` is now `2`. A record can gain a category, so a `multi_label: false`
  dimension can raise `ValidationError`; narrow the rule or add an override. Bump the `version`
  of each affected rule file. Audit samples re-draw, and `audit_sample_seed(...,
  engine_behaviour=1)` reproduces the old seeds.
- **OpenAlex title matching changed.** Candidate and OpenAlex titles share one normaliser,
  `prismabib.titles.normalise_title`. OpenAlex runs sealed before this change still load.
- **Exported CSV cells.** `to_csv` gives a leading apostrophe to any text cell that begins with
  `=`, `+`, `-`, `@`, a tab or a carriage return.
- **The dashboard year range** also filters Geography, Venues, Network and Taxonomy distribution.
  Reports and exports are unchanged.
- **Python API.** `capture_openalex` requires the keyword `caller=` (`"cascade"` or
  `"openalex_command"`). `audit_sample_seed` requires the keyword `engine_behaviour`. `ReviewQueue`
  and `CoverageReport` require `taxonomy_engine_behaviour`, and `CoverageReport` also requires
  `audit_seeds`. The keyword analyses default to `kind=None`, which `Corpus.keyword_kind` resolves
  by mode; outside mode `openalex` it resolves to `author`, as before.
- **New commands:** `cascade`, `openalex`,
  `openalex-search`, `register`, `reverse`, `registrations`, `candidates add`, `manual-entry`,
  `manual-reverse`, `conflict-resolve`, `conflict-reverse`, `sources`, `doctor` and `credentials`
  (`set`, `status`, `test`, `clear`). `init`, `search`, `build`, `flow`, `enrich`, `fulltext`,
  `export` and `fill` are the v1.0.0 commands.

### Added

- Peer evaluation kit (no ADR; docs only, no `src/` change): `docs/evaluation/` holds the plan for one round of individual remote sessions, with three to six peers on a clean Windows 11 computer. It has the index, protocol, tasks, run card, questionnaires and note sheet, and the pages are in the mkdocs nav (`mkdocs.yml:151-156`). `.github/ISSUE_TEMPLATE/evaluation_finding.md` is the template for filing a finding. The kit is not ready to run sessions: no session may start until every row of the Session 1 gate in `docs/evaluation/protocol.md` section 7 is complete, and that gate includes the ethics route, the reporting scope and a rehearsal of the screen share. Nothing in the kit has been run.

- First-run output for the OpenAlex path (no ADR; the Scopus output is unchanged). After the budget-stop line, `openalex-search` prints `OpenAlex reports <N> works for this query; <K> more page(s) of 100 needed.` once the count is known, with `K` the pages still needed. A query of fewer than 100 works is sealed by the `--budget 1` size check; for 100 works the stop line says no more pages are needed, and running the command again finishes the capture. A later real run prints the already-sealed text and makes no request. In mode `openalex`, `doctor <slug>` and `credentials status --project <slug>` label an unset `SCOPUS_API_KEY` and `SCOPUS_INSTTOKEN` as `not set (not used in mode openalex)`. `docs/getting-started.md` (Step 4, the size check, and the troubleshooting table), `docs/how-to/enter-credentials.md` (the `--project` status example) follow this output, and the size-check step now reads the count from the stop line, with `progress.json` as the place it is also saved.

- Clean-machine proof for the OpenAlex-only path (no ADR; no `src/` change): `scripts/clean_install_scenario.py` installs nothing and runs the documented first run for a peer without Scopus access, in a temporary projects root and git repository with every `SCOPUS_*`, `OPENALEX_*`, `ELSEVIER_*` and `UNPAYWALL_*` variable removed: `--version`, `doctor`, `init --sources openalex`, the `dry-run` and the refused real run without a key, a Layer 0 run sealed by the real writer from a recorded page over an in-process mock transport, `build --rebuild`, `flow`, `export` (`methods.source_sentence`), the refusal of `search`, `enrich` and `cascade`, and `credentials set` / `status` without the key ever printed. The recorded page is `tests/fixtures/openalex_search/page-0.json` (25 real works, CC0, per the vendor's documentation, 2026-11). `tests/e2e/test_clean_install_scenario.py` runs it under `pytest -m e2e`, and the new CI job `clean-install` (ubuntu and Windows, `uv sync --extra viz --extra notebook`) runs it on a minimal install; the job is not a required check until it has passed on `main`.
- Getting Started is reorganised around the access question. The page opens with "Do you have Scopus access?" and maps the answer to the three source modes (`openalex`, `scopus`, `scopus+openalex`), with the rules for changing a project's mode. The OpenAlex-only walkthrough is complete: install and `prismabib doctor`, `credentials set openalex`, and a fixed example query (`"baseball" AND "pose estimation" AND "pitcher"`) run from `init` through the size check, capture, build, flow, screening of ten records, export and fill. The Scopus steps are unchanged in content and sit under "The Scopus path", with the `COMPLETE` warning moved there; the combined path has a short delta. A first-run troubleshooting table covers the doctor lines, the key messages, the daily budget, a dropped connection, a discarded run, Smart App Control, a refused `.env` and a command refused in the wrong mode. `docs/index.md` and `README.md` no longer say that prismabib needs a Scopus key, the links into the page in `run-the-demo.md` and `limitations.md` follow the new headings, and `docs/how-to/register-and-reverse-candidates.md` names `cascade` as the capture step in mode `openalex`, where `openalex` is refused. No code changed.
- First-run text for mode `openalex` (no ADR; Scopus and legacy output unchanged, pinned by sha256 of `_default_criteria_yaml` and `_default_project_toml`): `prismabib init --sources openalex` writes a `project.toml` whose `[query]` comment says the table is used only by the Scopus `search` command and is not used in this mode, and a `criteria.yaml` whose comments are accurate for OpenAlex works (`subject_areas` is enforceable, from the primary-topic subfield; `doc_types.include` takes the Scopus-style codes OpenAlex types map to, any other type is kept as OpenAlex's own word, and a work with no type fails a non-empty list; `languages` excludes nothing, as OpenAlex records carry none). The `init` hint for mode `openalex` no longer names `languages`. `prismabib build` shows `search runs loaded` and `records (OpenAlex works)` in place of `runs loaded`, `records` and `venues` when OpenAlex works are loaded; the Scopus lines are unchanged. The first line of `prismabib openalex-search --help` now shows `[openalex_query]` instead of swallowing it as Rich markup. The prisma engine no longer raises on a record whose `doc_type` is NULL: it fails a non-empty `doc_types.include` and is counted under `doc_type`; an empty list is still no restriction.
- `prismabib doctor` works without a slug and checks the environment first: Python 3.11 or newer, the platform (with a Smart App Control hint on Windows), `git` on PATH, a writable projects root and the `.env` state. With a slug it then prints today's project output, plus the commands the mode enables and the ones it refuses (read from `COMMAND_MODES`). `--online` adds one free request to the OpenAlex root and `--check-scopus` one Scopus request (neither runs by default; `--check-scopus` is refused without a project and in mode `openalex`). The exit status is 1 only when a blocking check fails (Python too old, git missing, projects root not writable, a failed Scopus check). No golden changes.
- ADR 0042 PR 7 (public text for the source modes): `docs/methodology/limitations.md` states the coverage of the three source modes and what mode `openalex` changes (OpenAlex's own metadata, the country fallback, the subject criterion, works with no source or no year, a run whose count moves being discarded, the free-key budget as checked on 2026-11-05, DOI-first duplicates, the capture guard that refuses a build of unloadable OpenAlex works in that mode (since the OpenAlex capture guard bullet below), and a registration that duplicates an OpenAlex work being superseded at build, which PR 6b added). `prisma-mapping.md` and `metric-definitions.md` say which set, identification total and node ids each mode uses; `run-the-demo.md` gives the optional `methods.*` key counts (35 for an explicit mode with a search run, 34 for a legacy project). New how-to `docs/how-to/enter-credentials.md` covers `credentials set`, `status`, `test` and `clear`, where keys live, and the Connect Scopus panel used from Python. The getting-started warning and its item on institutions without Scopus point to mode `openalex`. The ADR 0042 record gets an "Amendments after implementation" section. No code or golden changed.
- ADR 0042 PR 6b (supersession and GUI by source mode): at build, a registration whose DOI, or normalised title and year, an `openalex_records` work holds is superseded, as a Scopus match already was: the registration is not loaded, the OpenAlex work is screened in its place, and the `supersede` event is written after the store is installed, once (a later build finds the registration no longer active). The build names the pair (`registered_openalex_overlap`). The supersession event's `scopus_record_id` may hold an `openalex:` id; its field name is kept. The registration and conflict panels disable their controls with the refusal reason when the mode does not allow the command (`command_refusal`); the manual form's placeholder follows the mode. New `ConnectScopusPanel` in `credentials_ui.py`: it shows "set" or "not set" and the file it checked, writes through the same `.env` writer as `credentials set`, and clears its input after every attempt. Not wired into any notebook or dashboard yet.
- ADR 0042 PR 6a (report text by source mode): the flow diagram's identification box reads "Records identified from OpenAlex" in mode `openalex` and keeps "from Scopus" in the Scopus modes; the CLI flow text names OpenAlex's `meta.count` in mode `openalex`; `numbers.json` gains `methods.source_sentence` in an explicit mode with a search run, a sentence that names the search or searches and their queries in code spans. Legacy projects and `scopus+openalex` projects get no such key, and `methods.cascade_sentence` is unchanged. No golden changed.
- ADR 0042 PR 5 (OpenAlex query language and the `openalex-search` command): `[openalex_query] search = '...'` in `project.toml` (words, uppercase `AND`/`OR`/`NOT`, quoted phrases; parentheses, wildcards, `~`, a leading minus, Scopus field codes, any other key, an empty query and one over 2,000 characters are refused with the fix named) read by `build_openalex_query_for_project`; and `prismabib openalex-search <slug> --budget N [--refresh] [--dry-run] [--root]` (mode `openalex` only, `OPENALEX_API_KEY` required before any request, no `--opt-in`). It prints the outcome of `capture_openalex_search` (sealed with works captured against OpenAlex's count, already sealed, budget stop, daily budget with the time to reset, discarded with "discard and restart"; exit status 1 only for discarded), says `prismabib build <slug> --rebuild` as the next step after a seal, and never builds the store. `--dry-run` prints the query, page budget and cost bound without a request. A new project created with `--sources openalex` gets an empty `[openalex_query]` section (the other modes' `project.toml` is byte-identical); an empty `search` is refused with "edit the search placeholder". New how-to page `docs/how-to/build-an-openalex-query.md`. No golden changes.
- ADR 0042 PR 4c (readers and manual entry for OpenAlex-origin records): in mode `openalex` the keyword analyses (`keyword_frequency`, `keyword_evolution`, `keyword_cooccurrence_network`), the taxonomy coder and the screening view read the `openalex-topic` kind (`Corpus.keyword_kind`; `kind=None` is the new default and resolves to `author` in every other mode, so existing output is unchanged); `Corpus.venues` keeps OpenAlex rows (a NULL venue name counts as unnamed); `_field_report` no longer raises on an `openalex` row and prints a third group, `per field, OpenAlex-primary records`; the cascade readers route through `connect`; `methods.cascade.*` counts cover Scopus and OpenAlex-primary records and never registrations; `manual-entry` accepts `openalex:` ids and the loader folds them into `openalex_records` (`manual_superseded` / `manual_orphaned` as for Scopus; the refusal text is now `no scopus or openalex record`); `register` refuses a paper that an `openalex_records` row already holds, and the build reports (`registered_openalex_overlap`, a warning) any registration held in both tables. Full-text run results for `openalex:` ids are stored like those for Scopus records (an unknown id is still reported as unmatched). Known limitation until PR 6b: a registration that duplicates an OpenAlex-primary work is reported by the build but still loaded, so it is counted twice. Resolved in PR 6b. The cascade report prints the third group in every mode (zeros outside mode `openalex`). A work with no publication year fails the automated year test (counted under `year`), instead of crashing the flow. No golden changes.
- ADR 0042 PR 4b (identification and the flow equation for OpenAlex-primary projects): in mode `openalex`, `flow.identified` is the sum of `total_count` over the distinct `query_key`s of `openalex_search_runs`, each taken from its earliest sealed run (a refresh adds nothing); the Scopus modes still read `runs`, so existing numbers and goldens are unchanged. `removed_other_reasons` now tests a malformed entry's id against `records_all`, so a malformed search work whose id another query loaded is not counted as lost. In the OpenAlex loader a malformed copy of a work whose id or DOI is already a member (in any query, either order, or the same run) is a duplicate in `run_duplicates`, not a `malformed_entries` row, so equation 1 closes; a refresh never adds one. The build report's duplicate-DOI statistic counts `openalex_records` as well as `records`. Equation 1 is covered for single, overlapping, refreshed, DOI-twin, malformed, empty and unsealed runs.
- ADR 0042 PR 4a (Layer 1 tables and loader for OpenAlex-primary records; no command and no reader edit yet): new tables `openalex_records` (the 16 provenance columns of `records`; `payload_line` is the work's index in `results[]` and the payload reference is `payload_file#<openalex_id>`) and `openalex_search_runs`, and a third `records_all` branch with origin `openalex` and `run_id` = the earliest sealed run holding the work. In mode `openalex`, `build` loads sealed `raw/openalex-search` runs only (unsealed and discarded runs have no manifest and are ignored) and reports Scopus runs as present but unused; in the Scopus modes it loads Scopus runs and reports search runs as unused. Per work: authors (`openalex-author:` / `openalex-name:` ids), affiliations (`openalex-inst:` / `openalex-name:`, country alpha-3; a country an authorship names that none of its institutions carries becomes an `openalex-country:XX` affiliation, so geography analyses see it, and an unknown code such as `UK` is skipped and logged once per code per build), `openalex-topic` keywords, a citation snapshot from `cited_by_count`, one subject row for a mapped `primary_topic` subfield (coverage `assigned`; otherwise `none_assigned` and no subject row, so the work passes the subject filter). An unmapped `type` is stored raw; a missing source or unmapped source type is NULL. Deduplication is DOI first (bare, lower case), else the OpenAlex id; only the earliest sealed run per query admits works and records duplicates in `run_duplicates`; a refresh of the same query updates values and adds a snapshot, never a member. A work with no id or title goes to `malformed_entries` (`malformed_openalex_search_work`). `STORE_SCHEMA` is 2, and from this release a store with no stamp is refused in every mode ("needs rebuild"), the legacy one included: run `prismabib build <slug> --rebuild` once. Existing table checksums are unchanged; the two new tables are empty for projects with no OpenAlex search run.
- ADR 0042 PR 3 (OpenAlex search capture, Layer 0 only, no command yet): `capture_openalex_search` pages `GET /works?search=` by cursor into sealed runs under `raw/openalex-search/<run_id>/` (new `OpenAlexSearchRunManifest`; `openalex-search` joins `NON_RUN_DIRNAMES`). It needs `OPENALEX_API_KEY` before any request (`require_openalex_key`), takes an explicit page budget, resumes from the saved cursor, and seals only when the last page has no `next_cursor`, `meta.count` is known and stable, and the works captured equal it. A run that cannot seal, or whose cursor OpenAlex rejects (HTTP 400, `Invalid cursor value`), gets `"discarded": true` in `progress.json`, never a `manifest.json`, and the next call starts a new run. A per-second 429 is retried; any other 429 stops the run, resumable. `OpenAlexClient.fetch_search_page` is the new cursor method.
- ADR 0042 PR 2 (credentials): `Settings.scopus_api_key` is optional and only the Scopus paths (`ScopusClient`, `search`, `enrich`, the cascade's Scopus levels) call the new `require_scopus_key`, so the OpenAlex, Unpaywall, Crossref and ScienceDirect clients no longer need `SCOPUS_API_KEY`; a blank value counts as unset. New `prismabib credentials set scopus|openalex|unpaywall` (hidden prompt, `--stdin` `NAME=VALUE` lines or `--from-env`; no option takes a value), `status` (set or not set, environment or `.env`, never a value), `test scopus` (one request: ok, 401, 403 or network) and `clear`. The `.env` writer refuses unless git confirms that a `.env` or `*.env` rule of the tracked `.gitignore` ignores the file and that the file is not tracked, keeps every other line, and replaces the file atomically through a `tmp-<random>.env` sibling (mode 0600 on POSIX). `doctor` uses the same status and points to `credentials set`. `.env.example` is split by mode.
- ADR 0042 PR 1 (source modes, no OpenAlex search yet): `[sources] mode` in `project.toml` (`scopus`, `scopus+openalex`, `openalex`; a project with no table is `scopus+openalex`, so existing projects are unchanged), an append-only `decisions/source_modes.jsonl` event log, `Project.source_mode`, and a capability table in `prismabib.source_mode` that refuses Scopus-touching commands and library calls in the wrong mode with a `ConfigError`. `capture_openalex` takes a required `caller`. `prismabib init` records the mode (`--sources`, `--actor`; it asks "Do you have access to Scopus?" on a terminal and refuses without `--sources` in a script, so scripts that run `init` on a new project must pass it); new commands `prismabib sources <slug> [--set MODE]` and `prismabib doctor <slug>` (no network). `build` writes `store/build_stamp.json` (mode and `STORE_SCHEMA`); `connect` and `build` refuse a store built under another mode with "run build --rebuild".
- `prismabib cascade` completes ADR 0041 Decisions 7 and 9, and `prismabib openalex <slug>` is the new OpenAlex-only command (Decision 8; `--opt-in`, `--refresh`, `--dry-run`, `--root`; it shares the `capture_openalex` path and prints a count per field and outcome). `cascade` now searches OpenAlex by title and year for DOI-less candidates before levels 2 and 3 and writes the DOI it finds to the candidate log as a DOI enrichment event (an existing DOI is never replaced), so those candidates reach Scopus in the same run. A real run ends with `build_store(rebuild=True)` and prints a second table per field (levels 1 to 4, manual, unavailable and open and resolved conflicts for Scopus records, as ADR 0041 Decision 7 specifies, then a labelled group of level 4 and unavailable counts for registered OpenAlex records; read from `records_all` and `provenance_conflicts`). `cascade --dry-run` notes that DOIs OpenAlex would find for DOI-less candidates are not counted; `openalex` writes DOIs back even when it has nothing new to request, and the write-back reads the newest sealed run first. Targets with an empty title or no year are no longer searched by title, and a candidate that is already a record is not looked up twice. `capture.openalex.held` is now public.
- `methods.venue_unnamed_sentence`, an optional `numbers.json` snippet stating how many records have no venue name and are not counted among the venues (e.g. `3 of 96 records have no venue name and are not counted among the venues.`; empty string when none). New public `count_unnamed_venues(corpus, *, stage)` in `bibliometrics/venues.py` shares one predicate with `top_venues`. It is a `methods.*` key, so `fill`'s unused-key check exempts it and existing manuscripts are unaffected (ADR 0040, Decision 12 follow-up). The demo's key count goes from 43 to 44 (three optional).
- ADR 0040 (year range in the analysis engines, Accepted) is the decision record for the year-range changes below, built in five PRs (#239, #240, #243, #244, #245).
- Year range in the network engines (ADR 0040, PR 4 of 5, #244): `coauthorship_network` and `keyword_cooccurrence_network` accept an optional `years=(start, end)` inclusive range. Edges, node frequencies, communities and `top_n` come only from papers published in the range, and the result does not depend on input row order. Params gain `years`, `n_in_range` and `n_no_year_dropped` only when a range is set, and provenance stays stage-level. Without `years`, output is unchanged.
- Year range in taxonomy distribution (ADR 0040, PR 3 of 5, #243): `dimension_distribution` accepts an optional `years=(start, end)`. `uncoded`, `reviewed_none` and the shares count only in-range records. Params gain `years`, `n_in_range` and `n_no_year_dropped` only when a range is set. Without `years`, output is unchanged.
- Year range in the country, venue and impact engines (ADR 0040, PR 2 of 5, #240): `country_counts`, `citation_impact_by_country`, `top_venues` and `venue_type_split` accept a keyword-only `years=(start, end)` inclusive publication-year range. When set, shares use the in-range count, top-N is applied after filtering, and `provenance.corpus_size` stays the stage count. Params gain `years`, `n_in_range` and `n_no_year_dropped`. Without `years`, output and params are unchanged. The shared helpers `range_params` and `semi_join_records` now live in `bibliometrics/base.py`.
- `bibliometrics` year-range helpers `YearRange`, `restrict_to_years`, `normalise_years` and `years_label` (ADR 0040, PR 1 of 5, #239). Captions say `papers published in <range>`, and add `older papers have had longer to accumulate citations` only when a year range and a citation snapshot are both present. The dashboard year filter shares these helpers. A reversed range (start after end) is rejected before any state changes, and a failed filter change restores the tabs and the filter state.
- ADR 0037 PR 4 (workflow, DRAFT, off unless `MERGE_TRAIN_STACKS` is `on`): `update-behind-prs.yml` lists open PRs without `--base main` (adds `baseRefName`), builds the head's facts record with the new `scripts/train_facts.py`, calls `decide` twice for a stacked child (the first only for `verifier_args`), fetches the parent's commits by SHA as data, merges a stacked head with `train_merge_async.py` (non-stacked heads keep `gh pr merge`), and after a failed audit halts the lowest open `train:N` PR via `audit-stop`. `update-branch` is skipped for any PR with a `stack` key. No `schedule` trigger. Tests: `tests/unit/test_train_facts.py`, `tests/unit/test_update_behind_workflow.py` (static invariants and mutations). The merge client now fetches the squash commit (and the head, if missing) by SHA before its audit. A BEHIND stacked PR halts in train mode and is skipped with a warning in update-only mode. Dynamic test: `tests/integration/test_update_behind_workflow_dynamic.py` (real bash, fake `gh`). Needs the scratch-repo rehearsal before it is enabled.
- ADR 0037 PR 3 (merge client only, not wired into the workflow): `scripts/train_merge_async.py` merges a verified stacked head through `PUT merge-async` with `merge_method=squash` and an always-present lowercase 40-hex `sha`, polls every 3 s up to 180 s (then re-reads the PR after 60 s), and audits in the same run (`merge_commit_sha` has exactly one parent, `tree(S) == tree(H)`, its parent is an ancestor of H). It prints `{outcome: merged|wait|halt, reason, audit}` and writes the `audit-stop` file. Only a 202 whose `expected_head_sha` equals H is polled. Evidence-based deviation from ADR step 7: a 409 (a request already in flight, unpinned as far as the client can tell) is a `wait`, never adopted and not a sticky halt. The audit also refuses S == H and a parent equal to H. Tests: `tests/unit/test_train_merge_async.py`, `tests/integration/test_train_merge_async_audit.py`.
- ADR 0037 PR 2b (fix): `scripts/train_step.py` `decide` halts, never returns `update`, for a stacked head that is `BEHIND` (stack record present, position 1 or 2): the rehearsal showed `update-branch` on a stacked child returns HTTP 403, and a BEHIND child cannot merge under strict checks. The pending wait still comes first. Non-stacked heads are unchanged. Update-only mode has no facts, so PR 4 must keep it off stacked heads. Tests: `tests/unit/test_train_step_stack.py`.
- ADR 0037 PR 2 (decision logic only, the workflow is untouched): `scripts/train_step.py` accepts lists that are not filtered by base (`baseRefName`, absent means `main`), so the train head is the lowest `train:N` among all open PRs; the new optional `decide --facts FILE` (the head's facts record, strictly parsed, malformed exits 2) and `--merge-train-stacks on|off` select the stacked path by the stack record alone, wait up to 10 minutes after the parent's merge instead of merging or halting, and emit `verifier_args` for the verifier; the new `audit-stop` subcommand names the lowest open `train:N` PR to halt after a failed audit. With no new inputs the output is unchanged. Tests: `tests/unit/test_train_step_stack.py`.
- ADR 0037 PR 1 (verifier only, no caller): `scripts/train_verify_head.py` gains rule h and the all-or-none arguments `--parent-reviewed`, `--parent-head` and `--parent-merge`. With them, the rebased head of a stacked child must be `X + (R_child - R_parent)` (h1 to h4), its update merges must pass rules a to g against that series (h5), and the parent's final head must be its reviewed commit (h6); the `R == H` shortcut does not apply. Tests: `tests/integration/test_train_verify_head_native_stack.py`.
- ADR 0035 review leftovers: the impact-unknown test now covers `StoreError`, `ConfigError` and `LogError`; the orphan-count test asserts the included and not-included wording unconditionally; `reverse_registration` stores a blank `--note` as `None`, so the CLI and the GUI log the same event (the view passes the note verbatim); the registration view uses `label=` for widgets (Panel 2.0 deprecates `name=`).
- ADR 0035 PR 4: `registration_view` gains the Reverse and Active registrations sections (`ReversalForm`): a read-only table of active registrations (record, candidate, rule, reviewer, time), a reason select that is exactly `REVERSAL_REASONS`, a note box (required for `other`), and one warning confirmation fed by `reversal_impact` (orphaned-decision count, whether the paper is included; if the impact cannot be read the alert says so and Reverse stays available). The button calls only `reverse_registration`; refusals show verbatim in the shared `role="alert"` pane and success states that it takes effect at the next `prismabib build <slug> --rebuild` (a plain build reuses the store) and the decisions stay in `decisions.jsonl`. Tests: every reason code, `other` without a note, reviewer/note pass-through, CLI/GUI parity, orphan count then rebuild, impact-unknown, never asking impact for a non-active id, and the widened `ast` import boundary.
- ADR 0035 PR 5: how-to `docs/how-to/register-and-reverse-candidates.md` for the registration view (Register, Reverse, Active registrations): the steps, the verbatim refusal messages, the reversal warning and its single confirmation, that Layer 1 changes only at the next `prismabib build --rebuild`, the accessibility checks and what they do not claim, and the warning to run `screener()` and the registration view in separate notebooks. Linked from the getting-started tool table and the How To nav.
- ADR 0035 PR 3: `capture.registration_ui.registration_view(project, *, reviewer)`, the Panel Register form (candidate picker, exactly-one payload picker, side-by-side match table, near-match confirmation checkbox, `role="alert"` refusal region). It calls only `register_candidate(..., source_level=4)`; `KEY_MAP` is unchanged. Tests: CLI/GUI parity, refusal leaves log bytes and sidecar unchanged, `ast` import boundary, `KEY_MAP` guard, labelled widgets; also closes PR 2 test gaps (`preselected_rule` ambiguity, deterministic response order, unsealed runs skipped). The Reverse and Active registrations sections landed in PR 4.
- ADR 0035 PR 2 (no Panel yet): `prisma.impact.reversal_impact` (read-only count of current decisions a reversal would orphan, and whether the record is in `M_full`) and the pure view models in `capture.registration_ui` (candidate rows, exactly-one response options, match table, near-confirmation state, reason options, note predicate, confirmation text). Tests pin them against `FlowCounts.included`, `REVERSAL_REASONS` and an `ast` import boundary.
- ADR 0035 PR 1 (no behaviour change): `capture.candidates.near_rule` names which near rule fired (`same_title_other_year`, `title_prefix` or `None`) and `near_matches` is now a filter over it; the writer's private `_satisfying` is the public `capture.registrations.matching_works`. Tests pin both against the writer and each other.
- Dashboard Corpus browser shows an `origin` column (`scopus` or `registered`, from the `records_all` view; ADR 0032 consequence on `viz/dashboard.py`).
- CLI: `prismabib register`, `reverse` and `registrations` over the registration writer (ADR 0029/0032/0033): register a pasted candidate from a captured OpenAlex response (`--payload`, `--match-rule`, `--confirm-near`), reverse by event id with a closed `--reason` (`--note` when `other`), and list active registrations read-only. `supersede` stays build-time only.
- `numbers.json` keys `citations.registered_unavailable` (ADR 0029 Consequence 7) and
  `methods.registered_sentence` / `methods.orphaned_decisions_text` (ADR 0032 C8, ADR 0033 §3),
  usable as `{{...}}` placeholders; empty string when there is nothing to say. Golden key and
  value snapshots re-baselined. **Breaking for templates: one new required key**,
  `citations.registered_unavailable`; `fill` now treats the two `methods.*` keys as optional
  (they may be left uncited).
- `docs/methodology/limitations.md`: the registered-records limitations ADR 0032 requires;
  `prisma-mapping.md`: what reversal and supersession do to the counts.

- Registration hygiene: `IdFactory`/`MonotonicUlidFactory` move to the neutral `prismabib.ids`
  (still re-exported from `prismabib.prisma.events`); the build refuses any Scopus record id
  beginning `registered:` (V9); tests pin that a failed build never touches
  `registrations.jsonl` and that a registration needs a sealed OpenAlex body.
- OpenAlex `select` now also requests `type`, `primary_location` and `primary_topic`, which
  registrations need ([ADR 0032](docs/architecture/adr/0032-registered-records-table-and-classification-map.md)
  Decision 2). Captures made before this lack them and cannot back a registration.
- Scopus enrichment cascade steps, `search_standard_by_dois` and `abstract_meta`, with opt-in
  handling of refused views (#140, [ADR 0028](docs/architecture/adr/0028-field-level-fallback-cascade.md)).
- Candidate intake from pasted Google Scholar rows, with DOI enrichment and conflict events
  (`capture/candidates.py`, #139).
- An OpenAlex adapter (`sources/openalex.py`) with opt-in fallback and case-insensitive DOI
  batching (#141).
- A merge train for a reviewed batch of pull requests (`update-behind-prs.yml`, #158; how-to:
  `docs/how-to/merge-train.md`). The workflow also keeps the next pull request up to date after
  each merge and when CI finishes (#142, #143, #151, #157).
- The OpenAlex client sends its key in an `Authorization` header and redacts it from httpx logs
  (#152). A new Layer 0 capture module writes sealed `raw/openalex/<run_id>/` runs, with a
  manifest, resume and an opt-in record. It refuses to write or seal a body that carries the key
  ([ADR 0031](docs/architecture/adr/0031-openalex-responses-are-layer0-runs.md)).
- A pure classification map for registered records: OpenAlex subfields to ASJC codes, work types
  to document types, and source types to venue types, with a version and digest (#154,
  [ADR 0032](docs/architecture/adr/0032-registered-records-table-and-classification-map.md)).
- The store loads OpenAlex topics as a new `openalex-topic` keyword kind
  (`record_keywords.kind` CHECK) and seals OpenAlex runs (#160). A malformed OpenAlex response
  body is recorded but changes no PRISMA flow count
  ([ADR 0030](docs/architecture/adr/0030-openalex-topics-as-a-keyword-kind.md),
  [ADR 0031](docs/architecture/adr/0031-openalex-responses-are-layer0-runs.md)).
- Every store has an empty `registered_records` table and a `records_all` view, and the readers
  moved onto them (#162,
  [ADR 0032](docs/architecture/adr/0032-registered-records-table-and-classification-map.md)).
  The registration events, the writer and `FlowCounts.registered` are not built yet, so nothing
  writes to the table.
- `scripts/prepush.py`, a local pre-push gate that runs ruff, `ruff format` over the whole tree,
  the detect-secrets hook, `mypy --strict`, and the unit and contract tests (#161). How-to:
  `docs/how-to/pre-push-check.md`.
- OpenAlex capture guard (no ADR; Scopus modes, legacy projects and every other command unchanged): in mode `openalex`, `prismabib build` now refuses to write a store when nothing was loaded from the sealed search runs, or when at least 10 works and more than 5% of the works examined were skipped as `malformed_openalex_search_work`, the same two rules and thresholds as the Scopus guard. A malformed copy of a work that is already loaded is a duplicate, not a skip, and refresh runs of a query are not counted. The error says OpenAlex and works, points at `malformed_entries`, and says to capture again; no store is left behind.
- A third answer to the access question in `prismabib init`: `Do you have access to Scopus? [y/n/not sure]` accepts y, n or s (also yes, no, `not sure`) and asks again on anything else. `not sure` records mode `openalex` and prints how to test a key later (`prismabib credentials set scopus`, then `prismabib credentials test scopus`, one request that needs no project; only `--project <slug>` and `doctor --check-scopus` need a Scopus-mode project) and how to switch with `prismabib sources <slug> --set scopus --actor NAME`, which is refused once any OpenAlex search run directory exists or screening decisions exist. The note is printed after the project has been created. Without a terminal the behaviour is unchanged.
- `notebooks/00_connect_credentials.ipynb` wires the Connect Scopus panel into a notebook. It opens the project named by `PRISMABIB_NOTEBOOK_SLUG` if set, else a project-less panel, and points the panel at the `.env` of the repository root (the nearest folder holding `.git`) because a notebook's working directory may be `notebooks/`. The panel still writes only when git ignores the file.
- Taxonomy engine behaviour is stamped (ADR 0039, step 1, no behaviour change). `prismabib.taxonomy.TAXONOMY_ENGINE_BEHAVIOUR` names the matching policy the engine runs (see the case-insensitive change below). `audit_sample_seed` requires a keyword-only `engine_behaviour`, folded into the seed only when it is not `1`, so every pre-ADR audit seed is unchanged. `ReviewQueue` and `CoverageReport` gain a required `taxonomy_engine_behaviour` field, and `CoverageReport` also gains `audit_seeds`, so a quoted agreement rate can be regenerated from the report alone. The `params` of `dimension_distribution` and `dimension_evolution` carry the stamp, so taxonomy figure captions include `taxonomy_engine_behaviour=<n>`. Library callers that construct `ReviewQueue` or `CoverageReport`, or call `audit_sample_seed`, must pass the new arguments.

### Changed

- **Behaviour change: the dashboard year-range filter reaches Geography, Venues, Network and Taxonomy distribution.** Those tabs pass `years=` to the engines instead of ignoring the filter (ADR 0040, PR 5 of 5, #245). Their captions state the range, and the taxonomy-distribution caption no longer says "every year" when a range is set. Reports and exports are unchanged.
- **Behaviour change: an exhausted quota stops a full-text run.** A `QuotaExceededError` from a resolver now ends `prismabib fulltext` instead of failing each remaining record. The run stays unsealed, with its progress and per-run `_http/` cache, and the next call resumes it. The CLI exits `1` with `prismabib: QuotaExceededError` and the message. Any other error still fails only its own record.
- **Behaviour change: `--budget` on `prismabib enrich` counts paid requests only.** `capture_abstracts` counts a call against `budget` only when it reaches the network (`ScopusClient.network_requests`). Replays from the run's `_http/` cache are free, so a resumed run spends its budget on records not yet fetched. The batch boundary is unchanged: `budget=150` on a cold cache still advances the run by 100 records.
- **Behaviour change: a quota reset more than an hour away raises instead of waiting.** `RateLimiter` raises `QuotaExceededError` when a server-reported `X-RateLimit-Reset` is more than `QUOTA_RESET_THRESHOLD_SECONDS` (3600 s) away, rather than sleeping for it. A nearer reset is still waited for.
- **Behaviour change (ADR 0038): a new capture run never replays an earlier run's responses.** The HTTP cache is now per run (`<run_dir>/_http/`: `raw/<run_id>/_http/`, `raw/abstracts/<run_id>/_http/`, `fulltext/runs/<run_id>/_http/`), serves only to resume that unsealed run, and is removed once the manifest is written. Re-running a search or an abstract capture now **spends the query's full quota** (before, a warm `raw/_cache` made it free and sealed a run whose `started_at`, the `retrieved_at` of its citation snapshots, labelled months-old counts as fresh). The same response bodies still give the same `payload_sha256` (S02-AC2 is re-worded accordingly). A cursor or `progress.json` resume is unchanged. Unpaywall and Crossref 404 ("not found") answers are no longer cached. `raw/_cache/` and `fulltext/_cache/` are never read again and are safe to delete; an unsealed abstract run begun before this change re-requests its partial batch once. `capture_fulltext` gains an optional `chain_factory` (exactly one of it and `resolvers=`); `default_chain` gains `cache_dir`; `capture.layout` gains `HTTP_CACHE_DIRNAME`.
- Merge train docs: `docs/how-to/merge-train.md` now says what stacked PRs can and cannot do. A stacked child whose edits touch hunks adjacent to its parent's conflicts with `main` once the parent is squash-merged (`DIRTY`, and the train halts); rules f and g verify a merge but cannot resolve a conflict. The page now recommends one PR for dependent work or a restack between sequential batches, and documents the `train:N` position rule, the closed-unmerged label cleanup, and the resume order (`train:halted` removed before a run). The 2026-10-26 run (#177 to #184) is recorded there.
- Merge train: rule g, clean automerge. An update merge whose tree is exactly git's own clean, attribute-neutral merge of the PR head and main now passes even when both edited the same file (every PR adding a `CHANGELOG.md` bullet no longer halts the batch at the second PR). Conflicts, extra bytes, hand resolution and criss-cross histories still halt; the required CI checks on the merged head are the semantic gate. The verifier tests that expected an overlap halt on a clean merge now expect `ok`.

- Merge train: a stacked (dependent) PR whose edits do not touch hunks adjacent to its parent's now merges in one batch with no manual rebase. `scripts/train_verify_head.py` treats a path that main changed but the PR head already holds (the parent PR's own commits after its squash-merge) as absorbed, and still requires every other path to equal main's change byte for byte; overlaps that are not absorbed still halt. `docs/how-to/merge-train.md` documents what works and what halts.
- **Behaviour change: taxonomy rule patterns match case-insensitively by default (ADR 0039, step 2).** Every field pattern compiles with `re.IGNORECASE`, so `\btransformer\b` matches `Transformer Networks` and `TRANSFORMER`, in both `any` and `none` clauses. A scoped inline flag opts a part out, for example `(?-i:SAR)`. `TAXONOMY_ENGINE_BEHAVIOUR` goes from `1` to `2`. Upgrading changes coding output: coverage usually rises, but a wider `none` (exclusion) clause can also remove a category, and `multi_label: false` dimensions can gain `conflicting` entries. A `papers` distribution over such a dimension raises `ValidationError` (the sum-to-|C| guard, ADR 0023 Decision 4) if a record now has more than one effective category; narrow the rule or append an override to fix it. Audit samples re-draw, because the engine number enters the seed. Overrides are untouched, and engine-1 seeds stay reproducible with `audit_sample_seed(..., engine_behaviour=1)`. In the upgrade commit, bump the `version` of each affected rule file (not enforced by the code).
- Candidate and OpenAlex title matching share one normaliser, `prismabib.titles.normalise_title`. OpenAlex title lookups used to delete punctuation and keep accents, so `Well being: Etudes` did not match `Well-being: Études`. They now match, while `Wellbeing` and `Well-being` no longer match each other. Candidate ids are unchanged. OpenAlex runs sealed before this change still load: when the store is built, a stored title-lookup outcome is accepted if the shared rule or the previous OpenAlex rule derives it from the stored bytes. A work recorded as a match is attached by its stored OpenAlex id, and an outcome that neither rule derives still fails the build.

- ADRs 0028 to 0033 are accepted. They specify the field-level fallback cascade, the
  registration of a candidate as a record, OpenAlex topics as a keyword kind, OpenAlex responses
  as Layer 0 runs, the registered-records table and classification map, and the registered
  count in `FlowCounts`. ADR 0033 supersedes ADR 0007 in full. These are decisions, not
  implementations: the registration code, the `registered_records` table and the
  `FlowCounts.registered` field are not built yet.
- `graphify-out/` is ignored by git (#137).
- CI cancels superseded runs on pull requests only (`concurrency`), gives every job a
  `timeout-minutes` sized from its measured run times (about three times the p90, widened for
  the two slowest jobs), and passes `--durations=15` to the pytest runs (#155).
- `AppendOnlyLog` moved to `src/prismabib/log.py`, below Stage 3, and gained `append_if`, a check
  run under the lock whose return value the caller receives
  ([ADR 0029](docs/architecture/adr/0029-reviewer-registration-of-a-candidate-as-a-record.md),
  section 8) (#153). The 100% coverage gate and the mutation scope moved with it.

### Fixed

- Geography analyses reuse the shared `_citations_for_stage` helper instead of a private copy; an empty stage no longer carries the corpus's citation snapshot into its caption or provenance (#236).
- **A rejected dashboard filter change reverts the controls.** The year-range slider and the taxonomy and citation-snapshot selectors return to the applied value instead of keeping the rejected one. A stale "Filter not applied" message is cleared by a later successful `apply_filters` call as well as by a successful widget change.
- **The ScienceDirect client treats a poisoned cache hit as a miss.** A bad entry in the per-run `_http/` cache is refetched instead of replayed, and the response body must be XML before it is cached (#237).
- **`build_store(rebuild=True)` no longer leaves a partial store.** The rebuild writes `<db>.tmp` beside the store and replaces the store with `os.replace` only on success, so a failed or interrupted rebuild keeps the previous store and leaves no temporary file. If the swap itself fails (on Windows, a file still open in another process or notebook), the old store is kept and the error says so. A plain `build_store()` on an existing store that holds no records, while a sealed run in `raw/` reports results, now raises `StoreError`: re-capture that run or inspect its page files. A rebuild reproduces the same empty store until `raw/` is fixed.
- A poisoned entry in the per-run `_http/` cache (HTML left by an older version or a half-written file) no longer fails every re-run. The Scopus, Crossref, Unpaywall and OpenAlex clients log a warning, delete the entry (`HttpCache.discard`) and refetch. ScienceDirect now also discards a poisoned entry and validates the body before caching it (#237).
- **A 200 response with an HTML or non-JSON body is no longer cached.** The Scopus, Crossref, OpenAlex and Unpaywall clients reject a body that is not parseable JSON before caching it. Scopus also checks the response shape, on fresh and cached bodies, so a bad body is never replayed. An entry already on disk from an earlier version is discarded and refetched (see above).
- **Only the API's own host feeds the Unpaywall and Crossref rate limiter.** The `X-RateLimit-*` headers of a third-party download host are ignored.
- **Full-text downloads are streamed and capped at 100 MiB.** The Unpaywall and Crossref `fetch_bytes` reject a `Content-Length` over `MAX_DOWNLOAD_BYTES` and stop reading at that size. An over-limit file is an `UpstreamError`, which the full-text resolvers treat as a failed candidate.
- **A second client's API key stays redacted.** `register_secret_for_redaction` re-adds the structlog redaction processor whenever it is missing, so a key registered after the CLI capture block has exited is still redacted. The once-only flag is gone.
- **Unpaywall and Crossref error messages and logs carry no query string.** They show only `scheme://host[:port]/path` of a URL, through the shared `redact_url`. The Crossref `mailto=` address, a query, a fragment and any `user:password` are kept out of them.
- `citation_statistics`, `citations_by_year` and `citation_distribution` on a stage with no records now return empty citations, not the whole corpus's snapshots.
- **The screening view no longer renders record text as HTML.** The record, progress and status panes turn markdown-it's `html` option off, so a title or abstract such as `<img src=x onerror=...>`, `a<b and c>d` or `<jats:p>` shows as the stored text instead of live markup or garbled text. A title containing a newline no longer breaks the `###` heading.
- `to_csv` no longer lets a spreadsheet evaluate a text cell as a formula: text cells that begin with `=`, `+`, `-`, `@`, tab or CR now carry a leading apostrophe (numeric cells are untouched). `to_markdown` escapes `|` as `\|` and turns newlines into spaces so a cell cannot add columns or split a row.
- **Figure labels no longer parse `$...$` as mathtext.** A venue such as `Journal of $\foo$ Studies` made `savefig` raise `ParseFatalException`, and `Cost of $5 vs $10` rendered as italic math; `viz/figures.py` now sets `text.parse_math=False`.
- A `QuotaExceededError` that ends `search`, `enrich` or `fulltext` now also says that everything fetched so far is saved and the same command resumes after the quota resets. The rate limiter's message shows the reset as a UTC timestamp instead of a raw epoch.
- **A failed `export` no longer deletes the previous `figures/` and `tables/`.** `export_project` cleared them before computing the numbers, manifest and tables, so an error there left the old `numbers.json` and `manifest.json` describing files that were gone. Everything that can fail is now computed first; output bytes are unchanged.
- Candidate intake (`parse_pasted_rows` and `CandidateEvent.from_row`) rejects a year outside 1000 to 2100, with a per-line reason. The event model is not validated, so candidate logs already written still load.
- Candidate intake rejects a punctuation-only title (`???`, `!!!`, an em dash) that normalised to an empty key and collided on one `candidate_id`. `parse_pasted_rows` reports `line N: title '...' has no letters or digits`. Ids for valid titles are unchanged and pinned by tests; existing logs stay readable.
- Scopus records without `prism:publicationName` no longer count as a venue named `''`. They are excluded from `venues.total`, `venues.top<N>.*` and `top_venues`. The existing `numbers.json` keys are unchanged; the count is now reported in the new optional `methods.venue_unnamed_sentence`.
- **The dashboard sidebar controls are wired.** The year range filters Trends, Keywords, Taxonomy evolution, the Corpus browser and a new per-year citation table in Overview. The taxonomy dimension and citation snapshot selectors take effect, and Overview gains citation statistics as of the chosen snapshot. An empty or single-year corpus no longer produces an invalid slider (Bokeh E-1021). Geography, Venues, Network and the taxonomy distribution are now year-filtered through the engines (ADR 0040; see the entries above).

## [1.0.0] — 2026-10-20

**This release is of the software, not of a completed review.** `prismabib` is
feature-complete against its build plan, and every number it exports is reproducible from a
clean clone on a machine that has never seen this project. It does not claim that a
systematic review has been carried out with it: the reference corpus `Baseball-CVPR` is
screened at title/abstract level for 814 of its 1,293 records, with no full-text decision yet,
so its `included` count is `0` — the absence of a result, not a result.
[ADR 0027](docs/architecture/adr/0027-what-v1-0-0-claims.md) states what this version claims
and what it does not, and `docs/methodology/validation.md` records what was actually
established.

**Three release-checklist items ship unmet and are disclosed here.** First, the mutation kill
rate for `taxonomy/` has not been measured. The weekly mutation job covers `prisma/` only (ADR
0045). The last measured kill rate, 87.14%, covers `prisma/` only. Second, the human screening-throughput timing (S05-AC5, at least 4 records a minute) has
not been measured. Third, the `live` nightly's Scopus test is red from GitHub-hosted runners:
the API key is valid, but the institutional entitlement is bound to campus IP addresses, and a
runner's is not one of them. The same test passes from an entitled network, but it has not been
re-run from one for this release. The documented remedy —
`X-ELS-Insttoken`, already plumbed at `sources/scopus.py` — is with Elsevier. An undisclosed
red test would be dishonest; a disclosed one, with its cause and remedy named, is the ordinary
condition of software that depends on a licensed third-party API.

### Known limitations

Open issues carried into 1.0.0, each tracked on the issue tracker:

- **#60** (closed): the nightly benchmark's persistence budget (100 ms) was exceeded intermittently
  (305 ms on one run, last on 2026-10-18); it has passed in every nightly since, the cause was
  never established, and the issue was closed as not reproducible.
- **#42** — 129 surviving mutants in `src/prismabib/prisma/` are not yet triaged.
- **#50** — `taxonomy.analysis` sits outside the `AnalysisResult` introspective sweep, so it has
  no bit-identity check (S07-AC5).
- **#25** — Stage 10 follow-ups: `commit_is_pushed` staleness, gates typo tolerance, a PNG ADR,
  and five smaller items.
- **#27** — a misleading error when `compound_terms` is a single table instead of a list.

### Added

- **`numbers.json` is now proven reproducible across machines, not asserted to be**
  (BUILD_PLAN Stage 11). `scripts/export_reference_numbers.py` runs the reference pipeline and
  writes the numbers; `scripts/compare_reference_numbers.py` compares what two machines
  produced. CI runs the export from a clean clone on **ubuntu-latest and windows-latest** and
  compares the results — first parsed, for a diagnosable message, then **byte-for-byte**,
  because bytes are the stronger claim and the parsed comparison alone would have missed the
  defect below. The volatile-key allowlist is **empty**, and the comparison refuses to report
  success if fewer than two machines reported — a comparison of one machine against itself is
  the failure this criterion exists to rule out.

  Two GitHub runners rather than two of the maintainer's own machines, deliberately: they
  differ in OS, filesystem, locale and Python build, which are four of the axes this project
  has already shipped machine-dependence defects on, and two laptops would share all four.
  [ADR 0027](docs/architecture/adr/0027-what-v1-0-0-claims.md) Decision 3 states the honest
  limit — both are GitHub-hosted, so a defect specific to that platform would survive.

- **`docs/methodology/validation.md`** — the corpus, the query, the retrieval date
  (2026-09-02), the flow counts as they stand, and, in plain words a reader cannot mistake,
  that screening is incomplete and `included = 0` is therefore not a review result. The
  reference-review delta BUILD_PLAN asks for is recorded as open work rather than invented.

- **Stage 11's acceptance criteria exist.** `S11-AC1`–`S11-AC4` were never declared, so the
  acceptance report said "zero unclaimed criteria" over a set that did not include them — true,
  and meaningless. Three claims land on tests that already existed and were never wired to a
  criterion. The fourth is new: **every version tag on the remote must have a matching GitHub
  Release**, asserted against `git ls-remote`, because a local tag proves only that one machine
  has one, and a reader following a `manifest.json` SHA to an unpublished tag finds nothing.

### Changed

- **`prismabib export` now clears `exports/figures/` and `exports/tables/` before writing.**
  User-visible: files in those two directories are deleted. Previously an artefact from an older
  prismabib — a table since renamed, a figure since removed — survived in the bundle looking
  exactly as current as the files beside it, and inherited `manifest.json`'s credibility, since
  the manifest describes the run that just happened. A researcher could ship a table the code no
  longer produces with nothing to reveal it.

  `exports/` itself is deliberately untouched: a reviewer may keep a manuscript or cover letter
  beside the generated bundle, and deleting their own work is not a cost this guarantee is worth.

- **`exports/figures/` ships SVG only, and the acceptance test no longer assumes it**
  ([ADR 0026](docs/architecture/adr/0026-figures-ship-as-svg-only.md)). BUILD_PLAN Stage 10
  specifies "SVG/PNG"; raster embeds font rasterisation and library versions, so it is not
  byte-stable across machines and collides with Stage 11's clean-clone criterion — the same
  evidence ADR 0025 Decision 8 used to decline pixel comparison. `S10-AC1` previously globbed
  `*.svg`, so a PNG added later would have escaped the criterion entirely and silently; it now
  covers every non-CSV file in `figures/`.

- **`citation_distribution().data` gains a `year` column.** Additive, and it exists so the
  top-cited table can render the year without a second query over the same rows — which is how
  the two definitions came apart in the first place. A record with no year reports `0` rather
  than null, the decision `report/numbers.py` already takes for `corpus.year_min`/`year_max`.

- **Every ADR on `main` now reads `Accepted`.** Five described decisions that had shipped and
  been released while still marked `Proposed` — a reader has no way to tell an in-force decision
  from a suggestion, and four of the five govern code in this very release. A test now refuses a
  `Proposed` ADR on `main`: `main` is the merged state, so nothing on it is still a proposal.

### Fixed

- **The reproducibility harness was not itself reproducible.** `export_reference_numbers.py`
  wrote `numbers.json` with `write_text` and no `newline=` argument, so the same numbers came
  out CRLF on Windows and LF on Linux — a byte comparison across the two would have failed for a
  reason that had nothing to do with the numbers. Found by running it, not by reading it. The
  shipped artefact was never affected: `report/export.py` has always passed `newline="\n"`.

- **`report/tables.py::top_cited_table` ran its own citation query, and had already diverged
  from the engine.** Its SQL carried no PRISMA-stage filter while
  `bibliometrics.citations.citation_distribution` respects the stage asked for — so on a corpus
  whose screening has not run, the exported table listed its most-cited records beside a
  figure 6 whose bar panel had none. Same bundle, same corpus, no error, and nothing to tell a
  reader which one answered "the most-cited papers in this review".

  It now delegates, at `PrismaStage.RAW` — the function's historical, unfiltered scope,
  preserved deliberately: the drift being fixed is *two definitions*, not this table's choice of
  set. Measured on the reference corpus: rows unchanged, values identical, no golden moved.
  ([ADR 0022](docs/architecture/adr/0022-the-analysis-result-contract-and-its-provenance.md)
  Decision 5's principle, applied to the one citation number its original re-pointing missed.)

- **The changelog's link definitions stopped at `0.12.0`**, so nine release headings resolved to
  nothing and `[Unreleased]` pointed at a comparison eleven releases stale. A test now requires
  every heading to have a definition and every definition to span from the release before it.

## [0.21.0] — 2026-09-08

### Added

- **The visualisation layer** (BUILD_PLAN Stage 9): `src/prismabib/viz/` — `theme.py` (one
  validated palette for Plotly and Matplotlib, CIEDE2000, a Machado–Oliveira–Fernandes
  deuteranopia simulation, WCAG contrast, the 300 dpi legibility formula), `figures.py` (all
  nine required figures, each returning a Plotly and a Matplotlib figure), `dashboard.py` (the
  Panel dashboard, nine tabs over one `Corpus` handle).

  **Figures compute nothing** (ADR 0025 Decision 1), enforced by an AST scan over every `viz/`
  module except `theme.py` — whose arithmetic is over palette constants, never over
  `AnalysisResult.data`. That exemption is one file wide and asserted rather than described.

  **The engines moved to make it possible.** Four figures could not be drawn from what Stages 7
  and 8 returned: `network.py`'s `data` is now long-format with node rows carrying frequency and
  cluster; taxonomy gained `AnalysisResult`-returning distribution and evolution functions (the
  latter existed nowhere); and `citations.citation_distribution` was added because every
  existing citation function returns an aggregate and a histogram needs per-record values.

  **Cluster colour is top-three plus "Other", and the caption says how many were folded.** The
  validated palette clears its all-pairs gate for three slots, and a network is an all-pairs
  form. Measured on the reference corpus: the drawn keyword graph has 6 communities, the
  co-authorship graph 16. Sixteen near-equal clusters cannot be told apart by colour under any
  palette, so the figure says "3 of 16 communities shown; 13 folded to Other" rather than
  implying structure it cannot show.

### Fixed

- **Captions dropped the criteria version on exactly the corpus state a reader sees first.**
  `build_provenance` derived `criteria_versions` from the runs contributing to the *stage set*,
  so an unscreened corpus — every corpus, before screening — produced an empty tuple and every
  caption shipped without it. S09-AC2 requires it. The golden claiming that criterion ran at
  `RAW`, a fixture that could not reach the branch, and a unit test asserted the omission was
  correct. Provenance now falls back to the store's own runs: which protocol a corpus was
  captured under is a fact about the corpus, not about how many records survived screening.

- **The arithmetic guard scanned one file and permitted `len()` unconditionally.** A review
  demonstrated two derived numbers computed inside a figure body and rendered into a caption,
  with the whole suite green. Seventeen aggregation spellings passed — `statistics.mean`,
  `functools.reduce`, `operator.truediv`, `math.fsum`, polars' `cum_sum`, `numpy.divide`,
  `sorted(xs)[-1]`, `len(<comprehension>)`. The scan now globs the package, pins each of those
  spellings, and whitelists the two `len()` call sites the exemption was actually written for.
  `dashboard.py`'s own `min(years)`/`max(years)` — a second definition of the corpus's year
  range, derived in the view layer — was caught by the widened scope.

- **The dashboard's consistency guarantee was a comment.**
  `test_dashboard__filter_change__all_tabs_read_the_same_corpus_handle` recorded the handle from
  its own loop, so it compared `self._corpus is self._corpus` nine times; a tab injected with a
  private `Corpus` left the suite green. And `_load_taxonomy` really did open its own handle,
  ignoring one a caller supplied. The handle is now recorded where a tab reads it.

- **A filter change updated one tab of nine.** `apply_filters` refreshed the single pane
  `Trends` registered, leaving six tabs showing pre-filter data — and S09-AC4's <1 s budget was
  measured against that one redraw rather than the filter change the criterion describes.

- **The Plotly network figure never stated the cluster fold.** It reached Matplotlib only, and
  the dashboard and notebook both render Plotly — so the surface a reviewer actually looks at
  painted three colours over sixteen communities and said nothing.

- **The taxonomy tabs hardcoded `PAPERS`** instead of each rule file's declared `counting_unit`,
  captioning a multi-label dimension "counting_unit=papers" while its counts summed past the
  paper count.

## [0.20.0] — 2026-09-07

### Added

- **The taxonomy engine** (BUILD_PLAN Stage 8): `src/prismabib/taxonomy/` — `schema.py`
  (per-project dimension declarations, `CountingUnit`), `rules.py` (the YAML regex DSL, every
  defect raising at load rather than at match time), `coder.py` (a pure function of corpus,
  rules and overrides), `overrides.py` (the append-only human-override log), `review.py` (the
  priority queue, the coverage report and the audit agreement rate).

  **Assignments are computed, never stored** (ADR 0023 Decision 1). ADR 0018 fixed the rule
  that any Layer 1 table must be a function of Layer 0, and an assignment is a function of
  Layer 1 *and the rule files*, which live in the project's own repository on their own
  cadence. A `taxonomy_assignments` table would therefore be one `build --rebuild` could not
  reproduce. Deterministic, idempotent, and "overrides survive a rule-version bump" are
  properties of a pure function rather than invariants a store must maintain.

  **An override carries the complete category set for a `(record, dimension)` and replaces the
  rules' output for it** (ADR 0023 Decision 3, amending ADR 0005's singular sketch). A reviewer
  who overrides has read the paper; leaving a rule-assigned `cnn` beside a human `transformer`
  dilutes the judgement with the noise they were asked to correct. `categories: []` — "a human
  looked and nothing applies" — is a state the singular form could not express at all, and is
  kept distinct from "nobody looked" everywhere a distribution is produced.

  **Distributions carry three buckets**, a category, `reviewed_none` and `uncoded`, and then
  sum to exactly `|C|` (Decisions 4 and 4b). A distribution that silently omits the records
  nothing fired on overstates every category's share — the same argument as Stage 7's
  geography `UNK` bucket. Both bucket names are refused as categories by the schema loader.

### Fixed

- **The audit agreement rate could never be computed.** Not "was wrong" — was permanently
  `None`, for every corpus, with no reviewing pattern that escaped it. The review queue
  excluded pairs a human had already reviewed (correct for a work list) and the audit sample
  was drawn from that same pool, so every sampled record was by construction one with no
  override; the rate looked up overrides that could not exist. Reviewing a sampled record
  removed it from the pool and the next run re-drew a different sample.

  This is the number ADR 0005 designates as the *sole* validator of rule content. ADR 0023
  Decision 5b separates the two roles: the audit sample is a **designated set**, stable across
  reviewing progress and a function of `(project, dimension, rule version, corpus)` — exactly
  what the seed already digested — while the queue presents its outstanding members as work.

  The second half was worse: the coder drops a rule row once an override stands, so "what did
  the rules say?" returned the empty set for exactly the records being judged. Ten reviewers
  unanimously *agreeing* with the rules would have read as **0% agreement**. Superseded rule
  assignments are now retained, which also gives the queue a source for "what the rules
  currently say" about a record already reviewed once.

- **`confidence` affected nothing.** It was a field a rule author could set to anything,
  including `0.0`, that no code path consumed, while a single corpus-wide agreement rate
  averaged every firing rule — moving whenever the *mix* of categories in a corpus moved and no
  rule had changed. Agreement is now also reported per confidence band (Decision 5c), with a
  record placed by the weakest confidence among its assigned categories. Filtering the pool by
  a threshold was the obvious alternative and is backwards: it leaves the rules whose author
  already expects them to be wrong permanently unaudited.

- **`taxonomy/dimensions.yaml` and the override log were untracked**, in the project template
  and in the existing project. `dimensions.yaml` is the closed category set every rule file and
  every override event validates against; untracked, the override log commits to categories
  whose definition has no history, so a replay recovers which category a reviewer chose but not
  what the dimension declared at the time. The template's `if not exists` guard by design never
  reaches an existing project, so `projects/Baseball-CVPR/.gitignore` is updated directly.
  Verified afterwards that `raw/`, `store/`, `exports/` and `fulltext/` remain denied.

- **An override naming a category the schema does not declare was counted into existence.**
  `OverrideLog.append` validates against the schema and so does the rule loader, but
  `OverrideLog.load()` deliberately does not — re-validating an append-only log on read would
  let a schema edit retroactively corrupt a reviewer's past verdict. So `distribution()`'s
  `counts.get(category, 0) + 1` invented a bucket outside the closed set. The worst case is a
  log written before this release, when `uncoded` was still a legal category name: the count
  landed in the *real* `uncoded` bucket, the sum still equalled `|C|` so the counting guard saw
  nothing, and `build_coverage_report` reported the same record as human-coded. Two views of
  one record, contradictory, no error. Now refused where the number is produced.

- **The `INACCESSIBLE` guard's module exemption was too wide, twice over.** Waiving the whole
  scan for a log-owning module let `AppendOnlyLog(model=DecisionEvent)`, `append_event(...)` and
  the full `append(...)` signature pass unflagged inside `taxonomy/overrides.py` — the first of
  which ADR 0024 Decision 3 says is refused *outside* `prisma/log.py`, in the PR landing that
  ADR. The waiver now applies to the `write_event` rule alone, and its narrowness is asserted
  rather than claimed in a comment: three revisions of this guard each moved the hole instead of
  closing it, because nothing tested what the exemption let through. `write_event` is also
  matched on the bare attribute name now, which closes `store = log._store;
  store.write_event(e)` — an alias every receiver-shaped version of the rule missed.

- **The audit sample's confidence-band placement was asserted by nothing.** ADR 0023 Decision
  5c says a record is placed by the *weakest* confidence among its assigned categories, so a
  record coded partly by a `0.6` rule is not laundered into the high band. The test fixture
  declared no `confidence` at all — every category defaulted to `1.0`, every record landed in
  one band, and `min`, `max` and "first category wins" were indistinguishable. Injecting
  `min` → `max` left the whole taxonomy suite green, while the test's own docstring claimed a
  fixture property (`supervised` at 0.9) that was never true of any file.

- **Two rule files covering one dimension silently last-wins.** Everything downstream keys on
  the dimension id, so the second file replaced the first's seed and designated sample while
  the queue accumulated the union of both draws: a reviewer audits records the agreement rate
  never measures, and the recorded seed cannot regenerate the sample beside it. Refused now.

### Changed

- **`prisma/log.py`'s durability mechanics are extracted into one `AppendOnlyLog`**, composed
  by both `DecisionLog` and the new `OverrideLog` (ADR 0024). Verified byte-identical: same log
  and sidecar bytes, same syscall order, byte-identical Windows byte-range locking, and it
  reads the reference project's real 842-event log with its sidecar validating.

  Two things land with it, because the extraction is what made them necessary:

  **The write ordering is now tested.** Injection showed it was protected by nothing — writing
  the sidecar before the data fsync left all 282 prisma and taxonomy tests green, as did
  deleting the data fsync outright. The ordering is the whole crash-safety argument: a machine
  losing power between the two comes back with a checksum attesting to bytes that were never
  written, and the next load reports tampering on a log nobody touched.

  **The INACCESSIBLE guard covers the surface extraction opened.** `log._store.write_event()`
  wrote a loadable, fsynced, sidecar-valid `INACCESSIBLE` decision while skipping
  `_validate_business_rules`, as did constructing `AppendOnlyLog(model=DecisionEvent)` — public
  API. Neither needed obfuscation, unlike the evasions the guard already documented. Both are
  now refused, with planted-violation tests, while a class writing to the store it owns is
  still allowed.

  Three `LogError` messages had become less specific — including one that dropped "screening"
  from a sentence ADR 0010 quotes as the log's defining property. Restored by naming the log
  through the composing class.

## [0.19.0] — 2026-09-04

### Added

- **A partial publication year is now marked wherever it is shown, not only where it is
  excluded** (ADR 0022 Decision 3b). `annual_counts` carries an `is_partial` column and puts
  `first_incomplete_year` in `params`; both derive from `runs.started_at`, never the wall
  clock. Found by measuring on the reference corpus, where the frame behind the
  publication-trend figure read `2025: 153, 2026: 139, 2027: 1` with nothing to say that the
  corpus was captured on 2 September 2026 and that 2027 is a single ahead-of-print record.
  Plotted, that is a visible decline which does not exist. CAGR excluded both years and was
  right; the figure a reader actually looks at showed both and said nothing. Stage 9 cannot
  repair it, since its figure functions are forbidden to compute, so the flag has to live in
  the frame.

  `cagr`'s caption now also states `year_start`, `year_end`, `span_years`, `v_start` and
  `v_end`. They were already in `data`, but the caption is the sentence that reaches a
  manuscript, and on the reference corpus the rate is 13.8% anchored on a single 1986 paper.

- **The bibliometrics engine** (BUILD_PLAN Stage 7): `src/prismabib/bibliometrics/` --
  `trends.py` (annual counts, CAGR), `geography.py` (country counts and citation impact,
  `full`/`fractional` counting), `venues.py` (top venues after name normalisation,
  venue-type split), `citations.py` (citation statistics including h-index, by-year
  averages), `keywords.py` (frequency and year-by-year evolution, project-overridable
  stopwords), `network.py` (keyword co-occurrence and co-authorship graphs, seeded Louvain
  clustering, VOSviewer export). Every public function returns an `AnalysisResult` --
  `data`, `params`, and a `Provenance` (corpus size, PRISMA stage, retrieved-at, sealed
  run ids, criteria versions, citation snapshot) -- with a generated `caption()`, per
  [ADR 0022](docs/architecture/adr/0022-the-analysis-result-contract-and-its-provenance.md).
- `Corpus.venues`, `Corpus.affiliations`, `Corpus.authors` -- the frozen Stage 3 `Corpus`
  contract's first amendment (ADR 0022 Decision 9), following `Corpus.records`/`Corpus.keywords`'s
  own PRISMA-stage delegation exactly.

### Changed

- **`report/numbers.py::_venue_numbers`/`report/tables.py::top_venues_table` and
  `report/numbers.py::_citation_numbers` now delegate to the bibliometrics engine**
  (ADR 0022 Decision 5) instead of each running its own query. `venues.total` and the
  top-venues table now group by a normalised venue name (casefold, collapsed whitespace, a
  stripped leading "The", a stripped trailing parenthetical *when it is purely a year*,
  unified `&`/`and`) rather than by Scopus's exact `name` string.

  **Measured on the reference corpus: nothing moved.** `venues.total` 769 → 769, every
  `citations.*` key identical, no golden changed -- not one rule fires on any of its 769
  venue names. The variants that corpus actually carries are conference editions ("...
  WACV 2020" beside "... WACV 2024"), which the rules cannot reach by design, because the
  difference is a year and not formatting. The value delivered is therefore the
  *delegation* -- one definition of "a venue" shared by `numbers.json`, the top-venues
  table and the bibliometrics engine, so they cannot disagree -- and not a deduplication
  effect. `venues.total` counts distinct venue name strings, with a recurring conference
  appearing once per edition; recorded as a limitation, with folding left to a future
  declared normalisation mode.

## [0.18.0] — 2026-09-04

### Fixed

- **The coverage table claimed refusals that never happened.** It read
  `IEEE | 17 records | 0 resolved | 17 refused` — which in a methods section says *we were
  denied 17 IEEE papers*. We never asked IEEE: ScienceDirect, Elsevier's API, refused, and it
  never held them. `Nature Portfolio | 1 refused` was worse — that record is in *Scientific
  Reports*, fully open access, and was in fact resolved from it. Closes #36.

  A refusal is now recorded as an entitlement gap **only when the refusing resolver could have
  served that record's publisher**. ScienceDirect is Elsevier-only by construction; Crossref
  TDM, open access and the manual drop are not constrained, so a refusal from one of them *is*
  an entitlement question about whatever record it was asked about.
  [ADR 0021](docs/architecture/adr/0021-entitlement-refusals-are-attributed-to-a-publisher.md)
  — no fifth status, no schema change: `NULL` already meant "not an entitlement question".

  **An unidentifiable publisher records `NULL`, never `false`.** The asymmetry is deliberate:
  over-reporting is an active false statement in a methods section, under-reporting only an
  omission from a limitations paragraph.

  **The attribution is derived in Layer 1, not stored in Layer 0** — which is what makes the
  fix reach data that already exists. Applying it at capture time corrected new attempts and
  left every sealed run alone, so the corpus that exposed the defect still read "IEEE: 5
  refused" afterwards; re-resolving to repair a *label* would re-spend a weekly quota. Layer 0
  keeps recording the raw fact (this resolver was refused) and `prismabib build --rebuild` now
  re-interprets every historical run at no cost. Measured on the real corpus: ScienceDirect
  refusals 11 → 2, exactly the two Elsevier records, with IEEE (5 → 0), Springer (3 → 0) and
  Nature Portfolio (1 → 0) no longer charged for a refusal from an API that never held their
  papers. ACM's single Crossref TDM refusal stays, correctly — that resolver is unconstrained.

- **An unentitled key is now detected early.** A consecutive-refusal breaker aborts once N
  genuine refusals come from one resolver that has resolved nothing — the robust form of
  `enrich.py`'s first-record probe, which does not transfer here: under the rule above a
  ScienceDirect 403 on a non-Elsevier record is not a refusal at all, so a first-record probe
  would sit un-armed on a corpus where Elsevier is a minority. "Genuine" means the breaker
  applies the attribution rule itself rather than reading Layer 0's raw `entitled`: counting
  raw refusals would abort the whole chain — Crossref TDM and open access included — for a
  user whose key is fine but whose first records are another publisher's.

### Added

- Four DOI registrant prefixes seen in a real corpus: `10.1117` SPIE, `10.1541` IEEJ,
  `10.2478` Sciendo, `10.5220` SciTePress. `10.23919` is left unmapped with a comment — it is a
  shared conference-proceedings prefix used by several organising bodies, and a table that
  guesses is worse than one that says it does not know.

## [0.17.0] — 2026-09-04

### Added

- **A Crossref text-mining resolver**, second in the chain (ScienceDirect → Crossref TDM →
  open access → manual drop). Crossref's free, keyless API exposes publisher-declared
  text-mining links; TDM yields the publisher's own full text — the version of record —
  whereas an open-access copy may legitimately be an author preprint. Only bytes that sniff as
  a PDF are accepted, and a TDM link whose host a dedicated resolver already covers is skipped,
  so an Elsevier record is not refused twice for one cause and the coverage table does not
  report two entitlement gaps where there is one. See
  [ADR 0020](docs/architecture/adr/0020-crossref-tdm-and-assisted-manual-fetch.md).

  **Measured yield is small and was known in advance:** 23 of the 29 unresolved records on the
  first real corpus carry no text-mining link at all. It added exactly the 3 predicted. The
  capability is built for future corpora weighted toward Springer, Wiley or Elsevier; the ADR
  records that plainly so nobody re-derives an optimistic number.

- **Assisted manual fetching** — `src/prismabib/fulltext/assist.py` plus
  `scripts/fetch_assist.py`. Opens a batch of DOI links in the operator's browser, watches
  their download directory, identifies each PDF (DOI on page one, else title token containment
  with a margin over the runner-up) and files it under the exact name `ManualDropResolver`
  expects.

  **It automates the filing, never the retrieval.** Every fetch stays human-initiated and
  one-to-one — the script opens tabs and files what arrives. That boundary is deliberate:
  automating the access itself is systematic downloading under most publishers' terms, and the
  consequence of that falls on an institution's whole IP range.

  **Ambiguity prompts and never guesses.** Measured against the six PDFs already fetched, DOI
  matching identified 2 and title containment 5, and the sixth was correctly refused — two
  near-identical titles, runner-up at 0.92. A wrong match is silent, durable, and produces a
  review whose full-text assessment was performed on the wrong paper.

  Not a CLI command: `cli.py` states that it is the non-interactive half of the tool and that
  "decisions are human events, and a CLI is the wrong place to make them". The logic that
  carries the risk lives in `src/` under `mypy --strict` and the coverage gate; only the
  interactive driver sits in `scripts/`, beside the existing hand-fetch tool.

### Changed

- **`prismabib fulltext` now reaches the network even with no credentials configured.**
  Crossref needs no key, so unlike every other resolver it cannot degrade out of the chain
  when a credential is absent. A project with an empty `.env` previously made no request at
  all. Accepted — a keyless lookup for publisher-declared full text is most useful to an
  operator with no subscriptions — but recorded in ADR 0020 as a real behaviour change, along
  with the fact that running the chain fully offline is no longer possible without an explicit
  switch.

## [0.16.1] — 2026-09-03

### Fixed

- **Full-text resolution retrieved nothing on a real corpus.** The first live
  `prismabib fulltext` run resolved **0 of 35**; the same corpus now resolves 6, with no
  mid-chain failures. Three defects, each found by reading what the run reported:

  - **Redirects were not followed.** `httpx` defaults `follow_redirects` to `False`, unlike
    `requests`, and the Unpaywall client is the only one here that downloads from *arbitrary*
    hosts. Repositories redirect constantly — DSpace to a bitstream, a DOI to a publisher,
    http to https. **Six of ten mid-chain failures were 301/302**, reported to the operator as
    "an upstream outage, a network timeout".
  - **No `User-Agent` was sent**, so hosts saw `python-httpx/x.y.z`. The same run drew three
    403s and a 418 from open-access repositories. The client now identifies itself and links
    to the project — deliberately carrying **no email**: Unpaywall receives one as a query
    parameter because its terms require it, but the OA hosts it then downloads from are third
    parties that never asked.
  - **Only one open-access location was tried.** `best_oa_pdf_url` read `best_oa_location`
    alone and fell back to that location's landing-page `url`. **Nine records** were reported
    as having no full text on that basis — Unpaywall *knew* an open-access copy existed.
    `oa_pdf_candidates` now returns every direct PDF link across every location first, then
    every landing page, de-duplicated and capped; the resolver keeps going when a candidate is
    refused, has moved, or turns out not to be a PDF.

- **A resumed run read as though nothing had been resolved.** `records_resolved` counts the
  current call, so a second run over a mostly-finished corpus printed `records resolved 0`
  while six of thirty-five records already had full text — and was reasonably read as the tool
  having failed. The summary now names what was already done and the running total.

### Added

- **`scripts/fulltext_missing.py`** — the records still needing full text, grouped by venue,
  each with its DOI link and **the exact filename the manual drop expects**. What the chain
  cannot reach (paywalled content, hosts that refuse automated clients) is a fetching exercise
  for a reviewer with institutional access; this turns it into a worklist rather than a
  database query. Read-only, spends no quota.

## [0.16.0] — 2026-09-03

### Added

- **Stage 6 — full-text resolution and eligibility.** A resolver chain (ScienceDirect → open
  access via Unpaywall → a manual drop directory, first hit wins), XML and PDF extraction, and
  a `prismabib fulltext` command. Two new Layer 1 tables, `fulltext_assets` and
  `fulltext_sections`. See
  [ADR 0019](docs/architecture/adr/0019-fulltext-resolution-and-coverage.md).

  The stage exists to stop an entitlement limit biasing the corpus. The ScienceDirect API
  serves Elsevier only, so defining "accessible" as "ScienceDirect returned text" would make
  the corpus Elsevier-weighted and every downstream venue and geography statistic wrong.
  Three rules enforce that, each verified by injecting its own violation:

  - **A 403 records `entitled = false` and the chain continues.** A refusal is an entitlement
    gap, not an absent paper. `entitled` is three-valued — `true` accessed, `false` refused,
    `NULL` not an entitlement question — because collapsing refused into unavailable is the
    bias itself.
  - **`INACCESSIBLE` can only be written by a human**, enforced by tests that walk the source
    AST and fail if any module outside `screening/`/`cli.py` spells out the literal
    `reason_code="INACCESSIBLE"` construct, or calls `DecisionLog.append`/`append_event` at
    all. That is a narrower guarantee than "no code path can, by construction" — one line of
    indirection defeats a syntactic match — but it is exactly the failure mode this stage has
    shipped in practice, and a reviewer auditing a diff for the literal string always finds
    every real call site. Exhausting the chain returns `None` and writes no decision event:
    exhaustion is not a verdict.
  - **Publisher is derived from the DOI registrant prefix**, never from the resolver that
    succeeded — deriving it from the resolver is circular, making every resolved paper Elsevier
    by construction and every unresolved paper publisher-less, so the table could never show a
    gap. New `src/prismabib/publishers.py`, the same closed-table shape as `countries.py` and
    `asjc.py`.

  The publisher coverage table reports **records attempted**, resolved, refused and coverage %,
  not just a share of what was resolved. A publisher refused across the board has no resolved
  records and would otherwise vanish from the table entirely.

- **Full-text resolution now writes Layer 0, not Layer 1 (ADR 0019 Decision 0).** Review of the
  PR above found that `fulltext_assets`/`fulltext_sections` were the first Layer 1 tables not
  derivable from Layer 0: `build_store(rebuild=True)` after a resolution run — the documented,
  recommended command whose own output claims "deleting it and running this again loses
  nothing" — silently discarded every resolved asset and every recorded refusal. Resolution is
  now a **capture**, exactly like `prismabib search`/`prismabib enrich`: it seals
  `projects/<slug>/fulltext/runs/<run_id>/` (`attempts.jsonl`, content-addressed `assets/`,
  `manifest.json`), and `prismabib build --rebuild` rebuilds `fulltext_assets`/
  `fulltext_sections` from those sealed runs. `prismabib fulltext` writes Layer 0 only now; a
  subsequent `prismabib build --rebuild` is required to see results in the store, the same
  two-step shape `prismabib enrich` already has.

  Alongside that restructuring, review found and fixed several defects, each verified by
  injecting the original bug and confirming a new or amended test fails against it:

  - A resolver failure other than an entitlement refusal (an upstream 5xx exhausting retries, a
    network timeout) aborted the *entire run*, discarding whatever the chain had already learned
    about the failing record (including an earlier resolver's refusal) and leaving every later
    record unattempted. `resolve_fulltext` now catches it, raises
    `FullTextResolutionError` carrying the partial attempts, and `capture_fulltext` persists
    them and moves on to the next record.
  - `ELSEVIER_SD_API_KEY=` (the empty value `.env.example` ships) constructed a working-looking
    `ScienceDirectClient`, sent an empty key, got a 401, and aborted the chain before
    `ManualDropResolver` — which needs no credential — ever ran. Fixed to treat an empty secret
    the same as an absent one, matching `UnpaywallClient`'s existing check.
  - Any bytes returned with HTTP 200 were accepted as a resolved PDF, including the HTML landing
    page `best_oa_pdf_url` falls back to when no direct PDF link exists — silently zero-section,
    permanently "resolved", overstating coverage. A response is now verified (`Content-Type` and
    `%PDF-` magic bytes) before being accepted; a non-PDF is `entitled=NULL` and the chain
    continues.
  - A Cloudflare-style 403 from an open-access host was retried five times with exponential
    backoff before being raised anyway, because it shared `UpstreamError` with the 5xx case the
    retry predicate actually exists for. Split into a retried `_RetryableUpstreamError` subclass
    (5xx only) and a non-retried base `UpstreamError` (everything else).
  - `fulltext/manual/<record_id>.pdf` embeds `:` (the `scopus:` namespace prefix) — legal on
    POSIX, illegal on NTFS, including the NTFS mount this repository is developed on. Sanitised
    via `manual_drop_path`.
  - The coverage-by-resolver/by-publisher tables existed with no caller in `src/` at all; wired
    into `report/tables.py::build_tables`, so `prismabib export` now writes them alongside every
    other Stage 10 table.
  - Fetched full text was cached under `raw/_cache/`, next to the Layer 0 archive `fulltext_dir`
    exists specifically to keep licensed content away from. Moved under `fulltext/_cache/`.
  - `10.24963` (IJCAI's registrant prefix) was mapped to "AAAI" in `publishers.py`, misattributing
    every IJCAI paper and leaving AAAI's real prefix (`10.1609`) unmapped. Fixed, and all 39
    prefixes now carry an independently-transcribed test case (5 did before).
  - `run_fulltext_resolution(project, record_ids=[...])` opened its one Layer 1 connection
    read/write, which bypasses `store.db`'s stale-schema guard entirely — a pre-v0.16 store
    raised a raw `duckdb.CatalogException` instead of the guard's actionable
    `prismabib build --rebuild` message. Every path now opens read-only first.
  - The AST guard enforcing "only `screening/` may write `INACCESSIBLE`" is now joined by a
    second check forbidding `DecisionLog.append`/`append_event` outside `screening/`/`cli.py`
    entirely — narrower than "no code path can, by construction" (documented as such, alongside
    ADR 0019 and this entry, rather than left overstated).

  **Goldens.** `reference_table_checksums.json`'s `row_counts` gains four new zero-valued keys
  (`fulltext_runs_loaded`, `fulltext_assets_loaded`, `fulltext_sections_loaded`,
  `unmatched_fulltext_record_ids`) — `StoreStats` grew fields to report the new Layer 0 fold-in,
  and the reference project has no full-text runs. Every existing value is byte-identical;
  `table_checksums` (including the two empty-table digests) is unchanged.

## [0.15.2] — 2026-09-01

### Fixed

- **The screening notebook served a blank page when its project did not exist.** The notebook
  defaults to `PRISMABIB_NOTEBOOK_SLUG=reference`, a fixture that exists only under the test
  fixtures, so anyone screening a real project got `ConfigError` on the first cell. Under
  `panel serve` that kills the whole document: the browser receives a valid **HTTP 200** page
  of about 4 KB with no content, and the traceback goes to the terminal — which someone who
  launched with `--show` is not looking at. A blank screen is the least debuggable failure a
  UI has.

  The startup error is now caught and rendered *in the page*, as a red **Screening cannot
  start** block quoting the error and giving the exact command with the slug set. The
  notebook's prose renders alongside it instead of vanishing. The working path is byte-for-byte
  unchanged — verified by screenshotting the served screener in Chrome before and after.

- **`docs/how-to/run-the-demo.md` and `docs/getting-started.md` told you to run the notebook
  without setting the slug**, which is exactly how the blank page is reached. Both now show
  `PRISMABIB_NOTEBOOK_SLUG=<your-slug>` and explain why it is needed.

## [0.15.1] — 2026-09-01

### Fixed

- **A store built before v0.15.0 crashed with a raw DuckDB `CatalogException`.** v0.15.0
  added two tables, and `schema.sql` is applied once at creation rather than migrated, so
  every existing store was missing them — `prismabib flow` on any pre-v0.15.0 project died
  with `Table with name record_subject_area_coverage does not exist! Did you mean
  "record_authors"?`, an internal error shown to a researcher who did nothing wrong and had
  no way to read it as "rebuild your store".

  A read-only `connect()` now names the missing tables and says exactly what to run, and that
  rebuilding re-fetches nothing and spends no API quota. A database missing *every* table was
  never a Layer 1 store at all and still gets the existing, better "does not look like a
  Layer 1 store" message. Regression introduced in v0.15.0 and found by running the released
  build against a real project.

## [0.15.0] — 2026-09-01

### Added

- **`subject_areas` works.** Sealed `raw/abstracts/` runs now load into Layer 1, so a project
  that has run `prismabib enrich` can filter on ASJC subject areas and report the exclusion
  in its PRISMA diagram as `by subject area: N`. This is the Layer 1 half of
  [ADR 0011](docs/architecture/adr/0011-abstract-retrieval-for-subject-areas.md), which was
  split into two PRs in v0.8.0 and of which only the Layer 0 half shipped — enrichment has
  been writing payloads nothing read for four releases. See
  [ADR 0018](docs/architecture/adr/0018-abstract-runs-in-layer-1.md) and #31.

- **Two new Layer 1 tables** (third addition to the frozen schema, after ADRs 0012 and 0013):
  `abstract_runs` carries each enrichment run's provenance including its `payload_sha256`, and
  `record_subject_area_coverage` records per record whether Scopus assigned areas, assigned
  none, returned 404, or refused with 403. **A record with no coverage row was never asked** —
  that third state is why the table exists. "We restricted to computer science and this paper
  carries no classification" and "we restricted to computer science and never looked this
  paper up" are different methodological claims, and `subject_areas` alone could not tell them
  apart.

  `runs` gains no row from an abstract run, so `identified` is unaffected — an abstract run
  identifies nothing (S02-AC5), and a test asserts it.

- **A half-enriched corpus is refused rather than filtered blind.** Once enrichment has been
  run at all, a record that was never looked up makes `subject_areas` unenforceable and the
  engine raises, naming how many records remain and that enrichment is resumable. Without
  this, such a record passes the filter for the same reason a genuinely unclassified one
  does, and the diagram reports one "excluded by subject area" figure computed over an
  unknown fraction of the review — an exhausted quota, an interrupted run or a `--budget`
  cap all produce that state. A corpus that was never enriched is *not* refused on these
  grounds: sparse data is what the "no data, so passes" branch deliberately tolerates.

### Changed

- `prismabib build` reports the new counts, and `StoreStats` gains `abstract_runs_loaded`,
  `record_subject_area_coverage_loaded` and `unmatched_abstract_record_ids` — a record present
  in an abstract run but absent from `records` is skipped and counted, never silently dropped. On the `rebuild=False` reuse path that field has no table to be read back from, so
  `prismabib build` says so explicitly instead of printing nothing — a line that appears only
  when non-empty cannot be told apart from "nothing was skipped".

- **Subject-area extraction from an abstract payload takes `@code` only**, never the
  `@code or $` fallback the search-entry path uses. `capture.enrich` already treats an entry
  without a code as *no* evidence of codes and seals such a record `no_subject_areas`; the
  lenient reader made the layers contradict each other, storing `"Artificial Intelligence"`
  as an area code, marking the record `assigned`, and then **excluding** a record Layer 0 had
  said to keep.

**No published number moves.** The reference fixture declares `subject_areas: []` and has no
abstract runs, so every golden value is byte-identical; `reference_table_checksums.json` gained
two empty-table digests and altered nothing.

## [0.14.0] — 2026-09-01

### Fixed

- **`subject_areas` matched nothing, and would have inverted the filter the moment anyone
  enriched a corpus.** Scopus returns each subject area as `@code: "2202"` *and*
  `@abbrev: "ENGI"`; Layer 1 stores `@code`, while `criteria.yaml` teaches — and researchers
  write — the four-letter form. `{"2202"} & {"engi"}` is empty, so the comparison could never
  succeed. Because a record with *no* subject-area data passes by design, the result was
  precisely backwards: every **enriched** record excluded, only records that failed to enrich
  kept. On a four-record corpus with `[COMP, ENGI, MATH, MULT]`, three were excluded where one
  should have been.

  Both sides are now normalised to ASJC's four-letter grouping through a new checked-in table,
  `src/prismabib/asjc.py`. See
  [ADR 0017](docs/architecture/adr/0017-subject-areas-match-by-asjc-grouping.md).

  **This does not make `subject_areas` usable.** `prismabib enrich` writes Abstract Retrieval
  payloads into `raw/abstracts/`, but `store/load.py` excludes that directory by name and reads
  no abstract payloads, so the filter still has no data and is still refused — ADR 0011 split
  its work into a Layer 0 PR and a Layer 1 PR, and only the first shipped. This fixes the
  comparison, which was independently wrong; the Layer 1 loader is separate outstanding work.
  Running `prismabib enrich` today spends about one quota call per record and changes nothing
  observable.

- **An unmappable subject-area code no longer excludes a whole corpus in silence.** A store
  whose rows are all values the ASJC table cannot map — an entry that arrived without `@code`,
  so the loader stored the human-readable name, or a grouping ASJC adds later — passed the
  "does any record carry a row?" guard and then failed every comparison: whole corpus excluded,
  `by subject area: N` on the diagram, no error. The guard now demands a row it can actually
  use, and unmapped values are logged as `prisma.subject_areas.unmapped`.

- **`replay()` could resolve criteria that were never in force.** `_criteria_at_commit`
  swallowed a validation failure and walked to an older commit, so if two commits declared the
  same `version` and the newer one no longer validated, replay silently recomputed the review
  under the older one. It now raises when the failing commit declares the version being
  searched for — that tolerance was meant for commits declaring *other* versions.

### Added

- **`criteria.yaml` refuses a subject-area code ASJC does not define.** `COMPUTER` matches no
  record and would narrow a review to nothing while reading as a deliberate restriction;
  `1702` names one category but can only be matched at its grouping, so it would silently
  widen to all of `COMP`. Both are refused at load, with the reason, rather than producing a
  plausible wrong number later.

### Changed

- The `criteria.yaml` template no longer says `subject_areas` is "NOT YET ENFORCEABLE" and no
  longer recommends server-side `SUBJAREA(...)` instead. It explains that the filter requires
  `prismabib enrich`, that enrichment must precede screening, and that filtering here rather
  than in the query is what makes the exclusion **reportable** — a record excluded by a
  server-side `SUBJAREA` is never identified, so it can never appear in the flow diagram.

## [0.13.0] — 2026-09-01

### Added

- **Automated exclusions are now reported with reasons.** The PRISMA diagram, `numbers.json`
  and `prismabib flow` break `excluded_automated` down into `year`, `subject_area`,
  `doc_type` and `venue` instead of printing one combined figure. PRISMA 2020 asks for
  exclusions to be reported with reasons, and a single number cannot do that: on this
  project's own corpus the combined 754 turned out to be 673 by year and 81 by document
  type, with the declared subject-area restriction excluding **nothing** — a filter reported
  in the methods section that never removed a record. See
  [ADR 0016](docs/architecture/adr/0016-automated-exclusion-reasons.md).

  A record that fails several criteria at once is attributed to **the first criterion it
  fails**, so the four counts sum to the total rather than exceeding it (on the fixture
  built for this, a naive count of every failure gives 20 against a true total of 10).
  `FlowCounts.assert_consistent()` gains equation 5 to check exactly that; equations 1-4
  keep their numbers. Every reason key is always present, reporting `0` when a criterion
  excluded nothing, so "not filtered" and "filtered, excluded nothing" stay distinguishable.

### Changed

- **`FlowCounts` gains `excluded_automated_by_reason`** (third deviation from the frozen
  contract, after ADRs 0007 and 0013). No existing field or equation changes, and **no
  published number moves** — the goldens gained four keys and altered none.
- `docs/assets/prisma-flow-example.svg` regenerated, since the figure gained four lines.
  Re-read by hand afterwards: 120 identified, 24 excluded (all conference-whitelist), 96
  after automated filters, 5 included.

### Fixed

- **Diagram boxes no longer overflow.** Box height was a fixed constant sized for two- and
  three-line boxes; the six-line automated box pushed its heading and its only non-zero
  count *outside* the rect, drawn over the arrows — in `prismabib export`'s output and in
  the figure shipped in the docs. Height is now derived from the line count, and a test
  asserts every text baseline lies inside its own box. Nothing caught this because the
  diagram tests read the text elements' content and the golden compares bytes against a file
  produced by the same renderer; both are blind to geometry.
- **`assert_consistent()` now rejects a negative per-reason count** (`-5 + 15 == 10` closes
  equation 5 happily) **and a breakdown whose key set is not exactly the four reasons** (a
  dropped zero-valued reason also sums correctly). Previously `"flow.excluded_automated.year":
  -5` could reach `numbers.json` and the published figure.
- **The source CSV beside the figure carries the reason breakdown.** `_flow_source_rows`
  skipped the mapping field, so `prisma_flow.csv` held four fewer numbers than
  `prisma_flow.svg` showed, violating S10-AC1. The round-trip test walked CSV → SVG only and
  could not see it; it now walks both directions.
- `docs/getting-started.md` and `docs/how-to/run-the-demo.md` showed `prismabib flow` output
  the tool no longer produces, and `test_docs_examples.py` parsed those blocks positionally
  in a way that would have failed had they been corrected — the suite was enforcing that the
  documentation stay wrong. The parser now reads the breakdown from the page and checks it
  sums.

## [0.12.0] — 2026-09-01

### Added

- **`prismabib enrich <slug>`** — the CLI command for Scopus Abstract Retrieval. The
  enrichment has shipped since v0.8.0 (ADR 0011) and was reachable only from Python, so a
  researcher whose `criteria.yaml` restricts `subject_areas` met a documented feature they
  could not invoke. `--budget` spends a known slice of a weekly quota; the run is resumable.

### Fixed

- **Abstract Retrieval addressed the wrong endpoint and had never worked against real
  Scopus.** A prismabib record id is `scopus:2-s2.0-<digits>` (BUILD_PLAN §3.2) — an
  **EID** — and the client sent it to `/content/abstract/scopus_id/`, which expects the
  bare numeric id. Measured on 2026-09-01, same record, same key:
  `/scopus_id/2-s2.0-105044913252` → **404**, `/scopus_id/105044913252` → **200**,
  `/eid/2-s2.0-105044913252` → **200**. It now uses the `/eid/` path, which takes exactly
  what the store holds.

  Shipped in v0.8.0 and undetected for three releases because **every test mocked whatever
  URL the client sent**: `tests/integration/capture/test_enrich.py` restated the endpoint
  prefix as a literal instead of deriving it from `ScopusClient`, so 22 tests agreed with
  the client rather than with Elsevier. The prefix is now derived, and
  `test_abstract__url__addresses_the_eid_endpoint_with_the_stored_identifier` asserts the
  URL against the API's contract rather than against our own mock.

- **A run whose every request 404s now stops instead of spending the quota.** The 404s
  above were recorded as withdrawn records and the run carried on. On the corpus this was
  found with, that meant 1,864 calls — an entire weekly quota — to seal a run with zero
  subject areas and a manifest asserting that every record in a live corpus had been
  withdrawn from Scopus. Recording a falsehood about the corpus is worse than failing.

  A run that has never once succeeded now stops after
  `CONSECUTIVE_NOT_FOUND_LIMIT` consecutive 404s, writes nothing, seals nothing, and raises
  an error naming both possible causes — a 404 alone cannot distinguish them — with the
  one-step way to tell them apart: request a record id straight out of a fresh
  `prismabib search` result. A handful of genuinely withdrawn records still completes the
  run, which the control test pins.

## [0.11.0] — 2026-09-01

### Added

- **Stage 10: export and reporting — a researcher can now complete a review.** Capture,
  build, screen, `prismabib export`, `prismabib fill`. This is the release the amended
  plan moved ahead of Stages 6–9 to reach ([ADR 0015](docs/architecture/adr/0015-stage-order-and-stage-10-scope.md)),
  because a PRISMA review is complete without full-text resolution, bibliometrics or a
  taxonomy, and is not complete without something citable to show for the screening.
- **`prismabib export <slug>`** writes `exports/`: the PRISMA 2020 diagram with its source
  CSV beside it, four tables as CSV/Markdown/LaTeX `booktabs`, `numbers.json` and
  `manifest.json`.
- **`numbers.json`, the anti-drift mechanism.** A manuscript never contains a literal
  count; it contains `{{flow.included}}`, substituted at build time. Every value is a JSON
  scalar — a list has no sensible rendering inside a sentence — and the key set is
  snapshotted, so adding or removing a key is a reviewable diff rather than a surprise.
- **`prismabib fill`** substitutes those placeholders and **exits non-zero in both
  directions**: on a key the manuscript cites and `numbers.json` does not define, *and* on
  a key `numbers.json` defines that the manuscript never cites. The second is the drift
  nobody notices — a number that stopped being cited, whose claim may have been edited away
  with it. Placeholders inside fenced code blocks are left alone.
- **`manifest.json` records the git commit of prismabib itself**, not the project
  directory, because that is what makes a number traceable to a published state of the
  code (BUILD_PLAN line 450). A dirty tree sets `dirty: true` and warns; a commit on no
  remote branch sets `commit_is_pushed: false` and warns separately, since `dirty` does not
  cover it and an unfetchable SHA is just as untraceable.
- **The PRISMA diagram is hand-written SVG, not a plotting library.** Rasterised output
  embeds font metrics and library versions, so the same counts render to different bytes on
  a different machine — which Stage 11's "clean clone on a different machine" criterion
  would then have to exclude. Text SVG with explicit geometry has no such dependency.
- **`Project.title`**, read from `project.toml`. Written since Stage 1 and never read: a
  PRISMA diagram captioned with a slug is not something a manuscript can carry.
- **The `gates` CI job**, enforcing the per-module coverage floors of BUILD_PLAN §3.7.6.
  `[tool.prismabib.coverage_gates]` has declared them since Stage 2 while nothing enforced
  them — only the global `fail_under = 85` ran, so a module could sit far below its own
  stated floor with CI green. Every declared gate passes today; the job is non-required
  initially, on the `e2e` precedent.

### Fixed

- **`venues.total` counted venue *rows*, not venues.** The store writes one `venues` row
  per record, so the reference corpus reported **120 venues** for a corpus published across
  **22** — a plausible wrong number, sitting beside a `venues.top1.count` of 96, and frozen
  into a golden as ground truth. It counts `DISTINCT name` now.
- **`numbers.json` and the top-venues table used two different definitions of "a venue"** —
  `name` versus `(name, venue_type)` — so a venue Scopus indexes under two aggregation
  types appeared as one venue in the prose and two rows in the table beside it. Both group
  on `name`; the table reports `mixed` when Scopus disagrees with itself, and
  `tests/integration/report/test_bundle_consistency.py` now compares the two paths.
- **`prismabib fill` escapes LaTeX specials in string values for a `.tex` manuscript.**
  `numbers.json` carries venue names, and "Robotics & Automation" substituted raw aborts
  `pdflatex` at the citing sentence. `tables.py` had escaped its generated tables from the
  start, so one export could produce a table that compiled beside a sentence that did not.
  The escaping is imported from `tables.py` rather than reimplemented.
- **`numbers.json` that is not a JSON object is rejected readably.** A bare number raised
  `TypeError: argument of type 'int' is not iterable`; a bare *string* was worse, since
  iterating it yields characters and `fill` reported single letters as unused keys while
  appearing to work.
- **The CLI export summary printed `None` instead of `(none)`** for a missing commit:
  `str(None)` is truthy, so the fallback was dead in exactly the case it existed for.

### Changed

- **`FlowCounts.assert_consistent` is now visible to mutation testing.** Its equations moved
  to a module-level function, because mutmut does not mutate the body of a decorated class
  and `FlowCounts` is a `@dataclass(frozen=True)` — so the check that decides whether a
  published diagram adds up generated **zero** mutants while showing 100% line and branch
  coverage. It now generates 51, of which 33 die; the 18 survivors are all string labels in
  the error message. Done before the export contract froze around `FlowCounts`, which is
  when it stops being a one-class change (raised as part of #23).


### Fixed

- **The mutation gate is measured over mutants that can change behaviour.** The weekly
  mutation workflow fired for the first time on 2026-08-31 and failed at 81.40% against an
  85% gate — the project's first real measurement, not a regression. Triage split it
  cleanly: **92.92% on the 805 mutants that can change behaviour, 37.91% on 211 that only
  rewrite string literals.** After this change the gate reads **91.04%** (802 killed plus
  one timeout of 882 considered, nothing unchecked). mutmut generates three mutants per string segment (an `XX…XX`
  wrap, a lowercased copy, an uppercased copy), so one carefully written error message
  produced 54 mutants and 44 survivors — a quarter of every survivor in the project.
  Killing those means asserting messages verbatim, character and case, which breaks on
  every rewording and catches no defect. Reaching 85% needed 37 of the 57 structural
  survivors killed, and triage found only 20–26 of them killable — so the gate was
  *probably* unreachable, by a handful of mutants, on a triage judgement. **An earlier
  draft of this entry said "killing every structural survivor still reaches only 84.8%,
  so the gate was unreachable"; that arithmetic was wrong** — the correct figure is 87.0%,
  and the error flattered the conclusion. ADR 0014 records it rather than quietly dropping
  it. Only diagnostic message bodies are exempt, per statement; the condition that decides
  whether to raise, and every short semantic string (`"shared"`/`"exclusive"` lock modes,
  `"--format=%H"`, stage names, decision values, reason codes) stay mutated. SQL was in an
  earlier draft and was removed: a pragma suppresses by line, and the SQL sits inside the
  statement that runs it, so exempting it also exempted `row = connection.execute(...)` →
  `row = None` — which makes `identified` in the published PRISMA diagram silently zero.
  The 85% threshold is unchanged. See [ADR 0014](docs/architecture/adr/0014-mutation-gate-excludes-diagnostic-prose.md).
- **`MonotonicUlidFactory`'s randomness-overflow branch was untested and wrong-proof.**
  Reaching it takes roughly 2**80 calls, so no test could, and it silently accepted a
  mutation setting `timestamp_ms = 1` — stamping every later event one millisecond after
  the Unix epoch and destroying the ordering the decision log's fold depends on. The
  randomness source is now injectable so the branch is reachable, and the boundary is
  pinned from both sides: landing exactly on the mask must *not* bump the millisecond.
  The id's timestamp is also asserted to be the real Unix millisecond, which a merely
  monotonic conversion would not be.
- **An ambient `GIT_DIR` resolved a superseded `criteria.yaml` from another repository**
  and returned it as this project's protocol history — verified per parameter by
  injection: the decoy's `year_start` comes back, silently, because
  `rev-parse --show-toplevel` still answers with the project while `git log` reads the
  decoy's objects. `GIT_WORK_TREE` fails loudly instead. Both are wrong; only one is
  quiet. `_git_environment` had always dropped `GIT_DIR`/`GIT_WORK_TREE`;
  nothing asserted it, and removing the `env=` argument entirely left the suite green.
- **The checksum sidecar's covered prefix is accumulated across lines**, and the only test
  covering it left a one-line prefix, where accumulating and replacing are
  indistinguishable. Replacing it turns an interrupted append into a tampering report —
  opposite recovery instructions, delivered to a reviewer who has just lost power partway
  through screening.

## [0.10.0] — 2026-08-31

### Added

- **Screening (Stage 5): a keyboard-first Panel view over a deterministic, resumable
  queue.** `screener(project, stage=..., reviewer=...)` renders in a notebook cell and
  serves under `panel serve` from the same construction. `i` includes, `e` then a digit
  excludes under a numbered reason code, `u` marks unsure, `n`/`p` navigate, `z` undoes,
  `?` shows the map — all delivered by a document-level listener, so the bindings work
  without the mouse entering the widget. Every resolving keystroke is appended and
  `fsync`ed before the view moves on.
- **The reason palette is rendered from `criteria.yaml`**, numbered `1..9` in declaration
  order. Adding a code to the protocol surfaces it with no code change, which is what
  keeps the UI from offering an exclusion the decision log would refuse.
- **Author names and citation counts are omitted by default** (`blind=True`). Both move
  human judgement and neither is an eligibility criterion, so they are left out of the
  view model rather than hidden in the rendering — a field that was never put in the
  model cannot be restored by a later change to the markup.
- **Progress, pace and ETA**, measured over the *current session* rather than the whole
  log: re-opening a half-finished review must not report months of screening as though it
  had happened since the notebook was opened. Elapsed runs from the session's start, not
  from its first decision, and no rate is shown at all for the first thirty seconds —
  early on, the denominator is small enough that one fast keystroke dominates it, and a
  reviewer reading "hundreds per minute" a moment after their first decision has no
  evidence of their own to contradict it. Changing a decision you already made is not a
  second decision. BUILD_PLAN calls this display "what sustains a multi-hour task", which
  only holds while the numbers are true.
- **`ScreeningQueue`** — the pure-logic half: an order seeded from the project slug and
  uncorrelated with citation count, stable as the corpus grows between captures, resumable
  per reviewer from the log, with `unsure` deliberately not resolving and `undo` appending
  a superseding reversal rather than editing an append-only file.
- **`z` reverses the record on screen**, including after `p`. The status line names the
  current record's existing decision, so stepping back to re-read something already
  decided is no longer blind and the reversal is visible where it landed.
- **`test_notebook__01_screen_title_abstract__executes`** — BUILD_PLAN names this test and
  the `notebook` marker was registered for it, but nothing in the suite ran the notebook:
  it was executed only by the non-required `notebooks` job, so renaming a keyword could
  break a researcher's first five minutes with every required check green. Sockets stay
  banned for it except on loopback, which a Jupyter kernel needs and Scopus is not.
- **`docs/reference/` gained its `screening/` section**, which that page's own header
  calls a visible omission that `mkdocs build --strict` cannot catch.
- **The view actually renders under `panel serve`.** Panel derives the Bokeh model's type
  name from the component class's `__name__`, and a leading underscore produces a type the
  browser cannot resolve — at which point Bokeh fails the *whole document* and the reviewer
  gets a blank page, with the reason only in a console they have no reason to open.
  `_KeyboardBridge` was the entire defect. Nothing caught it because nothing in the suite
  loads the page in a browser; driving a real one also verified the keyboard end to end for
  the first time.
- **`docs/getting-started.md` documents the screening step**, with a screenshot. It said
  "there is no screening UI yet" in three places.

## [0.9.0] — 2026-08-28

### Changed

- **`identified` now sums `total_results` across a project's distinct searches**
  (ADR 0013), instead of taking the earliest run's alone. A real corpus with two
  different search strings reported 651 against a store of 1,864 records, drove
  `excluded_automated` negative, and made `assert_consistent()` fail permanently
  with a remedy that could not work. The sum is over *distinct queries* — one
  total per query, the earliest — so re-running a search to refresh citation
  counts still cannot inflate the number, which is what the previous rule
  existed to protect.
- **`FlowCounts` gains `duplicates_across_searches` and `removed_other_reasons`**,
  PRISMA 2020's two "records removed before screening" lines. Both are needed:
  summing alone leaves equation 1 off by the entries `build_store` could not
  load. `prismabib flow` renders them as their own block.
- Equation 1 becomes `identified - duplicates_across_searches -
  removed_other_reasons - excluded_automated == after_automated`.

### Added

- Layer 1 table `run_duplicates` (ADR 0013), counting papers a run re-found that
  an earlier run **under a different query** had already loaded. Measured during
  the load rather than derived: `records.run_id` keeps only the first run that
  loaded a record, and deriving the figure as a remainder would make equation 1
  close by construction — absorbing a manifest that disagrees with its own
  corpus, which is the defect that equation exists to catch.

### Note

A single-search project's numbers are unchanged; verified against the reference
fixture, whose golden gains one table checksum and no changed value.

### Changed

- **A malformed Layer 0 entry no longer aborts the whole load.** `build_store` raised when
  any entry lacked `dc:title` or `prism:coverDate` — fields Scopus always sends. A real
  capture returned 1,945 records with exactly one missing `dc:title`, and the other 1,944
  became unloadable with no way forward: Layer 0 is immutable, and re-capturing means a
  drifted index. Such an entry is now skipped, and `build_store`'s documented
  `Raises: ValidationError` contract is gone with the behaviour.
- **`build_store` raises `StoreError` on a capture nothing can be loaded from.** Skipping
  is right for an entry and wrong for a capture: with `dc:title` stripped from all 120
  reference entries the build returned normally with `records_loaded=0`, and
  `prismabib build --rebuild` exited `0` printing `records 0` and a next-step hint. It now
  refuses when every entry was skipped, or when more than 5% were and at least 10 were, and
  leaves **no** store behind — a store that exists is one the next `prismabib build` reuses
  and reports as clean. See ADR 0012 for the thresholds.
- **The `prismabib build` summary renders skipped entries.** They were reported only through
  a structlog warning that scrolls past above the summary, while `unmapped_country_values` —
  which loses no record — got a rendered line.
- **Log volume is capped.** `store.load.malformed_entries_skipped` names at most 20
  references plus a `truncated` flag, and `store.build_store.complete` carries
  `malformed_entries_skipped_count` instead of the full tuple. At 1,945 skips the previous
  shape was 1,946 lines, the last one enormous.
- **A skipped re-capture's citation snapshot is kept when its record is in the store.** The
  count is present, parseable, and independent of the field that failed; discarding it left
  a citation trend reading "5 as of January, nothing since" for a record whose February
  count had been captured and parsed. Kept only when some run loaded the record — the schema
  declares no foreign keys, so an orphan snapshot would be caught by nothing.

### Added

- **`StoreStats.malformed_entries_skipped`** — `"<run_id>/<page>:<line>"` for every Layer 0
  entry the loader could not turn into a record, covering both a missing `eid` and an
  unparseable required field. It counts *entries*, not records: an entry skipped for a paper
  an earlier run already loaded costs no record.
- **A `malformed_entries` table in Layer 1** (ADR 0012), which is what makes that field
  honest on the default path. It was an in-memory tally with no column behind it, so
  `build_store(p, rebuild=True)` reported the skip and any later `build_store(p)` — what
  `prismabib build <slug>` runs without `--rebuild` — reported `()`, which reads as "nothing
  was skipped". **This is a deviation from the frozen BUILD_PLAN schema**: it adds one table
  and changes no existing table, column, type, count, or checksum. The committed golden
  snapshot gains exactly one key, the SHA-256 of the empty byte string.

## [0.8.0] — 2026-08-28

### Added

- **Scopus Abstract Retrieval enrichment as a new Layer 0 run kind.**
  `criteria.yaml` has always had a `subject_areas` filter and nothing has ever been able to
  apply it: the Search API does not return subject-area codes at any view prismabib is
  permitted to use. Measured on a real 651-record corpus, 0 of 125 sampled entries carried
  a `subject-area` key, and the two committed `view=COMPLETE` cassettes are 50 more real
  entries with the same result — now pinned by
  `test_contract__search_complete_response__carries_no_subject_areas`. The codes live in
  the separate Abstract Retrieval API. `prismabib.capture.enrich.capture_abstracts` fetches
  them, one call per record, and writes the verbatim responses to
  `raw/abstracts/<run_id>/`, sealed with its own `AbstractRunManifest`. See ADR 0011 for
  why that is Layer 0 rather than a cache, why it is nested rather than a sibling of the
  search runs, and why it is never a row in `runs`.
- **`prismabib.capture.layout`**, the shared Layer 0 on-disk vocabulary — what marks a run
  sealed, which directories under `raw/` are not runs, the sealed-write guard, the atomic
  write, and the run-id format. A pure refactor out of `capture/writer.py`, which
  re-exports `is_sealed` and `SealedRunError` unchanged. `store/load.py` had been carrying
  a hand-copied duplicate of `_CACHE_DIRNAME` and now imports the definition.
- **`sanitise_abstract`** in `tests/fixtures/sanitise.py`, for the Abstract Retrieval
  envelope. Unlike `sanitise_page` it **fails closed**: an unrecognised container raises
  rather than being copied through, because on a public repository a sanitiser that quietly
  passes unknown fields publishes licensed prose and reports success.

### Changed

- **Nothing that produces a number.** No loader, engine, or schema change; no fixture or
  golden-snapshot regeneration. `subject_areas` still loads zero rows and the PRISMA engine
  still refuses a declared subject filter, exactly as before. Consuming this data is a
  separate change, deliberately: the change that adds HTTP code moves no counts, and the
  change that moves counts adds no HTTP code.

## [0.7.0] — 2026-08-27

### Added

- **Windows support for the decision log.** `prismabib.prisma.log` did a module-level
  `import fcntl`, so on Windows the module failed at *import*: a researcher there could
  capture a corpus and build a store, then discover at the first screening decision that
  the one irreplaceable part of the pipeline had never been able to run. Locking now goes
  through one of two backends selected on `sys.platform` — `fcntl.flock` unchanged on
  POSIX, `msvcrt.locking` on Windows — with both platform modules imported inside the
  functions that need them. See ADR 0010 for the design and for the one named deviation:
  Windows has no shared byte-range lock, so a read's shared lock degrades to an exclusive
  one there (never weaker, only less concurrent).
- **`.gitattributes`**, without which no Windows checkout could work: Git for Windows
  defaults to `core.autocrlf=true`, which would rewrite the reference fixture's captured
  Scopus pages and break the `payload_sha256` that covers their bytes.
- **`full-windows` CI job** (`windows-latest`, Python 3.12). Deliberately not a required
  check yet, on the same reasoning as `e2e`: it has no passing history. It is the only
  check of the Windows code against a real Windows machine.

### Fixed

- **`decisions.jsonl` and its checksum sidecar are now written binary.** Without
  `O_BINARY` the Windows C runtime rewrites every `\n` as `\r\n` on disk and hides it
  again on read, so prismabib would have agreed with its own sidecar while an external
  `sha256sum` disagreed — and the sidecar is deliberately `sha256sum`-compatible so that a
  reviewer can verify their own screening record with a tool that is not ours. Byte-level
  assertions now guard both files on every platform.
- **`build_store(project, rebuild=True)` explains an undeletable store** instead of
  raising a bare `PermissionError`. On Windows the DuckDB file cannot be removed while any
  connection to it is open, and the likeliest holder is the caller's own `Corpus` or an
  earlier notebook kernel.
- **Nesting the decision log's file lock raises instead of deadlocking.** Each `_locked`
  call opens a new descriptor, so a nested one asked the OS for a second conflicting lock
  from the same thread — an unbounded, silent hang on POSIX. Nothing nested it; the guard
  keeps that true on both platforms.

## [0.6.1] — 2026-08-26

### Changed

- **`[query]` refuses keys it does not understand**, naming the closest valid one —
  the same treatment `criteria.yaml` already got in 0.6.0, and for the same reason.
  `compound_term` without its `s` was silently dropped and the search ran without
  that AND group, returning a narrower, entirely plausible-looking corpus.

### Fixed

- **A malformed `[query].compound_terms` is now diagnosed by prismabib rather than
  by Pydantic.** Every wrong shape TOML permits there — bare strings, a single group
  written without its surrounding `[ ]`, a `[query.compound_terms]` header that should
  have been doubled, a bare nested list, a scalar — gets a message naming the mistake
  and writing out the corrected line. Previously these produced a validation dump
  citing `_CompoundTerm`, a private class the reader cannot look up; a scalar produced
  an uncaught `TypeError`, which the CLI reports as a bug in prismabib rather than as
  a mistake in the file.
- A `query` key that is not a table no longer surfaces the private name `_QuerySpec`.

## [0.6.0] — 2026-08-26

Phase 0a: making the tool honest for researchers who are not its author. This
release is **breaking**: `criteria.yaml` files that previously loaded may now be
refused, deliberately.

### Added

- **A CLI**: `prismabib init | search | build | flow`. The README had instructed
  users to run `prismabib init` since Stage 0; no CLI existed. `code` and `export`
  are absent rather than stubbed, since commands that error on use are how the
  README became untrustworthy in the first place.
- **`examples/worked_example.py`** — the whole pipeline end to end with **no Scopus
  key and no quota**, so a researcher can see it work before deciding whether to
  request institutional access.
- `docs/methodology/limitations.md` — what this tool cannot currently do, in one
  place, framed as current state rather than apology.
- `CITATION.cff`, asking specifically for the version: a citation without one
  cannot be checked by a reader, which is the project's whole premise.

### Changed

- **`criteria.yaml` refuses keys it does not understand**, naming the closest valid
  one. It previously dropped them silently, so a misspelled `language:` or a
  plausible-but-unsupported `study_designs:` produced no error and no filtering —
  a wrong corpus reached by a typo.
- **A declared `subject_areas` restriction is refused when no record can be judged
  against it.** The Scopus Search API's `view=COMPLETE` returns no subject-area
  codes, so every real corpus is in that state: the filter silently matched
  everything and the diagram claimed a restriction that never ran.
- An inverted `temporal` window is refused; it emptied the corpus and made the
  diagram report that the automated filter removed the entire search.
- `Project.init` ships a working PRISMA reason-code vocabulary and documents the
  semantics that cannot be guessed — `conference_whitelist` is a substring match
  applying only to conference venues, `languages` matches Scopus's string exactly.
- The 403 entitlement error and the truncated-decision-log error now say what to
  **do**, not only what went wrong. Both are failures that end a first session.
- `docs/getting-started.md` is the real path rather than a stub; `README` and
  `docs/index.md` no longer claim "Stage 0 (v0.1.0)" four stages late.

### Fixed

- **The package version no longer lies.** `pyproject.toml` said `0.1.0` at tag
  `v0.5.0`, and that string is sealed into every run manifest as `client_version`,
  permanently. Now derived from the git tag.
- **`prismabib init` no longer requires a Scopus key** to create a directory.
- Auto-filed issues assign to `${{ github.repository_owner }}`, and the live
  governance suite derives its slug from `origin`, so a fork fails on behaviour
  rather than identity.

## [0.5.0] — 2026-08-25

### Added

**PRISMA engine and the Layer 2 decision log (Stage 4)**

- `prisma/events.py`, `prisma/log.py`: append-only `decisions.jsonl`, fsync'd per write
  with a SHA-256 sidecar and `flock`-guarded, plus monotonic stdlib ULIDs. Hand-editing
  raises `LogError`; an *interrupted append* is diagnosed distinctly from tampering, so a
  reviewer who lost power is not told their own irreplaceable screening log "may have
  been edited by hand".
- `prisma/criteria.py`: criteria history resolved from git alone (`log --follow` /
  `show <hash>:<path>`) — there is no per-version archive directory, so an uncommitted
  amendment is invisible to replay.
- `prisma/engine.py`: the formal sets `S_raw`/`A`/`L`/`M_abs`/`M_full`/`C`, plus `replay`
  for criteria amendments. `A` and `L` are pure functions of `criteria.yaml` and Layer 1
  and can never be widened by a logged event.
- `prisma/flow.py`: `FlowCounts` and `assert_consistent()`.
- Property suite proving `C ⊆ M_abs ⊆ (S_raw ∩ A ∩ L) ⊆ S_raw` for arbitrary generated
  event streams, plus a stateful `DecisionLogMachine`.
- `weekly-mutation.yml` (kill-rate gate over `prisma/`) and an `e2e` CI job.
- ADR 0007 (`unsure_*` fields), ADR 0008 (multi-reviewer adjudication: any `exclude`
  wins, then any `unsure`, include only if unanimous among reviewers who logged),
  ADR 0009 (mutmut 3.x configures scope in `pyproject.toml`; BUILD_PLAN line 580's
  `--paths-to-mutate` is the 2.x CLI and cannot run).

### Changed

- `FlowCounts` gains `unsure_title_abstract` and `unsure_fulltext` (ADR 0007). BUILD_PLAN's
  frozen shape had nowhere to put a record that was screened but not resolved, so the
  partition could not close on a `decision = "unsure"` the spec itself admits.
- `compute_flow_counts` takes **one** consistent snapshot — one Layer 1 read, one criteria
  parse, one log fold (was 6 / 4 / 3+). Because both `unsure_*` fields are partition
  remainders, drift between separate folds was absorbed silently: a diagram reporting
  `unsure_title_abstract = -4` passed `assert_consistent()`.
- `assert_consistent()` now rejects any negative count *before* checking the four
  equations. An equality between two sums closes over a negative term exactly as happily
  as a positive one, so the equations alone could not catch it.
- `Corpus.records`/`keywords` answer every `PrismaStage`; `AUTOMATED` and `LANGUAGE` are
  computed without reading Layer 2 at all, so a corrupt `decisions.jsonl` cannot fail a
  question it cannot influence, and asking one no longer *creates* a screening log for a
  project that has never screened.

### Fixed

- `excluded_fulltext` key order was `PYTHONHASHSEED`-dependent, so `numbers.json` would
  not have been byte-identical across machines — the property Stage 11 is graded on.
- `criteria.py` decoded git output with the machine's locale; under a non-UTF-8 8-bit
  locale a non-ASCII `criteria.yaml` would have been mis-decoded **silently**, changing
  `A` and therefore the published `excluded_automated`.
- `DecisionLog` created its parent directory. Git cannot store an empty directory, so a
  project cloned with `track_decisions = false` arrived without `decisions/` and the first
  screening decision died on `FileNotFoundError`.

## [0.4.0] — 2026-08-24

### Added

**Normalised store, Layer 1 (Stage 3)**

- `store/schema.sql`: the 11 tables of BUILD_PLAN lines 847-879, verbatim.
- `store/load.py`: `build_store()` — the one function §2.2 requires Layer 1 to be
  reconstructible by — plus the read-facing `Corpus` handle (`records`, `keywords`,
  `citations`). `store/db.py`: `connect()`.
- `store/checksums.py`: deterministic, DuckDB-version-independent per-table SHA-256
  (rows sorted by key, cells canonicalised). Never DuckDB internals, whose churn
  across releases would train exactly the habit §5 risk 11 warns about.
- `stage.py`: `PrismaStage` as a leaf module, so Stage 4's `prisma/` can import it
  downward. Only `RAW` is answerable from Layer 1; every other member raises
  `NotImplementedError` naming the missing engine.
- Citations are point-in-time: `citation_snapshots` keyed `(record_id, retrieved_at)`,
  with `retrieved_at` from the run manifest's `started_at` — never wall-clock at load,
  which would give every rebuild a new key and break both byte-stability and idempotence.
- Countries normalise to ISO 3166-1 alpha-3; an unmapped string is logged and counted as
  unknown, never dropped, so the geography total still equals the record count.
- Keywords store both `term_raw` and `term_norm`. Duplicate DOIs are reported, not merged.
- `tests/fixtures/projects/reference/`: a frozen, deterministic 120-record Layer 0
  archive exercising all eight §3.7.5 edge cases, produced by a checked-in generator
  that calls `writer._write_page` directly so it cannot drift from production.

### Changed

- **Layer 0 format (amends Stage 2).** `page-NNNN.jsonl` is now true JSON Lines — one
  record per line — with the response envelope in a sibling `page-NNNN.meta.json`.
  Previously the whole envelope was a single line, which pinned `payload_line` at `0`
  for every record: it addressed the page, never the record, so `PayloadRef`'s
  "file + line offset" carried no information and per-record provenance did not exist.
  S03-AC2 would have passed regardless, because line 0 is valid JSON.
- `build_store` uses DuckDB's columnar ingest rather than `executemany`, whose cost is
  per *call* — a single-row insert costs 0.37s, and eleven tables paid it eleven times.
  **5.35s → 0.19s** on the reference fixture, identical results, no new dependency.

### Fixed

- **Layer 1 was not machine-independent.** DuckDB's `TIMESTAMP` is naive, so timezone-aware
  datetimes were converted to the *host's* local time — the same Layer 0 archive stored
  `09:00` on a UTC runner and `03:00` on a UTC-6 workstation. This broke S03-AC1 and would
  have broken Stage 11's central criterion, since every citation snapshot date would shift
  by the reader's UTC offset: two researchers, identical code and data, different published
  dates, with nothing to indicate why.
- The same bug on the read path: `Corpus.citations(at=...)` returned 120 rows under UTC and
  0 under UTC-6 for the same store and argument, because `manifest.started_at` is aware and
  lands exactly on the snapshot boundary.
- `Corpus._query` crashed on a column whose first 100 values were NULL (polars infers a
  schema from 100 rows by default). `records.doi` is nullable and a corpus can open with
  100 DOI-less conference papers.
- The §2.5 data guard rejected the reference fixture: its `projects/*/raw/` pattern was
  unanchored and matched `tests/fixtures/projects/`, blocking the fixture §3.7.5 requires
  be committed. Anchored to the repository root, and now covered by tests in both
  directions — it had none before.

## [0.3.0] — 2026-08-20

### Added

**Scopus acquisition and Layer 0 capture (Stage 2)** — the first stage with a real
external dependency:

- `sources/scopus.py`: `ScopusClient`. `view=COMPLETE` is mandatory; a 403 raises
  `EntitlementError` and stops, never falling back to `STANDARD`. Measured against the
  live API, COMPLETE returns seven fields STANDARD lacks (`authkeywords`, `author`,
  `author-count`, `dc:description`, `fund-*`), so a silent downgrade would remove the
  keyword co-occurrence network and the geography analysis outright.
- Cursor pagination from the start (`start`/`count` caps at 5,000), `count=25`, guarded
  against a stale cursor looping forever. `tenacity` backoff on 429/5xx only — 401 and
  403 are never retried, because retrying a bad key burns weekly quota.
- `sources/ratelimit.py`: header-aware token bucket, hard-capped at a configurable
  6 req/s. `sources/cache.py`: content-addressed HTTP cache so development re-runs cost
  no quota.
- `capture/writer.py`: `capture_search` writes `raw/<run_id>/page-NNNN.jsonl` plus
  `manifest.json`. A run directory is **sealed** once `manifest.json` exists and every
  write path refuses a sealed directory — Layer 0 immutability enforced in code, not by
  convention. Resumption state lives in a `cursor.json` sidecar outside the sealed
  archive, and stores the cursor itself so a resumed run continues from where it stopped
  rather than re-fetching pages Layer 0 already holds.
- `query.py`: Boolean query builder. Raises on any `compound_terms` shape it cannot
  interpret rather than coercing.
- `.github/workflows/nightly.yml`: the `live` contract suite, scheduled off-peak. It
  comments on an existing open issue rather than opening a new one each night. Per
  §3.7.7 it is scheduled, **not** a required check — a cron job cannot gate a pull
  request, and gating `main` on Elsevier's uptime would block every merge during an
  outage.
- Contract-test cassettes, recorded once against the live API and sanitised. Titles,
  abstracts, author keywords, names, affiliations, and all person/institution
  identifiers are regenerated; structure — field presence and absence, scalar-vs-list
  shape, pagination envelope — is preserved exactly, because structure is what the
  contract tests exist to pin.

### Fixed

- `build_query` silently produced a **wrong** query. Given BUILD_PLAN §3.1's real TOML
  (`compound_terms = [{ all = [...] }]`) it iterated the mapping's keys and emitted
  `TITLE-ABS-KEY("all")` without raising — a wrong corpus, and every downstream number
  wrong with no signal anywhere.
- `Project.init` scaffolded only `[project]`, omitting §3.1's `[query]` table, so
  `capture_search` failed on every freshly-initialised project citing a section the
  template had never offered.
- `RateLimiter.acquire` could spin forever. The wait is computed as `deficit / rate` and
  converted back by refill as `elapsed * rate`; that round trip is not exact, so with a
  clock advancing by precisely the requested amount the token count settles one ULP below
  1.0 and the loop never exits. Real `time.sleep` masks it by overshooting. A hang at page
  40 of 71 is a silent stall, not a crash.
- The sanitiser passed real ORCIDs and Scopus author/affiliation ids through untouched,
  attached to fabricated names — a resolvable pointer to a named living researcher,
  republished on a public repository under someone else's name. Identifiers are now
  remapped through a stable map that preserves cross-references, and synthetic ORCIDs are
  deliberately check-digit-invalid.

## [0.2.0] — 2026-08-19

### Added

**Domain model (Stage 1)** — the vocabulary of the system, before any I/O exists:

- `models.py`: `Author`, `Affiliation`, `Venue`, `Record`, `PayloadRef`, with the field
  sets frozen at BUILD_PLAN lines 660-697.
- `Affiliation.country` normalises to ISO 3166-1 alpha-3 through a checked-in table
  (`countries.py`). An unmapped string is **preserved verbatim and logged**, never
  dropped — risk 8 is geography being silently understated. Already-alpha-3 input is not
  re-flagged.
- Scopus emits `affiliations` and `afid` as scalar-or-list inconsistently; both coerce at
  the validation boundary.
- `dedup_key` / `normalise_doi` per §3.2, as pure functions of a `Record` so the store can
  use them without depending on acquisition.
- `project.py`: `Project.init` / `open` / `criteria` / `raw_dir` / `db_path` /
  `decisions_path`. `init` is idempotent in the way that matters — a second call never
  truncates an existing `project.toml`, `criteria.yaml`, or `decisions.jsonl`. Those are
  hand-edited methodology and unrepeatable human labour.
- `config.py`: settings via `pydantic-settings`. A missing key raises `ConfigError` naming
  `SCOPUS_API_KEY`, and the value never surfaces in `repr`, `str`, or `model_dump`.
- `errors.py`: the §3.3 exception taxonomy.

**Documentation:**

- ADRs 0001-0005, recording the §1.2 fixed decisions.
- `docs/architecture/data-model.md` (Stage 1 half).
- `docs/architecture/overview.md` gains a running "additions to BUILD_PLAN §2.3" list, so
  deviations from the frozen layout stay visible in one place.

**Tests:**

- All 12 tests of the Stage 1 table, plus `tests/factories.py` (polyfactory, so factories
  cannot drift from the schema) and `tests/builders.py` (`SyntheticCorpus`).
- The round-trip property test pins its mandated edge cases with `@example` rather than
  relying on hypothesis to draw them.
- Coverage is 100% on every module, reached by asserting behaviour: no `fail_under` was
  lowered and no `# pragma: no cover` was added.

### Changed

- mypy skips numpy's stubs. numpy ships PEP 695 `type` statements that cannot be parsed
  under `python_version = "3.11"`, and it arrives transitively via pydantic, so every
  module importing pydantic aborted the run. The 3.11 type target was kept deliberately —
  the CI matrix runs 3.11, and that target is what catches typing the code cannot execute
  there.

## [0.1.0] — 2026-08-18

### Added

**Repository bootstrap and governance:**
- GitHub repository created at `SergioHuesca/PRISMA-Bib` (public, branch protection active)
- Branch protection on `main` with required status checks: `lint`, `fast`, `full`, `docs`
- Squash-merge-only strategy; automatic branch deletion on merge
- Secret scanning and push protection enabled
- GitHub Pages configured for documentation deployment

**Python package structure:**
- `src/prismabib` layout with Python 3.11+ support
- `uv` for reproducible environments and dependency management
- Package metadata in `pyproject.toml` with version `0.1.0`
- Pre-commit hooks: `ruff` (lint/format), `nbstripout`, `detect-secrets`, custom guards for secrets

**Test harness (§3.7.3 rules enforced by construction):**
- Socket ban via `pytest-socket` (autouse fixture); live tests explicitly re-enable sockets
- Frozen clock via `time-machine` (fixed instant 2024-01-15 12:00:00 UTC)
- Seeded, monotonic `IdFactory` for deterministic ID generation
- `tmp_project` fixture matching §2.3 directory layout (`raw/`, `store/`, `decisions/`, etc.)
- `--acceptance-report` traceability plugin (tests/markers.py) to claim acceptance criteria
- All markers registered with `--strict-markers` (no silent typos)

**CI/CD pipeline:**
- GitHub Actions workflows for lint → type check → test → docs build
- Parallel test matrices (Python 3.11, 3.12)
- Coverage upload and enforcement (§3.7.6 gates)
- Documentation builds to GitHub Pages on push to `main`

**Documentation skeleton:**
- MkDocs with Material theme, `mkdocstrings[python]` for API docs
- Architecture section with ADR framework (ADRs 0001–0005 reserved for Stage 1)
- Methodology section (content added Stages 1–11)
- How-to guides section (content added Stages 2, 5, 8, 10)
- Testing page with harness explanation (extended in later stages)
- `docs/getting-started.md`, `docs/architecture/overview.md`, and reference pages

**Configuration and licensing:**
- `.env.example` for Scopus and ScienceDirect credentials
- `.gitignore` per §2.5 (Layer 0 raw, `corpus.duckdb`, `.env` excluded)
- MIT license
- Data licensing rules documented in CONTRIBUTING.md and enforced by pre-commit

### Fixed

- Governance deviation ADR 0006 created: documents the unavoidable trade-off between sole-owner approval requirement (impossible on GitHub free tier) and public visibility (needed for branch protection). Repository is public; approval rule is disabled until a second maintainer joins.

### Notes

This release establishes a fully governed repository before any source code beyond the test harness is written. The four-layer architecture is specified but not yet implemented. See [BUILD_PLAN.md](https://github.com/SergioHuesca/PRISMA-Bib/blob/main/BUILD_PLAN.md) for the full roadmap.

**Acceptance criteria (Stage 0, all claimed):**
Transcribed from BUILD_PLAN.md lines 629-634. Criteria that are facts about GitHub's
servers are claimed by `tests/live/` tests marked both `live` and `acceptance`:
collected, so `--acceptance-report` counts the claim, but deselected from the default
run so the socket ban holds.

- S00-AC1: repository exists, `git remote -v` shows it as `origin`, `main` is pushed
- S00-AC2: `uv sync && uv run pytest` green from a clean clone **taken from GitHub**, not
  from the working copy
- S00-AC3: `mkdocs build --strict` succeeds, and `docs.yml` has published the site to
  GitHub Pages at least once
- S00-AC4: `pre-commit run --all-files` clean
- S00-AC5: CI green on a pull request, and that PR cannot be merged while a check is red
- S00-AC6: a direct `git push origin main` is rejected by branch protection

[Unreleased]: https://github.com/SergioHuesca/PRISMA-Bib/compare/v1.1.0...HEAD
[1.1.0]: https://github.com/SergioHuesca/PRISMA-Bib/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/SergioHuesca/PRISMA-Bib/compare/v0.21.0...v1.0.0
[0.21.0]: https://github.com/SergioHuesca/PRISMA-Bib/compare/v0.20.0...v0.21.0
[0.20.0]: https://github.com/SergioHuesca/PRISMA-Bib/compare/v0.19.0...v0.20.0
[0.19.0]: https://github.com/SergioHuesca/PRISMA-Bib/compare/v0.18.0...v0.19.0
[0.18.0]: https://github.com/SergioHuesca/PRISMA-Bib/compare/v0.17.0...v0.18.0
[0.17.0]: https://github.com/SergioHuesca/PRISMA-Bib/compare/v0.16.1...v0.17.0
[0.16.1]: https://github.com/SergioHuesca/PRISMA-Bib/compare/v0.16.0...v0.16.1
[0.16.0]: https://github.com/SergioHuesca/PRISMA-Bib/compare/v0.15.2...v0.16.0
[0.15.2]: https://github.com/SergioHuesca/PRISMA-Bib/compare/v0.15.1...v0.15.2
[0.15.1]: https://github.com/SergioHuesca/PRISMA-Bib/compare/v0.15.0...v0.15.1
[0.15.0]: https://github.com/SergioHuesca/PRISMA-Bib/compare/v0.14.0...v0.15.0
[0.14.0]: https://github.com/SergioHuesca/PRISMA-Bib/compare/v0.13.0...v0.14.0
[0.13.0]: https://github.com/SergioHuesca/PRISMA-Bib/compare/v0.12.0...v0.13.0
[0.12.0]: https://github.com/SergioHuesca/PRISMA-Bib/compare/v0.11.0...v0.12.0
[0.11.0]: https://github.com/SergioHuesca/PRISMA-Bib/compare/v0.10.0...v0.11.0
[0.10.0]: https://github.com/SergioHuesca/PRISMA-Bib/compare/v0.9.0...v0.10.0
[0.9.0]: https://github.com/SergioHuesca/PRISMA-Bib/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/SergioHuesca/PRISMA-Bib/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/SergioHuesca/PRISMA-Bib/compare/v0.6.1...v0.7.0
[0.6.1]: https://github.com/SergioHuesca/PRISMA-Bib/compare/v0.6.0...v0.6.1
[0.6.0]: https://github.com/SergioHuesca/PRISMA-Bib/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/SergioHuesca/PRISMA-Bib/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/SergioHuesca/PRISMA-Bib/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/SergioHuesca/PRISMA-Bib/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/SergioHuesca/PRISMA-Bib/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/SergioHuesca/PRISMA-Bib/releases/tag/v0.1.0
