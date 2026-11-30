# Decider experiment 2b: results (2026-11-29)

Run as pre-registered in [EXPERIMENT-r4c.md](EXPERIMENT-r4c.md). Round r4c-r2 ships as rubric **r5** (`r5.6bb5cf2092`) in `src/backend/api/data/decider_rubric.json`. Run files are in `src/backend/api/eval/decider/runs/r4c-*/` (gitignored).

## Outcome

r5 misses two of the three holdout2 bars. So does r4. r5 is closer on both, and it passes every no-regression check, so it ships under the decision rule.

**Thresholds (holdout2, 60 jobs, scored once per rubric)**

| metric | r4 | r5 | bar | r5 |
|---|---|---|---|---|
| Individual-role "Manager" answered `manager` (any category), list exactly as pre-registered | 40.5% (15 of 37) | 27.0% (10 of 37) | ≤ 10% | **miss** |
| same, counting plurals and "programme" as `slices.py` does | 42.1% (16 of 38) | 28.9% (11 of 38) | ≤ 10% | **miss** |
| Level accuracy, filter-consistent | 71.7% | 80.0% | ≥ 85% | **miss** |
| `mixed_tier` gold-manager rows answered `manager` | 100% (20 of 20) | 100% (20 of 20) | ≥ 85% | pass |

**No regressions (tune2, 617 scored jobs, r5 against r4)**

| check | r4 | r5 | bar | |
|---|---|---|---|---|
| Category accuracy | 96.4% | 96.6% | drop ≤ 1 pt | pass |
| Level accuracy, filter-consistent | 95.0% | 95.8% | drop ≤ 1 pt | pass |
| Subcategory primary accuracy | 94.1% | 94.3% | drop ≤ 1 pt | pass |
| `finance` F1 | 0.96 | 0.96 | ≥ 0.70 | pass |
| `accounting` F1 | 0.97 | 0.97 | ≥ 0.70 | pass |
| Manager-slice level accuracy (112 jobs) | 96.4% | 97.3% | ≥ 85% | pass |
| 57 human rows: category | 53 | 51 | ≥ 48 | pass |
| 57 human rows: level | 48 | 48 | ≥ 47 | pass |

**By holdout2 stratum (level accuracy)**

| stratum | jobs | r4 | r5 |
|---|---|---|---|
| `mixed_ic` | 25 | 9 | 14 |
| `pm_comma` | 15 | 14 | 14 |
| `mixed_tier` | 20 | 20 | 20 |

**Tune2 against holdout2 (r5).** The gap is large: individual-role rate 3.7% vs 28.9%, level 95.8% vs 80.0%. Holdout2 is not a random sample. It was built from the hard shape, and tune2 holds only about 6 titles of the `mixed_ic` shape (by a rough title match).

## Rounds

Tune2 = old tune + old holdout: 617 scored jobs, 81 individual-role "Manager" rows, 112 in the manager slice. r4's tune2 numbers come from its saved r4 runs (`runs/fa2-r4b/`), not a new run.

| round | change | hypothesis | indiv. "Manager" → `manager` | manager slice | level | category | subcat. primary |
|---|---|---|---|---|---|---|---|
| r4 | none (baseline) | — | 8.6% (7) | 96.4% | 95.0% | 96.4% | 94.1% |
| r4c-r1 | The management-tier rule keys on the word directly before "Manager". "Other title words never count." The individual-role list applies to that word. "'Product Manager, <area>' is not rank-first." | The job name right before "Manager" decides; a management-tier word elsewhere does not count; "Product Manager, <area>" is not rank-first. The rate drops to 0–3%. | 3.7% (3) | 96.4% | 95.5% | 96.6% | 93.9% |
| r4c-r2 | Adds one worked example: "an HR Project Manager is a project manager". Two other level sentences are reworded, same meaning, to stay at 600 words. | r1 still reads a tier word in front of a job name as the function (2 of 6 such tune2 titles). One example fixes them: rate ≤ 2.5%. | 3.7% (3) | 97.3% | 95.8% | 96.6% | 94.3% |

- **r1 worked on tune2.** It fixed 4 of r4's 7 misses: three "Product Manager, <area>" titles (one also has "Finance" in it) and one "Sourcing Manager, <area>".
- **r2's hypothesis failed.** The same 3 titles still came out `manager`. Its other gains are 1 to 3 jobs, within run-to-run noise.
- **r2 was picked as the best round.** It tied r1 on the individual-role rate and was higher on level, the manager slice and subcategory.
- Word counts for r5: shared 600 (cap 600). Only the level instructions changed. The category question and every sub-rubric are byte-identical to r4.

## What ships and why

