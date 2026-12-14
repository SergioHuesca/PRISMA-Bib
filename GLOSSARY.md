# prismabib

A tool for running a reproducible PRISMA 2020 systematic review, in which every number in the flow diagram and the manuscript is derived from stored data and never typed by hand.

## Language

### Data layers

**Layer 0**:
The immutable archive of what a search returned, kept as it arrived. Nothing downstream may change it.
_Avoid_: raw store, cache

**Layer 1**:
The normalised store of records, authors, venues, keywords and citations, rebuilt entirely from Layer 0. Disposable by design.
_Avoid_: database, corpus

**Layer 2**:
The human judgement that sits on top of Layer 1: the decision log and taxonomy coding. Append-only.

**Layer 3**:
The figures, tables, flow diagram, dashboard and exports computed from Layers 1 and 2. It stores no numbers of its own.

### Capture

**Project**:
One systematic review, with its query, eligibility criteria, captured data and decisions.

**Source mode**:
Which databases a project searches: OpenAlex only, Scopus only, or Scopus plus OpenAlex filling gaps. Recorded per project and fixed once a search or a decision exists.

**Search view**:
Which Scopus Search view a project's searches use: `COMPLETE` (the default) or `STANDARD`. It is set when the project is created and can be edited until its first search is sealed; after that it is fixed. A `STANDARD` search reads by offset in publication-year parts and sends no cursor. It is a recorded deviation from the build plan ([ADR 0047](docs/architecture/adr/0047-standard-search-view.md)).
_Avoid_: entitlement (that is what the key holds; the Search view is what the project asks for)

**Run**:
One execution of a search, stored in Layer 0 with a manifest describing it.

**Sealed run**:
A run that finished completely and whose manifest is written. A sealed run is never modified.
_Avoid_: completed run, finished run

**Record**:
As in PRISMA 2020: the title or abstract (or both) of a report indexed in a database. Here, one such item in Layer 1, identified by a stable record id.
_Avoid_: paper, work, entry (these name the source-specific raw form)

**Report**:
As in PRISMA 2020: a document supplying information about a particular study, such as a journal article, preprint or conference paper.

**Study**:
As in PRISMA 2020: an investigation that may be described in several reports. The flow counts here are counts of records; "reports not retrieved" cannot be expressed in them.

**Registered record**:
A record a reviewer adds because the search missed it. It is counted on its own line in the flow and never added to the identified count.

**Route**:
How a registered record was found: `manual_search` (a reviewer's manual Google Scholar search) or `citation_search` (following the references or the citations of a seed). It decides which eligibility tests the record takes and which line of the flow diagram counts it. Citation-search registrations also carry a direction, `backward` or `forward`, and a round, 1 to 3.

**Seed**:
The record whose references (backward) or citing papers (forward) led to a citation-search registration, named by its `seed_record_id`. In round 1 the seed is a record of the project; in rounds 2 and 3 it is an earlier citation-search registration.
_Avoid_: source record, parent

**Repeated entry**:
A record returned again within one search by repeated reading, which a `STANDARD` search uses to reach every record of a result set. It is counted in the paging record. It is never a duplicate in the PRISMA diagram, and it is never added to the identified count.
_Avoid_: duplicate

**Enrichment**:
In a `COMPLETE` project, fetching only the subject-area codes of every record from Scopus Abstract Retrieval, which the search does not return, so that a subject-area restriction can be applied. It must be complete before screening, because a half-enriched set of records cannot be filtered by subject area. In a `STANDARD` project enrichment is refused; the cascade's RDF step supplies the subject areas instead.
_Avoid_: OpenAlex enrichment (that is the cascade)

**Cascade**:
Filling a record's missing fields from further sources, in a fixed order. In a `COMPLETE` project the order is Scopus STANDARD, then Scopus META, then OpenAlex. The two Scopus steps run only when you opt in and set a Scopus budget; otherwise only OpenAlex runs. When they run, they supply affiliations only, and subject-area codes come from enrichment. In a `STANDARD` project the order is Scopus Abstract Retrieval RDF, once for each record, then OpenAlex. No opt-in is needed. The RDF step fills authors, author keywords, subject areas and affiliations; the abstract still comes from OpenAlex or manual entry. Records with no DOI are first looked up in OpenAlex by title, to find a DOI for the Scopus steps.

### Eligibility

**Criteria**:
The versioned, machine-readable eligibility rules of a project. Every amendment gets a new version.

**Automated exclusion**:
Removal of a record by the criteria alone (year, subject area, document type, venue, language), with no human decision.

**Decision**:
One reviewer's include, exclude or unsure judgement on one record at one screening stage, stored as an immutable event.
_Avoid_: label, vote

**Reviewer**:
The person who makes a Decision. The Reviewer name typed on each Decision is the only identity on a Decision in v1, and there are no accounts.

**actor**:
The word for the library's own record of who changed a Source mode. It is not a second identity on a Decision. The Screening screen shows it as "Changed by".

**Decision log**:
The append-only sequence of decisions. A change of mind is a new decision; the current state is derived from the whole log.

**Screening stage**:
One of the positions a record can reach in the PRISMA flow: raw, automated, language, title and abstract, full text, included. Only title and abstract and full text take human decisions.
_Avoid_: stage on its own, phase

**Build stage**:
One of the numbered units (0 to 11) in which the tool itself is built and released. Unrelated to a screening stage.
_Avoid_: stage on its own

**Undo**:
Withdrawing your own latest decision on the record on screen. It is logged as a new unsure decision that supersedes the earlier one, so the record counts as unsure, not unscreened. Both decisions stay in the decision log. Undo never withdraws another reviewer's decision. An undo never sends a record on to full-text screening, even when the setting below is on (ADR 0049).

**Unsure**:
A logged decision that keeps the record in the queue. It never counts as inclusion. At title and abstract, an unsure decision sends the record on to full-text screening only when `manual_abstract.unsure_to_fulltext` is on in `criteria.yaml` (ADR 0049). A chosen unsure does, and an undo's unsure never does. With the setting off, an unsure record stays at title and abstract.

**Unscreened**:
A record in the queue with no decision logged at the current screening stage. The flow output prints unsure and unscreened on one line, but they are different states.

**Reason code**:
The label required on every exclusion, chosen from a closed list declared in the criteria.

**Queue**:
The records that passed the automated criteria and are waiting for, or under, title and abstract screening.

### PRISMA flow

**Identified**:
The number of records the searches reported, summed over the project's distinct searches, before any removal. Re-running the same search does not add to it.

**Duplicates across searches**:
Records returned by more than one distinct search. They are removed before screening and reported on their own line.

**Duplicate DOI group**:
Records that share a normalised DOI. Reported, never removed; removing one is a screening decision.

**Included studies**:
The records whose full-text decision is include after passing every earlier screening stage. This is PRISMA 2020's "studies included in the review".
_Avoid_: corpus, final corpus (PRISMA 2020 does not use the word)

**Flow counts**:
The full set of numbers in the PRISMA 2020 diagram. They are recomputed from stored data on every request and must satisfy the diagram's consistency equations.

### Code names

**Corpus**:
The name the code gives to the handle every analysis takes: the records of a project at a chosen stage. It names a code object and is not a PRISMA term. Prose writes "records" or "included studies" for the concept and uses the word only to name the code object.
