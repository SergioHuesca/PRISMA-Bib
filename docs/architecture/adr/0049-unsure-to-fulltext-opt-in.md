# ADR 0049: Unsure records can go to full-text screening

## Status

Accepted, 2026-12-08. Amends line 973 of the frozen build specification ("`unsure` never resolves to inclusion; it keeps the record in the queue and is reported separately"). The amendment applies only to projects that set `manual_abstract.unsure_to_fulltext: true` in `criteria.yaml`. Every other project keeps the line as written. The build specification is not edited. Neither are older records, including [ADR 0046](0046-undo-and-cancel-rules.md), which this record relates to. Spec: issue #531.

## Context

Line 973 of the build specification keeps a title/abstract `unsure` Record in the title/abstract queue. Only a Reviewer's `include` or `exclude` settles a Record there.

Some review protocols send a Record marked unsure at title/abstract on to full-text screening, where the full text can settle the question. A project that follows such a protocol could not do that.

[ADR 0046](0046-undo-and-cancel-rules.md) logs an undo as an `unsure` Decision, so an undone Record counts as Unsure. That rule stays. An undo must also never send a Record forward, so that taking back a Decision does not change the next stage.

## Decision

1. **Opt-in setting.** `criteria.yaml` gains `manual_abstract.unsure_to_fulltext`, a boolean with the default `false`. It is refused under `manual_fulltext`. While it is false, prismabib leaves the key out of the file it writes, so a file without the key is written back byte for byte.

2. **Forwarding rule.** With the setting on, a Record enters `M_abs` when either of these holds:
   - its aggregated title/abstract Decision is `include`, as before; or
   - its aggregated title/abstract Decision is `unsure`, and at least one Reviewer's latest title/abstract event is a chosen `unsure`.

   A chosen `unsure` is an `unsure` event whose note does not start with `undo: supersedes ` (`UNDO_NOTE_PREFIX`, in `prisma/events.py`). An undo is an `unsure` with that prefix, so an undo never forwards a Record. `ScreeningQueue.decide()` refuses a note that starts with the prefix, so a chosen Decision cannot carry it. The aggregation rule of [ADR 0008](0008-multi-reviewer-adjudication.md) is unchanged. Any `exclude` still wins, so an `exclude` and an `unsure` from two Reviewers do not forward the Record.

3. **Full text.** A forwarded Record is in `M_abs`. It therefore appears in the full-text queue, and full-text retrieval (`fulltext/run.py`) fetches it. A full-text `unsure` still never reaches the included studies: `M_full` admits only a full-text `include`.

4. **Title/abstract queue.** Unchanged. A forwarded Record stays in the title/abstract queue, because its title/abstract Decision is not `include` or `exclude`.

5. **Decision log.** Unchanged. There is no new Decision value and no new event field.

6. **Counts.** `FlowCounts` gains one integer field, `unsure_forwarded_title_abstract`, declared after `retrieved_fulltext`. It counts the Records in `M_abs` whose aggregated title/abstract Decision is `unsure`. It is part of `retrieved_fulltext`, and it is 0 when the setting is off. `numbers.json` gains the key `flow.unsure_forwarded_title_abstract` for every project. As [ADR 0007](0007-flow-counts-unsure-fields.md) and [ADR 0033](0033-flowcounts-registered-count-and-orphaned-decisions.md) did, this record makes the addition to the frozen `FlowCounts` contract. `unsure_title_abstract` keeps its arithmetic. `prismabib fill` treats the new key as optional, like the `methods.*` keys, so a manuscript template written before this record still fills.

7. **Labels.** With the setting on, `unsure_title_abstract` is labelled "undone or not yet screened". Its Records are the unsure Records that were not forwarded, which are undone Records and Records not yet screened. The diagram, the CLI `flow` report and the GUI flow table also show "of which unsure at title/abstract" with N when N is above 0. With the setting off, every label stays as it is.

8. **Known limit.** The renderers read the setting from the current `criteria.yaml`, not from the counts snapshot. A snapshot applies the setting of the criteria it is built from. So after a criteria change, a label can show a different setting from the counts printed beside it.

## Consequences

- A project that does not opt in sees no change in its Records, sets, labels or diagram. Its `numbers.json` gains the new key, which is always 0 for it.
- Turning the setting on changes `M_abs` at once for every Record with a chosen unsure at title/abstract. No Decision is rewritten, and every Decision stays in the log.
- An undone Record counts as Unsure, as [ADR 0046](0046-undo-and-cancel-rules.md) says. It is never forwarded, so it stays behind at title/abstract under the label "undone or not yet screened".
- `replay()` does not compute `M_abs`, so it does not show this change. Compare `compute_flow_counts()` before and after the change.
- The build specification, [ADR 0046](0046-undo-and-cancel-rules.md) and the other older records are not edited. This record is the only place the deviation is written down.
- Changing any part of this record requires a new ADR.
