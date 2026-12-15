# Register and Reverse a Candidate

How to register a pasted candidate as a record, and how to reverse a registration you
made in error, from a notebook with the registration view. The view is a form over the
same writer the command line uses (`prismabib register`, `reverse` and `registrations`).
It adds no rule of its own: what it refuses, the command line refuses too, and nothing
is written in either case.

The rules behind every step are in [ADR 0029](../architecture/adr/0029-reviewer-registration-of-a-candidate-as-a-record.md)
(registration and reversal) and [ADR 0035](../architecture/adr/0035-gui-registration-of-candidates.md)
(this view).

## Before you start

- **A pasted candidate.** The view lists the candidates in `decisions/candidates.jsonl`
  ([ADR 0028](../architecture/adr/0028-field-level-fallback-cascade.md)). It does not paste
  them: a person pastes each candidate, as ADR 0028 Decision 5 requires.
- **A sealed OpenAlex response that contains the paper.** The view reads the sealed runs
  under `raw/openalex/` ([ADR 0031](../architecture/adr/0031-openalex-responses-are-layer0-runs.md)).
  Capturing one needs the network and stays its own step. In mode `scopus+openalex` it is `prismabib openalex <slug>` (or
  `prismabib cascade <slug>`, which also searches OpenAlex by title and year for every
  DOI-less candidate and records the DOI it finds in the candidate log, never replacing one
  already there); the view never fetches anything. A capture made before the `type`, `primary_location` and
  `primary_topic` fields were requested cannot back a registration. Recapture those
  identifiers with `refresh=True`.
