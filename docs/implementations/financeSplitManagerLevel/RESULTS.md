# Decider experiment 2: results (2026-11-29)

Run as pre-registered in [EXPERIMENT.md](EXPERIMENT.md). The winner is rubric **r4** (`r4.7b443f0f8b`), now in `src/backend/api/data/decider_rubric.json`. Run files are in `src/backend/api/eval/decider/runs/fa2-*/` (gitignored).

## Outcome

3 of the 4 thresholds pass on holdout. The individual-role "Manager" bar misses: 3 of 19 such rows came out `manager`. Every no-regression check passes.

**Thresholds (holdout, 245 jobs)**

| metric | round 0 (r3) | r4 | bar | |
|---|---|---|---|---|
| `finance` per-slug F1 (13 jobs) | 0.00 | 0.93 | ≥ 0.70 | pass |
| `accounting` per-slug F1 (13 jobs) | 0.00 | 0.92 | ≥ 0.70 | pass |
| Level accuracy, manager slice (42 jobs) | 71.4% | 92.9% | ≥ 85% | pass |
| Individual-role "Manager" answered `manager` (19 jobs) | 5.3% (1) | 15.8% (3) | ≤ 10% | **miss** |

**No regressions (holdout, r4 against round 0)**

| check | round 0 | r4 | bar | |
|---|---|---|---|---|
| Category accuracy | 96.7% | 96.7% | drop ≤ 1 pt, ≥ 93% | pass |
| Level accuracy, filter-consistent | 89.8% | 92.2% | drop ≤ 1 pt, ≥ 88% | pass |
| Subcategory primary accuracy | 80.9% | 92.7% | drop ≤ 1 pt, ≥ 80% | pass |
| Category accuracy at confidence ≥ 0.9 | 100% | 100% (81% of jobs) | ≥ 97% | pass |
| Other slugs with ≥ 8 holdout jobs, lowest F1 | 0.70 | 0.73 (`infrastructure_platform`) | ≥ 0.60 | pass |
| `data_engineering` F1 (exempt) | 0.55 | 0.55 | — | unchanged |
| 57 human rows: category | 51 | 53 | ≥ 48 | pass |
| 57 human rows: level | 48 | 48 | ≥ 47 | pass |

**Overfitting check.** Three threshold metrics have a tune–holdout gap above 5 points, so they are reported as overfitting. The holdout groups are small: one row moves accounting F1 by about 4 points, the manager slice by 2.4 and the individual-role rate by 5.3.

| metric | tune | holdout | gap |
|---|---|---|---|
| `finance` F1 | 0.98 | 0.93 | 4.7 |
| `accounting` F1 | 1.00 | 0.92 | **8.3** |
| Manager slice level | 98.6% | 92.9% | **5.7** |
| Individual-role "Manager" answered `manager` | 0.0% | 15.8% | **15.8** |

## Rounds

Tune has 372 scored jobs: 70 in the manager slice, 33 individual-role "Manager" rows, 20 `finance` and 20 `accounting`.

| round | change | hypothesis | `finance` F1 | `accounting` F1 | manager slice | indiv. "Manager" → `manager` | level | subcat. primary |
|---|---|---|---|---|---|---|---|---|
| r0 | r3 unchanged | baseline | 0.00 | 0.00 | 77.1% | 0% | 93.3% | 81.6% |
| r4a | `finance_accounting` becomes `finance` and `accounting`, worded as in the labelling guide | both slugs reach F1 ≥ 0.70; corporate development stops going to `none`; level unchanged | 1.00 | 1.00 | 75.7% | 0% | 92.7% | 94.4% |
| r4b | level question: management-tier "(Senior) <function> Manager" is `manager` with no stated reports; individual roles stay judged by seniority. Old level wording tightened to fit 600 words | manager slice reaches ≥ 85% and the individual-role rate stays ≤ 10% | 0.98 | 1.00 | 98.6% | 0% | 96.8% | 95.1% |

r4b met every threshold on tune, so the stop rule ended the loop after 2 rounds. Tune category stayed between 96.2% and 96.5%.

Word counts for r4: shared 600 (cap 600), business ops 178 (cap 400). The category question and the other sub-rubrics are byte-identical to r3.

## What it means

