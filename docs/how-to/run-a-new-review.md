# Run a New Review

Executing a review end to end: create the project, capture Scopus into Layer 0, build
Layer 1, screen, and read the PRISMA counts.

This page covers **steps 1–5**. Full-text acquisition, taxonomy coding, bibliometrics, the
dashboard and export are built; the end of this page names what is not built, and
see [Limitations](../methodology/limitations.md) for what that costs you in practice.

The running example uses the slug `my-review`. Substitute your own; nothing below depends
on the topic.

If you have never run this before, read [Getting Started](../getting-started.md) first —
in particular its statement of the Scopus entitlement requirement for the project's Search view, which
decides whether any of this can work for you at all.

## Step 1: create the project

### 1a. Clone and set up

```bash
git clone https://github.com/SergioHuesca/PRISMA-Bib.git
cd PRISMA-Bib
uv sync
```

### 1b. Configure environment variables

Create a `.env` file (never committed) in the repository root:

```bash
SCOPUS_API_KEY=<your_api_key>
SCOPUS_INSTTOKEN=                # Leave empty unless your institution issued a separate token
ELSEVIER_SD_API_KEY=             # Used by full-text acquisition (ScienceDirect); may be the Scopus key
PRISMABIB_PROJECTS_ROOT=./projects
```

