# Decider experiment 2: finance/accounting split and manager level

Pre-registered on 2026-11-29, before any run. It follows the method of the first experiment ([../expandingSubcategories/EXPERIMENT.md](../expandingSubcategories/EXPERIMENT.md)). Nothing here changes once runs start. If a rule turns out to be unworkable, the run stops that part and says why in RESULTS.md.

## Why

- **Split.** Business ops has one `finance_accounting` slug (673 open jobs). The user wants two: `finance` and `accounting`.
- **Manager level.** Rubric r3 treats "<function> Manager" as an individual contributor unless the posting states reports. So "Corporate Accounting Manager" at Exa came out `senior`. About 2,100 open jobs have "Manager" in the title but a non-manager level.

## User decisions (2026-11-29)

| question | decision |
|---|---|
| Which "Manager" titles are `manager`? | **Management-tier titles.** Accounting, finance (FP&A, treasury), audit, payroll, tax, HR/people, recruiting, office and any "Operations Manager" are `manager` even with no stated reports. Product, program/project, account, customer success, partner, sourcing and marketing-channel managers stay judged by their seniority word. |
| What goes where in the split? | **`accounting`** = accountants, the close, controllership, revenue/technical accounting, tax, audit, payroll, AP/AR. **`finance`** = FP&A, strategic finance, treasury, financial analysts, corporate development, investor relations. |
| Relabel prod after merge? | **Every job on rubric r3**, finance/accounting jobs first. |
| Who labels gold? | **Opus subagents at low effort**, about 165 rows. |

The exact rules are in [LABELLING-GUIDE.md](../../../src/backend/api/eval/decider/LABELLING-GUIDE.md) (business ops table, Levels rule 5).

## Golden set changes

- **Top-up: 90 new open prod jobs**, read-only, not already in the golden or seed sets, one per company + title.
  - Strata: `finance` 28, `accounting` 28, management-tier "Manager" titles 22, individual-role "Manager" titles 6, rank-first "Manager, X" titles 6.
  - Split 60/40 tune/holdout within each stratum.
- **Definition changes on existing rows** (not corrections, so not counted against the 5% adjudication cap):
  - the 12 rows with gold `finance_accounting` get a fresh subcategory under the split;
  - the 63 business ops and growth rows with "Manager" in the title get a fresh level under rule 5.
  - Only the changed field is replaced. Every change is logged in `definition-change-2026-11-29.json`.
- **Labellers** follow the updated guide, see only the job text, and never see Decider's or prod's labels.
- **Blind adjudication** stays as before, for at most 5% of the new rows.

## Design under test

- One Decider call per job, as in r3. Only two parts of the rubric may change:
  1. the business ops sub-rubric: `finance_accounting` becomes `finance` and `accounting`;
  2. the level question: the management-tier rule.
- **Round 0** = r3 unchanged, scored on the updated gold (tune, holdout and the 57 human rows). r3 cannot answer `finance` or `accounting`, so those slugs score 0 there.

## Thresholds

Scored on holdout. "Manager slice" = business ops and growth rows with "Manager" in the title.

| metric | threshold |
|---|---|
| `finance` per-slug F1 | ≥ 0.70 |
| `accounting` per-slug F1 | ≥ 0.70 |
| Level accuracy on the manager slice (filter-consistent) | ≥ 85% |
| Individual-role "Manager" rows (gold not `manager`) answered `manager` | ≤ 10% |

## No regressions

Against round 0 on holdout:
- category, level and subcategory primary accuracy each drop by at most 1 point;
- the first experiment's thresholds still pass: category ≥ 93%, level ≥ 88%, subcategory primary ≥ 80%, category at confidence ≥ 0.9 ≥ 97%;
- every other slug with ≥ 8 holdout jobs keeps per-slug F1 ≥ 0.60, except `data_engineering`, which already misses (0.55).

On the 57 human rows: category ≥ 48 and level ≥ 47.

## Loop

Each round: one rubric change with one logged hypothesis ("this should fix X"), run on tune, score, read the errors, plan the next change.

Stop at the first of:
- every threshold met on tune;
- 2 rounds in a row that move none of the 4 threshold metrics by at least 1 point;
- 4 rounds.

Then score holdout once. A miss is reported as a miss. A tune–holdout gap above 5 points on any threshold metric is reported as overfitting.

## Anti-overfitting

- No golden title or company quoted in the rubric (`decider_eval run` refuses one).
- Word caps stay: shared rubric 600, each sub-rubric 400. r3's shared part is already 597, so the new rule has to replace wording, not add to it. If that proves impossible, the shared cap may rise to 650 once, reported as a deviation.

## Budget

- Decider: at most $2 in total (a full run is about $0.04).
- Claude: gold labelling only, about 165 rows at low effort. Stop at 80% weekly usage.

## Outputs

- Updated `golden.jsonl`, `LABELLING-GUIDE.md` and `definition-change-2026-11-29.json`.
- The winning rubric as `api/data/decider_rubric.json` (r4) and new `baseline/summary-*.json`.
- `RESULTS.md` beside this file, and a review queue of at most 50 jobs.
