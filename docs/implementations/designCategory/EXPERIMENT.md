# Decider experiment 3: the design category

Written on 2026-12-02, before any Decider run. The thresholds and rules below are fixed for this experiment.

## Why

About 220 designer jobs were spread over 5 categories, and the golden set flagged its product designers as fitting no category. The user asked for a design category with UI designers and UX researchers under it, wired end to end.

## User decisions (2026-12-02)

| question | decision |
|---|---|
| Category or subcategory? | A **7th top-level category, `design`**, with subcategories. |
| Subcategories | **`product_design`** (product, UI, UX, interaction and visual product designers; "UI Designer" and "Product Designer" are the same slug) and **`ux_research`** (user and UX researchers, qualitative or quantitative). |
| Design engineers | **Stay `software_engineering` + `frontend`.** The user suggested putting "product design engineers" under design and invited pushback; they ship production UI code, and the repo's key rule is that production code is software engineering. |
| Brand and marketing designers | **Stay `growth` + `brand_content_comms`**, as the 2026-11-27 list decided. |
| Scope | **End to end**: the backend category and subcategory seed, the writer, the frontend filters, the Decider rubric and the golden set. |

## Golden set changes

- Sample open prod jobs (read-only) until `design` has at least 30 scored jobs and each design slug at least 10, or all prod has.
- Re-label, by the updated [LABELLING-GUIDE.md](../../../src/backend/api/eval/decider/LABELLING-GUIDE.md), every golden row whose title or gold points at design: the `fits_no_category` designers and the UX researchers. Opus at low effort, read-only, never shown Decider output.
- These are definition changes, logged in `src/backend/api/eval/decider/definition-change-2026-12-02.json`. They don't count against the 5% adjudication cap.
- New rows are split 60/40 tune/holdout within each slug.

## Design under test

The current rubric (r5) plus a `design` category option and a `design` sub-rubric (`product_design`, `ux_research`, `none`). One call per job, as before. The shared rubric must stay at or under 600 words and each sub-rubric at or under 400.

## Thresholds (holdout)

| metric | threshold |
|---|---|
| `design` category F1 | ≥ 0.80 |
| `product_design` per-slug F1 | ≥ 0.70 |
| `ux_research` per-slug F1 | ≥ 0.70 |

## No regressions

Against the r5 baseline, on holdout:
- the first experiment's thresholds still pass: category ≥ 93%, level ≥ 88%, subcategory primary ≥ 80%, category at confidence ≥ 0.9 ≥ 97%;
- no other slug with ≥ 8 holdout jobs drops below per-slug F1 0.60, except slugs already under it in the baseline.

On the 57 human rows: category ≥ 48 and level ≥ 47.

## Loop and stop

Each round makes one rubric change with one logged hypothesis, runs tune and scores it. Stop at the first of:
- every threshold met on tune;
- 2 rounds in a row that move none of the 3 threshold metrics by at least 1 point;
- 6 rounds;
- the budget.

Then score holdout once. A miss is reported as a miss. A tune–holdout gap above 5 points on a threshold metric is reported as overfitting.

## Anti-overfitting

No golden job title or company in the rubric; the rubric word caps hold; gold changes only through blind adjudication (5% cap) beyond the logged definition changes.

## Budget

Decider at most $5. Weekly Claude usage stops at 80%.