**Important:** Do not paste your API key into `SCOPUS_INSTTOKEN`. That field is for a
separate institutional token issued for the same key. If you put your API key there,
Scopus returns `401 "Institution Token is not associated with API Key"`. See
[Provenance — troubleshooting](../architecture/provenance.md#troubleshooting-scopus_insttoken-trap).

`.env` is not needed for the next step. `prismabib init` creates directories and
templates without touching the network, and resolves its projects root through
`ProjectsRootSettings`, which requires no credential. Your key is first used by
`prismabib search`.

### 1c. Scaffold the project

```bash
uv run prismabib init my-review --sources scopus --title "My systematic review"
```

Do **not** create the directory and files by hand. `Project.init` — which is what this
command calls — writes the whole §2.3 skeleton, including a `criteria.yaml` you will
otherwise not have, and screening later fails without it:

```
projects/my-review/
├── project.toml          # [project] metadata + a scaffolded, empty [query] table
├── criteria.yaml         # a commented eligibility-criteria template
├── decisions/
│   └── decisions.jsonl   # empty; the append-only Layer 2 log
├── raw/                  # Layer 0 (never git-tracked)
├── store/                # Layer 1 (never git-tracked)
├── taxonomy/rules/
├── fulltext/             # (never git-tracked)
└── exports/
```

`init` takes `--title/-t` and `--root/-r` (a projects root overriding
`PRISMABIB_PROJECTS_ROOT` for this one command). It is idempotent: re-running recreates a
missing directory but never overwrites `project.toml`, `criteria.yaml`, or
`decisions.jsonl`, and reports `Reused` rather than `Created` when it finds an existing
project.

The same thing from Python, if you prefer:

```python
from prismabib.project import Project

project = Project.init("my-review", title="My systematic review")
```

`Project` is a dataclass of `(slug, root)`. Construct it through `Project.init(...)` for a
new project or `Project.open("<slug>")` for an existing one — never
`Project(some_path)`, which is not a valid call.

### 1d. Fill in `project.toml`

`init` scaffolds `[query]` empty. Fill it in:

```toml
[project]
slug = "my-review"
title = "My systematic review"
created = 2026-08-25
track_decisions = true

[query]
terms = [
  "urban heat island",
  "urban thermal environment",
]
compound_terms = [
  { all = ["heat exposure", "urban"] },
]
fields = ["TITLE-ABS-KEY"]
```

**`[project]`:**

- `slug` — machine-readable identifier, also the directory name
- `title` — human-readable title for the review
- `created` — the date you started (ISO 8601)
- `track_decisions` — whether `decisions.jsonl` is committed to git for auditability
  (recommended)

**`[query]`:**

- `terms` — simple terms, each wrapped in `TITLE-ABS-KEY("...")` and OR-ed together
- `compound_terms` — a **list** of groups that must all co-occur: each entry is a mapping
  `{ all = [...] }`, AND-ed within the group and OR-ed with everything else. A bare string,
  a single group written without its surrounding `[ ]`, or any key other than `all`, raises
  `ConfigError` rather than being coerced into something plausible-looking. Repeated
  `[[query.compound_terms]]` headers are the same thing and read better when there are many
- a key `[query]` does not define raises `ConfigError` naming the closest valid one, rather
  than being dropped and running a narrower search than the file describes
- `fields` — the Scopus field code(s) applied to every term. With more than one, each term
  becomes a parenthesised OR across them

The query builder renders the above into exactly:

```
TITLE-ABS-KEY("urban heat island") OR TITLE-ABS-KEY("urban thermal environment") OR (TITLE-ABS-KEY("heat exposure") AND TITLE-ABS-KEY("urban"))
```

Quotes and backslashes inside a term are escaped, so a term cannot break out of its clause
and inject extra Boolean structure. An empty query (`terms` and `compound_terms` both
empty) raises `ValidationError` instead of running against the whole database.

There is no `[snapshot]` table. `retrieved_at` and the Scopus view are not configuration:
the view is the project's Search view, `COMPLETE` by default, and it is fixed once a search is sealed. The retrieval time is recorded by the capture itself in
`manifest.json`, which is the only place it can be trustworthy.

### 1e. Fill in `criteria.yaml`

This file is the machine-readable half of your protocol; every automated filter comes from
it, and every decision event records its `version`. The template is commented. What decides
numbers:

```yaml
version: 0.1.0            # semantic; bump whenever you change anything below

temporal:                 # inclusive both ends, from the record's cover date
  year_start: 2015
  year_end: 2026

subject_areas: []         # needs `prismabib enrich` (COMPLETE) or `prismabib cascade` (STANDARD) first — see below

doc_types:
  include: [ar, cp]       # Scopus subtype codes; empty = no restriction
  conference_whitelist: []

languages: [English]      # Scopus's own language string, matched exactly

manual_abstract:
  exclude_reason_codes: [OFF_TOPIC, REVIEW_OR_SURVEY, NOT_PRIMARY_RESEARCH]
manual_fulltext:
  exclude_reason_codes: [NO_FULL_TEXT, WRONG_POPULATION, INSUFFICIENT_DATA]
```

- **An empty list is "no restriction on that dimension"**, not "match nothing".
- **`languages` matches exactly** (case-insensitively): `"English"`, not `"en"`. A record
  with no language recorded is kept.
- **`conference_whitelist` is a case-insensitive substring match**, applied only to records
  whose venue is a conference; a journal article is never excluded by it.
- **Unknown keys are refused**, with the closest valid key named — `language:` for
  `languages:` is caught rather than silently dropped.
- **An inverted year window is refused** rather than leaving you with no records.
- **`subject_areas` cannot be enforced** on records captured from the Scopus Search API in a
  `COMPLETE` project, because `view=COMPLETE` does not return subject-area codes. A non-empty list
  raises `ConfigError`. See
  [Limitations](../methodology/limitations.md#subject-areas). Running `prismabib enrich` first
  makes the filter work once it has covered every record; it needs a different Scopus
  entitlement from Search (a key entitled for one is often not entitled for the other), and
  the same section explains the completeness rule. In a `STANDARD` project, `enrich` is refused
  and `prismabib cascade` supplies the subject areas from Scopus RDF.

The `exclude_reason_codes` lists are a closed vocabulary: an exclusion citing an
undeclared code is refused. Edit the starters to the reasons your review distinguishes.

The setting `manual_abstract.unsure_to_fulltext` is off by default. Leave it out unless your
protocol sends a record marked unsure at title and abstract on to full-text screening. Then add
`unsure_to_fulltext: true` under `manual_abstract` ([Amend Eligibility Criteria](amend-eligibility-criteria.md)
explains the key, and how to turn it on after screening has begun). See [ADR 0049](../architecture/adr/0049-unsure-to-fulltext-opt-in.md).

Commit both files. Criteria history is resolved from git alone
([Amend Eligibility Criteria](amend-eligibility-criteria.md)), so an uncommitted version
cannot be replayed.

## Step 2: run the search and capture Layer 0

### 2a. Execute the search

```bash
uv run prismabib search my-review
```

Or, from a notebook or script:

```python
from prismabib.capture.writer import capture_search
from prismabib.project import Project

project = Project.open("my-review")
manifest = capture_search(project)

print(f"Run ID: {manifest.run_id}")
print(f"Total records: {manifest.total_results}")
print(f"Pages fetched: {manifest.pages_fetched}")
print(f"Payload SHA-256: {manifest.payload_sha256}")
```

`capture_search` also accepts an explicit `query=` string, which overrides the
`project.toml` `[query]` table for that run. Use it deliberately: the query is recorded in
the manifest either way, but a query that is not in `project.toml` is not in git.

The run:

1. Reads `project.toml` and builds the Boolean query
2. In a `COMPLETE` project, connects to the Scopus Search API with `view=COMPLETE` — never falling
   back to `STANDARD`; a 403 raises `EntitlementError` and stops the run. A `STANDARD` project
   connects with `view=STANDARD` and sends no cursor; see
   [Limitations](../methodology/limitations.md#search-view-standard).
3. In a `STANDARD` project, reads each part by offset (`start`, `count=25`), with no cursor; see [Limitations](../methodology/limitations.md#search-view-standard). In a `COMPLETE` project, paginates with a cursor (from `cursor=*`), never `start`/`count`, which caps at 5,000
4. Writes each page to `projects/my-review/raw/<run_id>/page-0000.jsonl`,
   `page-0001.jsonl`, … with the response envelope alongside it in
   `page-0000.meta.json`, and saves a `cursor.json` sidecar after every page
5. On completion writes `manifest.json`, deletes the cursor sidecar, and seals the run

**If interrupted:** run the same command again (or call `capture_search(project)` again).
It finds the unsealed run directory whose recorded query, view and endpoint match, resumes
from the saved cursor, and completes the run. Pages already in Layer 0 are never
re-requested and cost no quota.

### 2b. What is written

```
projects/my-review/
├── project.toml
├── criteria.yaml
├── raw/
│   ├── 20260825T090000Z-3f9a2c11/     # one run directory
│   │   ├── page-0000.jsonl            # one Scopus entry per line (25 per page)
│   │   ├── page-0000.meta.json        # the response envelope, minus `entry`
│   │   ├── page-0001.jsonl
│   │   ├── ...
│   │   └── manifest.json              # sealed: query, view, total_results, SHA-256
│   └── _cache/                        # legacy shared cache (pre-ADR 0038); never read, safe to delete
```

While a run is unsealed it also holds `_http/`, its own HTTP cache, which exists only to
resume that run and is deleted when the run is sealed. The clients reject a body that is not
parseable JSON before they cache it, so a 200 response with an HTML or other non-JSON body is not cached. Scopus also checks the response shape. An entry
written by an earlier version can still hold such a body: reading it raises `ValidationError`
on every call, and prismabib does not evict it, so delete that entry from the run's `_http/`
by hand.

- **`raw/` is never tracked by git** (see
  [Architecture Overview](../architecture/overview.md#repository-structure)) — it is large
  and licensed; the manifest is what makes the run reproducible.
- **`manifest.json` is the source of truth for "records identified"**: `total_results` is
  copied from Scopus's own `opensearch:totalResults`, never derived from a count of rows or
  pages. One manifest is one *search*: a review that runs a second search string gets a second
  run directory, and the diagram's identification count is the sum over the project's distinct
  searches ([ADR 0013](../architecture/adr/0013-identified-sums-across-searches.md)). Re-running
  the same query — to refresh citation counts — adds a run and no identification. It
  issues every request again, so it **spends the query's full quota** and its citation
  counts are as of the new run's `started_at` (ADR 0038).
- **`payload_sha256`** hashes every page file concatenated in fetch order. The same
  response bodies reproduce it byte for byte; a re-run is a new run and requests them
  again.
- **The run is sealed.** Sealing is the presence of `manifest.json`, and every write path in
  `capture/writer.py` refuses a sealed directory (`SealedRunError`) — immutability enforced
  in code, not by convention. A later `search` starts a new run directory.
- **One page is two files.** `page-NNNN.jsonl` is true JSON Lines, one record per line, so a
  record's `payload_line` addresses *that record*; the envelope lives in the sibling
  `.meta.json`. Together they reconstruct the response exactly.

### 2c. Verify the run

```python
import json
from pathlib import Path

manifest_path = Path("projects/my-review/raw/20260825T090000Z-3f9a2c11/manifest.json")
print(json.dumps(json.loads(manifest_path.read_text(encoding="utf-8")), indent=2))
```

You should see:

- `query` — the Boolean string built from your `project.toml`
- `view` — `"COMPLETE"`
- `total_results` — this search's contribution to the PRISMA "records identified" count (the
  sum over distinct searches, where there is more than one)
- `pages_fetched` — how many pages Scopus returned
- `payload_sha256` — the content hash for provenance verification
- `client_version` — the prismabib version that made the capture, derived from the git tag
- `criteria_version` — the `criteria.yaml` version in force at capture time

## Step 3: build Layer 1

```bash
uv run prismabib build my-review
```

Equivalently:

```python
from prismabib.store.load import build_store

stats = build_store(project, rebuild=True)
print(stats.records_loaded, stats.duplicate_doi_groups)
```

Only **sealed** run directories are loaded; a legacy `raw/_cache/` is skipped. The traversal order
is fixed (runs by `run_id`, then each run's `payload_files` in fetch order, then line
order), which is what makes two builds over identical Layer 0 input produce identical
per-table checksums.

- **Without `--rebuild`, an existing store is reused as-is** and any run captured since it
  was built is not loaded. The command says so. After a new `search`, use
  `uv run prismabib build my-review --rebuild`.
- **A rebuild is all or nothing.** `--rebuild` builds beside the store and swaps it in only
  when complete, so a failed or interrupted rebuild keeps the previous store. If the store
  holds no records while a sealed run in `raw/` reports results, a plain `build` raises
  `StoreError`: re-capture that run or inspect its page files. A rebuild reproduces the same
  empty store until `raw/` is fixed.
- **Duplicates are reported, never applied**: `duplicate_doi_groups` /
  `duplicate_records` count normalised-DOI collisions, and both rows stay in the store.
  Removing one is a screening decision.
- **The store is derived and disposable.** Delete `store/corpus.duckdb` and rebuild; nothing
  is lost. Layer 0 is the archive of record. Deleting the file only bypasses the refusal
  above: the rebuild reads the same `raw/` and reproduces the empty store.
- Affiliation country strings that do not map to an ISO 3166-1 alpha-3 code are kept
  verbatim and listed in the output, never dropped.

## Step 4: screen

Open the screening view in a notebook cell:

```python
from prismabib.project import Project
from prismabib.screening.ui import screener

project = Project.open("my-review")
screener(project, stage="title_abstract", reviewer="sh")
```

The same object serves outside the notebook with no code change —
`panel serve screen.py` on a file whose last line is that call.

**Keyboard map.** The mouse is optional; the bindings work without the pointer entering
the widget, because the listener is on the document rather than on a widget that would
need focus.

| Key | Does |
| --- | --- |
| `i` | include this record |
| `e` then a digit | exclude, under the reason code that digit names (see below) |
| `u` | unsure — logged. The record stays in the queue, or goes on to full-text screening if `manual_abstract.unsure_to_fulltext` is on |
| `n` / `p` | next / previous record, without deciding |
| `z` | undo: appends a reversal for the previous record and steps back |
| `?` | show or hide the keyboard map |

A bare digit does nothing: `e` first is what makes an exclusion two deliberate
keystrokes, so a hand resting on the number row cannot file exclusions under codes
nobody chose.

**The digits come from `criteria.yaml`.** The palette is
`manual_abstract.exclude_reason_codes` for `stage="title_abstract"` and
`manual_fulltext.exclude_reason_codes` for `stage="fulltext"`. Each stage is numbered on its
own, in one of two ways:

- If every code in the stage's list ends in a single digit from 1 to 9, and no digit is
  repeated, each key is the code's own number. `E1` to `E6`, `E8` and `E9` get keys 1 to 6,
  8 and 9, and key 7 is unused.
- Otherwise the first nine codes get keys 1 to 9, in the order they are declared. A code
  after the ninth has no key, but you can still pick it with the mouse. A two-digit code
  such as `E12` does not count as a code's own number.

An unused digit says `no reason code 7 in criteria.yaml`. It files nothing and leaves the
`e` armed. Add a code to the file and it appears the next time the view is built, with no code
change and no way for the palette to offer a code the log would refuse.

**Each reason can carry its meaning.** In `criteria.yaml`, an item of `exclude_reason_codes`
is a plain code (`- E8`) or a code with its meaning on the same line (`- E8: Not in English.`).
The meaning appears on each reason button, as `8: E8 Not in English.`, and in the `?` help
under **Exclusion reasons (after e)**. Quote a meaning that contains `: ` or ` #`, and quote
any code or meaning that YAML would read as a boolean, number, date or null, such as `"NO"`.
The Criteria screen shows one reason per line as `E8: Not in English.`, and saving keeps the
meanings.

**What the view shows, and what it hides.** Title, abstract, year, document type and author
keywords. In blind mode, which is the default, nothing else. With `blind=False`, the view also
shows the venue, author names and citation counts. Venue, author names and citation counts
move human judgement, so blind mode leaves them out of the view model entirely rather than
styling them away. A venue rule such as `conference_whitelist` is applied before screening,
so hiding the venue stops no criterion from applying.

**Every decision is on disk before the view moves on**, `fsync`ed, so a kernel death
costs at most the record on screen. Re-opening the view folds the log and resumes at the
first record you have not resolved; a decision another reviewer made does not resolve it
for you.

**Progress and pace** are shown throughout: `n / N` decided, decisions per minute for
*this* session, and an estimate of the time left. The pace is measured from your first
decision of the session, not from the whole log, so re-opening a half-finished review
does not report the whole review's work as if it had happened in the last minute.

Decisions can also be recorded directly, which is what the view does underneath and what
a scripted backfill should use:

```python
from prismabib.prisma.log import DecisionLog
from prismabib.project import Project
from prismabib.stage import PrismaStage
from prismabib.store.load import Corpus

project = Project.open("my-review")

# Everything that survived the automated filters — the title/abstract queue.
corpus = Corpus.open(project)
queue = corpus.records(PrismaStage.LANGUAGE).select("record_id", "year", "title")

log = DecisionLog(project)
log.append(
    stage=PrismaStage.TITLE_ABSTRACT,
    record_id="scopus:2-s2.0-85101234567",
    reviewer="sh",
    decision="exclude",  # "include" | "exclude" | "unsure"
    reason_code="REVIEW_OR_SURVEY",  # required for "exclude"; must be declared for the stage
    note="secondary study",
)
```

Full-text decisions are the same call with `stage=PrismaStage.FULLTEXT`, and are only
meaningful for records that passed title/abstract screening — `M_full` is computed by
filtering `M_abs`.

Each append is written in one `write(2)`, `fsync`ed, and covered by a rewritten
`decisions.jsonl.sha256` sidecar under an exclusive `flock`. Nothing is ever edited: a
reversal is a new event, and the fold key `(stage, record_id, reviewer)` decides which
event currently counts. `criteria_version` is stamped automatically from the current
`criteria.yaml`.

To change criteria mid-review, see
[Amend Eligibility Criteria](amend-eligibility-criteria.md) — `engine.replay()` tells you
what the amendment costs in screening labour *before* you commit to it.

## Step 5: read the PRISMA flow counts

```bash
uv run prismabib flow my-review
```

Or:

```python
from prismabib.prisma.flow import compute_flow_counts

counts = compute_flow_counts(project)
counts.assert_consistent()
```

Every number is recomputed from Layer 1 and `decisions.jsonl` on each call; nothing is
cached or stored. The CLI prints the counts and, if the diagram's arithmetic does not
close, a warning on stderr — it still prints the numbers and still exits `0`, because an
incomplete-but-valid capture is a state you need described rather than one that should look
like a crash. Do not publish a diagram whose warning you have not explained. See
[PRISMA Mapping](../methodology/prisma-mapping.md) for the box-by-box audit table and the
five consistency equations, and [when equation 1 does not
close](../methodology/prisma-mapping.md#when-equation-1-does-not-close) for the causes to work
through when it does not.

If this review ran more than one search string, "records identified" is the sum of
`total_results` over the distinct searches, and two "removed before screening" counts sit
between it and the automated filters: records both searches returned, and entries the loader
could not read ([ADR 0013](../architecture/adr/0013-identified-sums-across-searches.md)).
Report all three — the sum is not auditable from one manifest.

---

## Step 6: export the citable bundle

```bash
uv run prismabib export my-review
```

This writes `projects/my-review/exports/`, and nothing in it was typed by a human:

```
exports/
  figures/
    prisma_flow.svg     the PRISMA 2020 diagram
    prisma_flow.csv     its source numbers, so a reader can check the figure
  tables/
    eligibility_criteria.{csv,md,tex}
    top_venues.{csv,md,tex}
    citation_statistics.{csv,md,tex}
    top_cited.{csv,md,tex}
  numbers.json          every scalar your manuscript may cite
  manifest.json         criteria version, run ids, package version, git SHA
```

Every figure ships its source CSV beside it. That is not decoration: a figure a reader
cannot check the numbers of is a picture, not evidence.

### Two warnings worth understanding

`manifest.json` records the git commit of **prismabib itself** — not your project
directory — because that is what makes a number traceable to a published state of the
code. Two states break that traceability, and the export tells you about both:

- **`dirty: true`** — you exported with uncommitted changes, so the recorded SHA does not
  describe the code that ran.
- **`commit_is_pushed: false`** — the commit is real but on no remote branch, so a reader
  cannot fetch it. `dirty` does not cover this, which is why it is reported separately.

Neither stops the export. Both mean the numbers are not yet citable.

## Step 7: write the manuscript against `numbers.json`

Never type a count into your paper. Cite the key:

```markdown
We screened {{flow.after_language}} records, excluded {{flow.excluded_title_abstract}}
at title and abstract, and included {{flow.included}} studies.
```

Then fill it:

```bash
uv run prismabib fill paper.md projects/my-review/exports/numbers.json -o paper.filled.md
```

`fill` exits non-zero in **both** directions, and the second is the one that matters:

- The manuscript cites a key `numbers.json` does not define → a sentence would lose its
  number silently.
- `numbers.json` defines a key the manuscript never cites → a number that was once
  load-bearing is no longer cited, so the claim it supported may have been edited away
  with it.

Placeholders inside fenced code blocks are left alone, so a methods section can document
this syntax without corrupting its own example.

### Adding a number to `numbers.json`

The key set is a contract with every manuscript that cites it, and it is snapshotted in
`tests/golden/report/__snapshots__/numbers_keys.json`. Adding a key is meant to be a
reviewable diff:

1. Add it in `prismabib/report/numbers.py`, as a scalar — `int`, `float`, `str` or `bool`.
   A list or a mapping has no sensible rendering inside a sentence and is rejected.
2. Run the golden tests. They fail, showing exactly which key appeared.
3. Update both snapshots **from the measurement**, and say in the PR which deliberate
   change moved them. Never regenerate a golden to make a test pass (§5 risk 11).

Removing a key is the same process in reverse, and it breaks `fill` for any manuscript
still citing it — which is the intended behaviour, not an inconvenience.

## What is not here yet

- **Full-text retrieval and extraction** are built: `prismabib fulltext` runs them, and
  entitlement gaps are recorded per resolver.
  "Reports not retrieved" cannot be expressed in `FlowCounts` and must be reported in prose.
- **Inter-reviewer agreement statistics** — the decision log already folds per reviewer,
  so a second coder can screen the same records independently, but nothing computes a
  kappa from the two sets yet.
- **Three of Stage 10's tables** — the taxonomy distribution, dataset/benchmark usage and
  research-gap tables read analysis output that does not exist yet. They arrive with the
  stages that own their data ([ADR 0015](../architecture/adr/0015-stage-order-and-stage-10-scope.md)).
- **The `prismabib code` command** is deliberately absent rather than stubbed: an absent
  command fails with "No such command", which is honest, while a stub that accepts arguments
  and does nothing is indistinguishable from a working one. The taxonomy coder itself is in
  `prismabib.taxonomy`; bibliometrics and the Panel dashboard are built.

See [Limitations](../methodology/limitations.md) for the consolidated list.

---

See [Architecture Overview](../architecture/overview.md) for the four-layer design,
[Provenance](../architecture/provenance.md) for how a number traces back to Scopus, and
[Getting Started](../getting-started.md) for the shorter walkthrough of the same path.