- **A built Layer 1 store**, for two checks. Without `uv run prismabib build <slug>` having
  run once, the duplicate-of-Scopus check cannot run, and the reversal warning reads
  "impact unknown" (see [Reverse a registration](#reverse-a-registration)).

## In sources mode `openalex`

In mode `openalex` the capture step is `prismabib cascade <slug>`. `prismabib openalex <slug>`
is refused in this mode (`COMMAND_MODES` in `src/prismabib/source_mode.py`). Run `cascade`
without `--opt-in` and `--scopus-budget`: the command refuses both flags in this mode, because
this mode has no Scopus records to fill.

What `cascade` captures here: the candidates in `decisions/candidates.jsonl` that are not already
records. For each candidate with a DOI it asks OpenAlex for that DOI. For each DOI-less candidate
it searches OpenAlex by title and year. A DOI-less candidate is matched only on an exact
normalised title with the same year, so a near miss is not found. Each DOI that OpenAlex returns
for a DOI-less candidate is written back to the candidate log, and never replaces a DOI already
there. A DOI or title that a sealed run already answered is not asked again, unless you pass
`--refresh`. The sealed responses go to `raw/openalex/`, which the view reads.

Check the plan before you spend requests:

```bash
uv run prismabib cascade <slug> --dry-run
```

It makes no request and writes nothing. It prints how many DOIs and titles it would send to
OpenAlex. The count of DOIs that OpenAlex finds for DOI-less candidates is not included.

`cascade` rebuilds the store at its end, so the view's duplicate check reads the current store. A
registration made later still needs `uv run prismabib build <slug> --rebuild` to reach the figures.

### Worked example in mode `openalex` (run live)

The steps below were run on a project in mode `openalex`. The paper is not among the works of its
search.

1. Paste the candidate. Reading from stdin needs `--reviewer`. A row is `title<TAB>year[<TAB>doi]`,
   or the same fields separated by commas:

   ```bash
   printf 'Deep Residual Learning for Image Recognition\t2016\t10.1109/CVPR.2016.90\n' | uv run prismabib candidates add <slug> --reviewer "<your name>"
   ```

   The output is `added 1, enriched 0, already present 0, conflict 0`. `candidates add` also
   accepts `--file <path>` in place of stdin.
2. Run `uv run prismabib cascade <slug>`, with no `--opt-in` and no `--scopus-budget`. The output
   includes `openalex: value 1, not_found 0, refused 0`. The response is sealed under
   `raw/openalex/<run>/response-0000.jsonl`.
3. Find the `candidate_id` of your row in `decisions/candidates.jsonl`. No command lists candidate
   ids; `candidates` has only `add`. The id is a hash of the normalised title and year. Then run:

   ```bash
   uv run prismabib register <slug> <candidate_id> --reviewer "<your name>" --payload openalex/<run>/response-0000.jsonl
   ```

   The output is `registered registered:<id> (event <id>)`. `--match-rule` defaults to `doi`.
   `title_year` is for a candidate with no DOI. `near_confirmed` also needs `--confirm-near`.
4. Run `uv run prismabib build <slug> --rebuild` and `uv run prismabib flow <slug>`. The flow gains
   the line `registered by a reviewer (other methods)   1` under Identification. Identified is
   unchanged. The build's `subject-area links` count rises by one.
5. Run `uv run prismabib registrations <slug>`. It lists each active registration as
   `<registration id>  registered:<candidate id>  <doi>  <reviewer>  <timestamp>`.

## Open the view

```python
from prismabib.capture.registration_ui import registration_view
from prismabib.project import Project

project = Project.open("my-review")
registration_view(project, reviewer="sh")
```

Run the cell in a notebook. `reviewer` is required. A blank name raises `ValidationError`
when the view is built. The name appears in the header, so you can see under whose name an
event will be written. It is a name you type, not a login: as with the command line's
`--reviewer`, two people can type the same name.

The view has three sections, in this order: **Register a candidate**, **Reverse a
registration** and **Active registrations**. Every event the view writes carries the name in
its header. A reversal is therefore recorded under the reviewer who reverses, which can differ
from the reviewer who registered; to reverse under another name, open the view with that name.

## Register a candidate

In a project whose sources mode is `scopus`, registration is not available: the **Register**
button is disabled, and the alert in the view gives the reason. It is available in modes
`scopus+openalex` and `openalex`. Reversal is available in every mode.

1. **Read the candidates table.** It shows title, year, DOI, who pasted the candidate and
   when, and a state: `unregistered`, or `registered (<record id>)`. Only unregistered
   candidates appear in the **Candidate** select, so a candidate with an active
   registration cannot be selected for Register.
2. **Pick the candidate** from **Candidate**. You never type or see its identifier.
3. **Pick the match rule** from **Match rule**. The view preselects a rule only when exactly
   one of the three rules has a satisfying response. Otherwise you choose.

   | Rule | When it applies (ADR 0029 section 1) |
   | --- | --- |
   | `doi` | the work's DOI equals the candidate's DOI |
   | `title_year` | the candidate has no DOI; the normalised title and the year are equal |
   | `near_confirmed` | same normalised title with a different year, or one title a whole-word prefix of the other; needs your confirmation |

4. **Pick the captured OpenAlex response** from **Captured OpenAlex response**. Each entry
   reads `<run>/response-NNNN (<api view>, HTTP <status>)`. The list holds only responses
   in which **exactly one** work satisfies the chosen rule. You always choose the response
   yourself; the view never selects one for you, and the choice is cleared when you change
   the candidate or the rule.

   Responses that were not offered are counted, not hidden. The line under the select
   reads, for example, `2 response(s) offered; 1 with no work or several under this rule; 0
   unreadable.` A response is unreadable when the writer would refuse to read it: a status
   other than 200, an older field selection, or a checksum that does not match.

5. **Check the match evidence.** The view shows the rule and its definition, then a table of
   the candidate and the work side by side, row by row: title, year and DOI.
6. **Near matches only: confirm.** For `near_confirmed` the view names the near rule that
   fired, `same normalised title, different year` or `one title is a whole-word prefix of the
   other, same year`. A checkbox then appears: **I confirm this work is this candidate**.
   Register stays disabled until you tick it. Changing the candidate, the response or the
   rule clears the tick. The checkbox is never offered for `doi` or `title_year`.
7. **Read the confirmation text**, which is the last step before the write. It reads
   `Register <DOI>: <title> (<year>) under rule <rule>.`, with the near-match wording added
   when it applies.
8. **Click Register.** Success shows, in the alert region:

   > Registered registered:<event id> (event <event id>). It takes effect at the next `prismabib build <slug> --rebuild`.

   The candidates table then shows the candidate as `registered (...)`, and it leaves the
   Candidate select. The Reverse section gains the new registration at once.

The view passes `source_level=4` on every call. Only level 4 (an OpenAlex work) is
registrable, and the view has no control for the level.

### What a refusal looks like

A refusal appears in the same alert region, which is announced as an alert. It begins with
`Refused:` and then carries the writer's own message, unchanged. Nothing is written: the
registrations file keeps the same bytes and the same checksum sidecar. The view then re-reads
the files, so what you see matches what is on disk.

The messages you are most likely to meet, with the placeholders the writer fills in:

- `Refused: candidate '<candidate id>' is unresolved under 'doi': 0 works in
  'openalex/<run>/response-NNNN.jsonl' satisfy it (exactly one is required)`. The response you
  picked no longer contains exactly one matching work, for example because it was replaced
  under the open form.
- `Refused: the paper is already a Scopus record (<Scopus record id>); a registration would
  duplicate it`. This check reads the Layer 1 store as last built.
- `Refused: candidate '<candidate id>' already has an active registration (registered:<event id>)`.
  The same candidate was registered elsewhere, for example from another tab or the command
  line, while this form was open.
- `Refused: the paper already has an active registration (registered:<event id>)`.
- `Refused: a near match needs the reviewer's confirmation`. The Register button is disabled
  in that state, so you should not normally see this. It is the writer's own check, and it
  still applies if the form is driven some other way.

The refusals are the writer's rules, not the view's. A refusal you disagree with is a change
to the rules, which needs an ADR, not a change to this page.

## Reverse a registration

1. **Pick a registration** from **Registration to reverse**. Each entry reads
   `registered:<event id> - <candidate title>`. The **Active registrations** table below
   shows the same registrations as text: record, candidate, rule, reviewer and time.
   Reversed registrations are not listed.
2. **Read the warning.** Selecting a registration shows its impact before you act:

   > Reversing registered:<event id> orphans 3 current decision(s); the paper is currently
   > included. The decisions stay in the log. Reverse?

   - *Orphans* counts the current screening decisions on that record: one per stage and
     reviewer, with superseded ones not counted. These are the decisions a reversal would
     leave pointing at a record outside the project's records. Reversal is still allowed, and the view
     does not forbid it.
   - *Currently included* says whether the paper is in the set that the flow diagram's
     **Included** count is taken from, as the store was last built.
   - If the impact cannot be read, for example because no Layer 1 store exists, the alert
     shows `Impact unknown: <the error>`, and the warning says the impact is unknown. The view
     never shows a guessed count. Reverse stays available in that case.

3. **Pick a reason** from **Reversal reason**. The list is closed, and it is the writer's own
   list, not a copy:

   - `wrong_doi`
   - `wrong_title`
   - `duplicate_of_scopus`
   - `not_eligible`
   - `other`

4. **Enter a note** in **Note (required when the reason is other)**. The note is required
   only for `other`. For `other`, Reverse stays disabled while the note is empty or only
   whitespace. For the other reasons a blank note is simply not recorded.
5. **Click Reverse.** The click after the warning is the one confirmation: there is no second
   dialog. Success shows:

   > Reversed <register event id> (event <event id>). It takes effect at the next
   > `prismabib build <slug> --rebuild`; the decisions stay in decisions.jsonl.

   Reverse is disabled until a reason is picked and, for `other`, a note is entered. A refusal
   that gets past the disabled button reads `Refused: ...` and writes nothing. For example, the
   writer's own check on `other` with a blank note reads
   `Refused: reversal reason 'other' requires a non-empty note`.

The view has no edit and no delete. A reversal appends a `reverse` event to the registrations
file, and the register event stays in place. To correct a wrong DOI or title, reverse the
registration and then register the candidate again, as the **Correcting a registration** note
in the view says. A candidate that has been reversed is selectable again.

## After a change: the figures move at the next rebuild

A successful Register or Reverse appends one event to `decisions/registrations.jsonl` and
rewrites its checksum sidecar. Nothing else changes: the raw captures and `decisions.jsonl` are
not touched, and no screening decision is created.

The figures that depend on registrations are derived in Layer 1, and they do not move on the
click:

- the `registered` count in `prismabib flow`,
- the `registered_records` table, and
- the orphaned decisions listed by `project_orphaned_decisions`.

A plain `uv run prismabib build <slug>` reuses an existing store and loads nothing new; its
output says so. To fold a registration or a reversal into Layer 1, rebuild:

```bash
uv run prismabib build my-review --rebuild
uv run prismabib flow my-review
```

The success messages say "takes effect at the next `prismabib build <slug> --rebuild`". Until you rebuild, the flow diagram
still shows the numbers from before the change, as it does after a command-line registration.

## The same writer on the command line

The three commands, `prismabib register`, `prismabib reverse` and `prismabib registrations`,
call the same two writers. They take the same inputs the view derives for you, which are the
candidate identifier, the response path and the reason. They have no candidate table, no
impact warning and no confirmation text. Use them for scripts and continuous integration.

## Register a citation-search file in one batch

Citation searching (PRISMA 2020 item 7, "other methods") finds papers by following the
references of an included record (backward) or the papers that cite it (forward). These
registrations take the `citation_search` route, and the flow diagram counts them apart from
the manual Google Scholar registrations above. The rules are in
[ADR 0050](../architecture/adr/0050-citation-search-registrations.md).

`prismabib register-batch` takes the candidate file your citation search produced, already
deduplicated, and registers every row it can. It is available in sources modes
`scopus+openalex` and `openalex`.

**The candidate file** is a CSV with a header row. These columns are required:

| Column | Meaning |
|---|---|
| `title` | The paper's title, as found. |
| `year` | Its publication year. |
| `seed_record_id` | The `record_id` of the record whose references or citations led to it. |
| `direction` | `backward` (the seed cites it) or `forward` (it cites the seed). |
| `round` | `1` when the seed is a record from the database search; `2` or `3` when the seed is itself a citation-search registration. |

`doi` and `language` are optional. A row with a DOI is looked up by DOI; a row without one is
looked up by title and year.

Check what the batch would send first. A dry run writes nothing and sends nothing:

```bash
uv run prismabib register-batch my-review --file citation-candidates.csv \
  --reviewer "A. Reviewer" --dry-run
```

Then run it:

```bash
uv run prismabib register-batch my-review --file citation-candidates.csv --reviewer "A. Reviewer"
uv run prismabib build my-review --rebuild
uv run prismabib flow my-review
```

Each row goes through these steps, in order:

1. **Criteria checks.** A year outside the criteria's temporal window, or a language not listed
   in `criteria.yaml`, is refused before any lookup.
2. **Paste.** The row is added to `decisions/candidates.jsonl`, as a pasted candidate.
3. **OpenAlex.** The candidate is looked up in OpenAlex, and the response is sealed under
   `raw/openalex/`.
4. **Semantic Scholar fallback.** A candidate OpenAlex does not resolve is looked up in the
   Semantic Scholar Graph API, and the response is sealed under `raw/semanticscholar/`. An
   optional `SEMANTIC_SCHOLAR_API_KEY` in the environment or `.env` raises the rate limit;
   it is sent as a header and never stored.
5. **Register.** The paper is registered through the same writer as `prismabib register`, as one
   event in `decisions/registrations.jsonl`, with its route, direction, seed and round.

Rows that are not registered go to `<file>.refused.csv` (here
`citation-candidates.csv.refused.csv`): the original columns plus a `reason` column. A row lands
there when it fails a criteria check, when neither source holds exactly one match, when it
duplicates a record or an active registration, when its DOI conflicts with one pasted earlier for
the same title and year, or when the writer refuses it. If the Semantic Scholar lookup fails, the
rows that needed it go there too, and the rows OpenAlex resolved still register. A near match is
never registered by the batch: check the row against the source, correct it and run the batch
again with the corrected row. The registration view above and `prismabib register` write manual
registrations only, so do not use them for a citation-search paper.

What differs from a manual registration:

- **Document types.** Preprints, dissertations and reports are accepted, through classification
  map version 2. Manual registrations keep map version 1.
- **No DOI needed.** A paper with no DOI can be registered when it matches on title and year.
- **Filters.** A citation-search record is not tested against the subject-area, document-type
  or conference-whitelist restrictions. The year window and the language still apply.
- **A duplicate of a Scopus record excluded only by subject area** can be registered when that
  record is the only one that holds the paper. The event records the Scopus record in
  `scopus_excluded_duplicate`, and that Scopus record does not supersede the registration.
- **The resolved year is checked.** The writer refuses a paper whose year in the OpenAlex or
  Semantic Scholar response is outside the year window, even when the row's year is inside it.
- **Rounds form a chain.** A round 1 seed is a record that is not itself a citation-search
  registration; a round 2 or 3 seed is a citation-search registration of the round before.

`prismabib s2capture <slug>` runs only the Semantic Scholar step, for every pasted candidate
that no sealed OpenAlex response resolves, and seals the responses. A later `register-batch`
reuses them instead of asking again. It also takes `--dry-run`.

### A work OpenAlex holds without a type

Some works OpenAlex resolves have no `type`, or one the map does not cover. On the citation route
the batch then takes the document type from, in order:

1. **Semantic Scholar**, for the paper with the work's DOI or arXiv id (from its DOI, or from an
   `arxiv.org` address in any of its OpenAlex locations): `Conference` gives a conference paper,
   then `JournalArticle` an article.
2. **The OpenAlex source type**, of the primary location or else the first location that has a
   source: `journal` gives an article, `conference` a conference paper, and `repository` a
   preprint when the work has an arXiv id.
3. **OpenAlex `type_crossref`**: `proceedings-article` gives a conference paper,
   `journal-article` an article.

Only the type is borrowed; the title, year and venue stay OpenAlex's. The event records the step
in `type_source`, and with Semantic Scholar the sealed response in `type_payload_ref`. A work no
step types goes to the refused file, and the reason names every attempt. A work whose OpenAlex
response was sealed before the batch asked for `locations` and `type_crossref` is looked up again.
The rules are in [ADR 0051](../architecture/adr/0051-citation-search-follow-up.md).

### Correct a candidate's DOI

When a reference list printed a wrong DOI, the candidate keeps it, and a row with the right DOI is
refused as a DOI conflict. Correct it, with the reason, then run the batch again:

```bash
uv run prismabib candidates correct-doi my-review <candidate_id> --doi 10.1234/right \
  --reason "the reference list printed a wrong DOI" --reviewer "A. Reviewer"
```

The correction is appended to `decisions/candidates.corrections.jsonl`; nothing is rewritten.
It is refused while the candidate has an active registration (reverse the registration first),
and when the DOI has changed since you looked. `exports/candidate_doi_corrections.csv` lists the
corrections with their old and new DOI.

### Add an abstract to a registered record

A registered record whose source has no abstract (or no authors or affiliations) takes a manual
entry, as a database record does, once the abstract was found in an open source and approved:

```bash
uv run prismabib manual-entry my-review registered:<event_id> abstract \
  --value "The abstract text." --reviewer "A. Reviewer"
uv run prismabib build my-review --rebuild
```

The record then shows the abstract with source `manual` at level 5, and `exports/records.csv`
labels it `manual`. A field the record already has is refused. `manual-reverse` removes the entry.
An entry on a registration that is later reversed is reported as orphaned in the build report and
is not applied. A store built before this version must be rebuilt first.

## Accessibility

The project checks the following, automatically. It is not a conformance claim.

- **Labelled controls.** Every input control has a label, which is its Panel `name`. A unit
  test checks that every control in both sections has a non-empty name that Panel did not
  generate.
- **Text, not colour.** Each outcome starts with a word: `Refused:` for a refusal, `Registered`
  or `Reversed` for a success. The impact warning, the near-match wording and the confirmation
  are text. No meaning is carried by colour alone.
- **Announced alerts.** The alert region is a `role="alert"` element in the rendered HTML. A
  test asserts the attribute on the saved document, for a refusal in each section.
- **Keyboard use.** The view uses native form controls only, with no keys bound of its own.
  Its controls are in reading order, so Tab and Shift+Tab move through them in that order.
  Space and Enter press a button or tick the checkbox, and the arrow keys move through a select.
  The keyboard behaviour is by construction, and no test drives it in a browser.
- **Tables as text.** The candidates table and the active registrations table are HTML tables
  with header cells, not images.

What this does not establish:

- **No manual screen-reader pass.** The project owner has decided that none is required for this
  view, so the automated checks above are the verification that exists.
- **No WCAG conformance claim.** This page does not say that the view meets WCAG 2.x at any
  level.

## Do not run this view in the same notebook as the screener

!!! warning "Keep the registration view and `screener()` in separate notebooks or browser tabs"

    `screener()` installs a listener for keystrokes on the whole page, not only on its own
    cell. It is active on any page that holds the screener, including a cell that holds
    `registration_view`. While a Register or Reverse button has focus, pressing `i`, `e`, `u`,
    `n`, `p` or `z` can then act as a screening key, a stray `i` appends an include decision to
    `decisions.jsonl`, and `e` followed by a digit appends an exclude.

    Run the two views in separate notebooks, or in separate tabs under `panel serve`. Each
    served page has its own listener. The registration view binds no keys, so it does not
    need one.

## Related pages

- [Run a New Review](run-a-new-review.md), for the steps before registration.
- [Getting Started](../getting-started.md#what-exists-today), for the table of what each tool does.
- [ADR 0029: reviewer registration of a candidate as a record](../architecture/adr/0029-reviewer-registration-of-a-candidate-as-a-record.md),
  for the rules the writer enforces.
- [ADR 0033: FlowCounts registered count and orphaned decisions](../architecture/adr/0033-flowcounts-registered-count-and-orphaned-decisions.md),
  for the closed reason list and the orphan count.
- [ADR 0035: GUI for registering and reversing candidate records](../architecture/adr/0035-gui-registration-of-candidates.md),
  for the decisions behind this view.