- **The split works.** `finance` and `accounting` go from 0 to above 0.90 on holdout. The misses are close calls: an order-to-cash "Financial Analyst" (gold `accounting`, read from the body), a Head of Finance missing `accounting` as its second slug, and a pricing-strategy lead tagged `finance`.
- **Your bug is fixed.** Holdout errors that put a manager at a lower level went from 11 to 0. "Accounting Manager", "Treasury Manager", "Business Operations Manager" and "Site Operations Manager" now come out `manager`.
- **The new rule overreaches.** Errors the other way ("→ manager") went from 5 to 10 on holdout. Decider treats a management-tier word anywhere in the title as the function:
  - "Senior People Project Manager" → `manager` ("people").
  - "Partner and Vendor Safety Audit … Program Manager" → `manager` ("audit").
  - "Sr. Product Manager - Finance Product" → `manager` ("finance").
  - "Product Manager, Payment Methods, EMEA" → `manager` (read as rank-first "Manager, <area>").
- **Tune had only one such mixed title** ("Partnerships Manager, Accounting Channel", answered correctly), so the stop rule ended the loop before the problem showed.
- **Likely next round (not run, needs its own pre-registration):** say that the job name directly before "Manager" decides. A management-tier word elsewhere in the title does not count. "Product Manager, <area>" is not rank-first.

## Deviations

- **`--allow-quotes` on every run.** The quote guard flags the word "factory", because a new top-up job's company is named Factory. The word is in r3's hardware sub-rubric ("factory automation"), which had to stay byte-identical. No rubric had any other hit. The committed test `test_committed_rubric_is_under_its_word_caps_and_quotes_no_golden_text` fails for the same reason; it already failed on r3 once the top-up landed.
- **`tools/slices.py` was written after the pre-registration commit**, but before any run. It defines the manager slice and the individual-role list. The miss does not depend on that list: counting every manager-slice row whose gold is not `manager`, r4 is 3 of 24 (12.5%), still over the bar.
- **The shared word cap was not raised.** r4 is exactly 600 words.
- **The review queue skips the 11 jobs you already reviewed for r3.** `review-build` got `--decisions review/r3-decisions.jsonl`. Without it, 10 of the 50 jobs would have been repeats.

## Suspected wrong gold

The golden set is not edited. Each of these looks wrong under the labelling guide:

| job | split | gold | Decider r4 | why |
|---|---|---|---|---|
| 3P Revenue Accounting & Reporting | holdout | `senior_plus` | `manager` | The posting names the role "Senior Manager, 3P Revenue Accounting & Reporting": rank-first, and accounting. |
| Lead Power Systems Engineer | holdout | `senior` | `manager` | The posting says the role will "lead a team of engineers". |
| Staff Machine Learning Engineer, YouTube Live Discovery | tune | `senior_plus` | `manager` | The posting says it leads a team of engineers. Borderline: this may be tech-lead wording. |
| Creative Director, Brand (Copy) | holdout | `senior_plus` | `manager` | The guide counts Director as `manager`; only sales Directors are exempt. Borderline. |
| Senior Manager, User Acquisition – Paid Social vs Senior Manager, Developer Solutions | tune | `senior` vs `manager` | `manager` for both | Both postings say "senior individual contributor", but the gold differs. One of the two is wrong. The guide does not say whether a stated IC role beats a rank-first title. |

## Cost

- Decider: **$0.108** in total across 7 runs (budget $2). The ledger is `runs/fa2-ledger.jsonl`.
- Claude: no labelling in this step. The gold was labelled before the runs.

## Review queue

> **Replaced (2026-11-29):** round r4c shipped r5, and `r4-review.*` gave way to `r5-review.*`. See [RESULTS-r4c.md](RESULTS-r4c.md#review-queue). The commands below are r4's.

[`src/backend/api/eval/decider/review/r4-review.html`](../../../src/backend/api/eval/decider/review/r4-review.html) holds 50 jobs from r4's tune and holdout runs, 8 or 9 per category. They are the jobs where Opus and Decider disagree, plus Decider's low-confidence answers. Open it from the repo root with:

```bash
PYTHONPATH=. python -m src.backend.api.eval.decider_eval review-serve --page src/backend/api/eval/decider/review/r4-review.html --decisions src/backend/api/eval/decider/review/r3-decisions.jsonl
```

Then go to `http://127.0.0.1:8766/`. Your picks are added to the r3 decisions file, and the old picks stay. To turn them into eval rows:

```bash
PYTHONPATH=. python -m src.backend.api.eval.decider_eval review-apply --queue src/backend/api/eval/decider/review/r4-review.queue.json --decisions src/backend/api/eval/decider/review/r3-decisions.jsonl --out src/backend/api/eval/decider/human-picks.jsonl
```
