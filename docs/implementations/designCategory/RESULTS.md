# Decider experiment 3: the design category, results (2026-12-02)

Run as pre-registered in [EXPERIMENT.md](EXPERIMENT.md). Rubric r6 (`src/backend/api/data/decider_rubric.json`) adds the `design` category option and a `design` sub-rubric to r5. Round 0 met every threshold on tune, so the stop rule ended the loop there and holdout was scored once.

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
| Category accuracy | 96.3% | 97.4% | ≥ 93% |
| Level, filter-consistent | 93.9% | 93.9% | ≥ 88% |
| Subcategory primary | 93.1% | 93.2% | ≥ 80% |
| Category at confidence ≥ 0.9 | 100% | 100% | ≥ 97% |

- The only slug under 0.60 is `data_engineering` (0.55), which was already under it in the baseline.
- Per-slug drops of one job each on tune or holdout (`brand_content_comms`, `mechanical`, `growth_engineering`, `quantitative`) stay above 0.60.
- The manager-level slices and the finance split's third holdout score the same as the baseline.
- The 57 human rows: category 52, level 48. Both pass (bars 48 and 47).

## Golden set changes

- 49 open prod jobs added, sampled read-only: product and UX designers, UX researchers, and hard cases (hardware design engineers, brand designers, design operations).
- 4 existing rows re-labelled under the new definitions (11 field changes), logged in `src/backend/api/eval/decider/definition-change-2026-12-02.json`.
- Opus at low effort labelled everything, read-only, never shown Decider output.
- `design` now has 40 scored jobs: `product_design` 24, `ux_research` 17. Tune 24, holdout 16.
- The guide now says how to tell design engineers apart: one who ships production UI code is software engineering, and a "Product Design Engineer" at a company that makes physical products is hardware engineering (mechanical).

## Cost

$0.05 of Decider for the whole experiment.

## Shipping

- r6 is now the eval baseline (`src/backend/api/eval/decider/baseline/`).
- The user chose to re-label every open job: `pplx-decider-v1.3+r5.` is added to `RELABEL_STALE_DECIDER_PREFIXES`. After deploy, the relabel tier moves the ~45,150 open jobs from r5 to r6 with the task's spare capacity, about 200 a minute (about 4 hours), for about $3. Old labels stay visible until each row is replaced.
