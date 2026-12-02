# Decider experiment 3: the design category, results (2026-12-02)

Run as pre-registered in [EXPERIMENT.md](EXPERIMENT.md). Rubric r6 (`src/backend/api/data/decider_rubric.json`) adds the `design` category option and a `design` sub-rubric to r5. Round 0 met every threshold on tune, so the stop rule ended the loop there and holdout was scored once.

One correction came after that, outside the loop (see [Round 1](#round-1-the-tpm-line-restored)). Round 0 fit the 600-word cap by cutting "Program, project and TPM roles are business_ops." from the category instructions. That cut lowered category confidence for TPMs and product and marketing operations managers. Accuracy held, but fewer jobs reached confidence 0.9, the email digest's bar. Round 1 put the line back and found the words elsewhere. Every number below is round 1's, and it is the shipped r6 (`r6.f6e6acdfed`).

## Thresholds (holdout, 264 scored jobs)

| metric | holdout | threshold | |
|---|---|---|---|
| `design` category F1 | 0.94 (16 of 16 found, 2 false positives) | ≥ 0.80 | pass |
| `product_design` per-slug F1 | 0.86 (10 jobs) | ≥ 0.70 | pass |
| `ux_research` per-slug F1 | 1.00 (7 jobs) | ≥ 0.70 | pass |

On tune: design 24 of 24 found with 1 false positive, `product_design` 0.96, `ux_research` 0.95.

**Overfitting flag (reported as the pre-registration requires):** `product_design` F1 drops 10.6 points from tune to holdout, past the 5-point line. With 10 holdout jobs, one wrong answer moves F1 about 5 points, so most of it is sample size. The three holdout misses: a marketing "Web Designer" (gold growth) and a hardware "Product Design Engineer" with no description (gold hardware, mechanical) answered as design; and a design researcher whose second slug, `product_design`, Decider left off.

## No regressions

| holdout | r5 baseline | r6 | bar |
|---|---|---|---|
| Category accuracy | 96.3% | 97.7% | ≥ 93% |
| Level, filter-consistent | 93.9% | 93.9% | ≥ 88% |
| Subcategory primary | 93.1% | 92.8% | ≥ 80% |
| Category at confidence ≥ 0.9 | 100% | 100% | ≥ 97% |

- The only slug under 0.60 is `data_engineering` (0.55), which was already under it in the baseline.
- Per-slug drops of one or two jobs on tune or holdout (`ai_engineering`, `brand_content_comms`, `legal_compliance`, `mechanical`, `finance`, `growth_engineering`, `performance_lifecycle`, `quantitative`) all stay above 0.60.
- The manager-level slices match the baseline; they changed only where the new rows added jobs.
- The third holdout (holdout2, 60 jobs) changes by one job. "Marketing Strategy and Operations Manager" (gold growth) was a near-tie in both rounds (0.44 vs 0.46) and now lands on business_ops: category 98.3% → 96.7%.
- The 57 human rows: category 54, level 48. Both pass (bars 48 and 47).

## Confidence coverage (the email digest's bar)

The share of jobs whose category confidence is at least 0.9. The email digest lists only those (`EMAIL_DIGEST_MIN_CONFIDENCE`). The tune and holdout splits gained rows, so their r5 column is over fewer jobs; holdout2 is unchanged.

| split | r5 | r6 round 0 | r6 shipped |
|---|---|---|---|
| tune | 82.3% (306) | 80.7% (327 of 405) | 81.0% (328 of 405) |
| holdout | 81.2% (199) | 79.2% (209 of 264) | 80.7% (213 of 264) |
| holdout2 | 85.0% (51 of 60) | 73.3% (44 of 60) | 83.3% (50 of 60) |

## Round 1: the TPM line restored

- **Hypothesis:** round 0's lower coverage came from cutting "Program, project and TPM roles are business_ops." Of round 0's 16 holdout2 jobs under 0.9, 12 were business_ops: TPMs and product operations managers, with the runner-up mostly product_manager.
- **Change:** put the sentence back. To stay at 600 words, "the title or the company's industry" became "the title or industry", and the `design` option became "Product, UI, UX and interaction designers and UX researchers who don't ship production code. Not brand or marketing designers."
- **Result:** holdout2 coverage 73.3% → 83.3%; the design thresholds, the design F1s and the tune numbers stayed the same. One holdout job improved ("Associate Director, Production (Missiles)" now answers business_ops, its gold), and the holdout2 near-tie above went the other way.
- **Caveat:** this round was made after holdout had been scored, because a review flagged the coverage drop. It changed no design answer on any split, so the design thresholds were not tuned on holdout.

## Golden set changes

- 49 open prod jobs added, sampled read-only: product and UX designers, UX researchers, and hard cases (hardware design engineers, brand designers, design operations).
- 4 existing rows re-labelled under the new definitions (11 field changes), logged in `src/backend/api/eval/decider/definition-change-2026-12-02.json`.
- Opus at low effort labelled everything, read-only, never shown Decider output.
- `design` now has 40 scored jobs: `product_design` 24, `ux_research` 17. Tune 24, holdout 16.
- The guide now says how to tell design engineers apart: one who ships production UI code is software engineering, and a "Product Design Engineer" at a company that makes physical products is hardware engineering (mechanical).

## Cost

$0.10 of Decider for the whole experiment: $0.05 for round 0 and $0.05 for round 1.

## Shipping

- r6 is now the eval baseline (`src/backend/api/eval/decider/baseline/`).
- The user chose to re-label every open job: `pplx-decider-v1.3+r5.` is added to `RELABEL_STALE_DECIDER_PREFIXES`. After deploy, the relabel tier moves the ~45,150 open jobs from r5 to r6 with the task's spare capacity, about 200 a minute (about 4 hours), for about $3. Old labels stay visible until each row is replaced.