- r5 does not pass every holdout2 threshold, so the first branch of the rule does not apply.
- The second branch: the rubric with the higher holdout2 level accuracy ships, if it fails no no-regression check.
- r5 has 80.0% against r4's 71.7%, and it passes all 8 no-regression checks. **r5 ships.**
- Both misses are real misses. r5 still answers `manager` for 11 of 38 individual-role "Manager" titles.

## What it means

- **The "rank-first" bug did not show on holdout2.** None of the 13 individual-role "Product / Program / Project Manager, <area>" rows came out `manager`, under either rubric.
- **The real problem is a management-tier word elsewhere in the title.** All 11 of r5's misses are `mixed_ic` titles. The word is "operations" in 6 and "people" in 4. Examples: "Platform Operations Program Manager", "Program Manager, Risk Operations", "Staff People Program Manager, Production".
- **r4's "any operations manager" wording seems to read as "operations anywhere".** r5 replaced that wording. It fixed 5 of r4's 16 misses and added none, but 11 remain.
- **Management-tier titles are safe.** Every `mixed_tier` manager ("Product Operations Manager", "Sales Operations Manager, Planning") stayed `manager` under both rubrics.
- **A next round would need new holdout data.** Holdout2 has now been seen.

## Deviations

- **Round rubrics carried `"version": "r5"` from the start.** Decider never sees the version, so labels do not change. It means the shipped file is byte-identical to the scored one (same hash, `6bb5cf2092`).
- **Round 2 was run although round 1 met both bars measurable on tune2.** EXPERIMENT.md's stop rule ("every threshold met on tune") would have stopped there. But r4 also met them on tune2 (8.6% ≤ 10%), and r4c required round 1 anyway, so I read r4c's "at most 2 rounds" as the stop rule. Round 2 targeted the 2 tune2 titles of the `mixed_ic` shape that still failed.
- **Round 2 made one change plus two rewordings.** The rewordings keep the meaning and free the words for the example.
- **The individual-role list matches plurals and "programme".** The doc lists "partnership" and "alliance". The metric also counts "Partnerships Manager", as r4's `slices.py` did. It changes one holdout2 row. Read literally, the rates are r4 40.5% (15 of 37) and r5 27.0% (10 of 37), still misses.
- **The review queue includes holdout2.** It now holds 10 holdout2 jobs, added after holdout2 was scored. This is how r4's queue used its holdout.
- **`--allow-quotes` was not needed.** The quote guard found no golden text in any round.

## Suspected wrong gold

The golden set is not edited. These look wrong under the labelling guide:

| job | split | gold | r5 | why |
|---|---|---|---|---|
| Senior Manager, Product Manager- Risk Management, Compliance and Ethics | tune | `senior` | `manager` | Rank-first "Senior Manager, <function>" is `manager` under the guide. The same title shape, "Senior Manager, Product Manager - Fraud Decisioning", has gold `manager`. A keyword search found no stated reports or IC wording in either posting. |
| Senior Manager, User Acquisition – Paid Social | tune | `senior` | `manager` | Carried from [RESULTS.md](RESULTS.md): rank-first title, but the posting says senior individual contributor. |

No holdout2 level gold looked wrong. Each of r5's 12 level errors there follows the guide. For example, "Technical Program Manager - Core Autonomy" asks for 3+ years (gold `mid`, r5 `senior`).

## Cost

- Decider: **$0.090** across 5 runs (budget $1). Two tune2 rounds ($0.039 each), holdout2 for r4 and r5 ($0.004 each), human seed for r5 ($0.003). Ledger: `runs/r4c-ledger.jsonl`. r4's tune2 and seed numbers reused its saved runs, at no cost.
- Claude: no labelling in this step. The holdout2 gold was labelled before the runs.

## Review queue

[`src/backend/api/eval/decider/review/r5-review.html`](../../../src/backend/api/eval/decider/review/r5-review.html) holds 50 jobs from r5's tune2 and holdout2 runs. It replaces `r4-review.*` and skips the 11 jobs already reviewed. Open it from the repo root with:

```bash
PYTHONPATH=. python -m src.backend.api.eval.decider_eval review-serve --page src/backend/api/eval/decider/review/r5-review.html --decisions src/backend/api/eval/decider/review/r3-decisions.jsonl
```

Then go to `http://127.0.0.1:8766/`. To turn picks into eval rows:

```bash
PYTHONPATH=. python -m src.backend.api.eval.decider_eval review-apply --queue src/backend/api/eval/decider/review/r5-review.queue.json --decisions src/backend/api/eval/decider/review/r3-decisions.jsonl --out src/backend/api/eval/decider/human-picks.jsonl
```
