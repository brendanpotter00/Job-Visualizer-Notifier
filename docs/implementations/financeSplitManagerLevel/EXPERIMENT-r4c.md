# Decider experiment 2b: the manager rule on mixed titles

Pre-registered on 2026-11-29, after [RESULTS.md](RESULTS.md) and before any r4c run. Same method as [EXPERIMENT.md](EXPERIMENT.md). Nothing here changes once runs start.

## Why

r4 fixed managers labelled too low (holdout 11 → 0 errors) but missed one bar: 3 of 19 individual-role "Manager" titles came out `manager` (bar 10%). Decider treats a management-tier word anywhere in the title as the function ("Senior People Project Manager", "Sr. Product Manager - Finance Product"), and reads "Product Manager, <area>" as rank-first.

The user chose (2026-11-29) to run one more round before the PR.

## Data

- **The old holdout has been seen**, so it joins tuning. **tune2** = all 625 current golden rows (old tune + old holdout).
- **holdout2** = 60 fresh open prod jobs, never seen by any round, labelled by Opus at low effort with the unchanged labelling guide:
  - `mixed_ic` 25: an individual-role job name directly before "Manager" plus a management-tier word elsewhere ("People Program Manager");
  - `pm_comma` 15: "Product / Program / Project Manager, <area>";
  - `mixed_tier` 20: a management-tier word directly before "Manager" plus an individual-role word elsewhere ("Product Operations Manager").
- All 60 are holdout2. None is used to tune.

## Design under test

- Start from r4 (`r4.7b443f0f8b`). Only the shared level question may change.
- At most 2 rounds on tune2, one change and one written hypothesis per round. The hypothesis to test first: "the job name right before 'Manager' decides; a management-tier word elsewhere in the title does not count; 'Product Manager, <area>' is not rank-first".
- Word caps stay: shared 600 (r4 is at 600), so new wording replaces old wording.

## Thresholds (holdout2, scored once at the end)

Both r4 and the r4c winner are scored on holdout2. r4 was frozen before holdout2 existed, so its score is fair.

| metric | threshold |
|---|---|
| Individual-role "Manager" titles answered `manager` (gold not `manager`; the job name directly before "Manager" is product, program, project, delivery, account, success, client, relationship, partner, partnership, alliance, sourcing, commodity, supply, vendor, category, marketing, campaign, community, content, brand, lifecycle or engagement; any category) | ≤ 10% |
| Level accuracy, filter-consistent | ≥ 85% |
| `mixed_tier` rows with gold `manager` answered `manager` | ≥ 85% |

## No regressions (tune2, r4c against r4)

- Category, level and subcategory primary accuracy each drop by at most 1 point.
- `finance` and `accounting` F1 stay ≥ 0.70; manager-slice level accuracy stays ≥ 85%.
- 57 human rows: category ≥ 48, level ≥ 47.

## Decision rule

- r4c ships if it passes every holdout2 threshold and every no-regression check.
- Otherwise the rubric with the higher holdout2 level accuracy ships, as long as it fails no no-regression check. Every miss is reported as a miss.

## Budget

Decider at most $1. Claude: the 60 holdout2 gold labels only.

## Outputs

- `golden.jsonl` gains the 60 rows with `split: holdout2`. The eval gets two split choices: `tune2` (tune + holdout) and `holdout2`; `all` keeps meaning every row.
- `tools/slices.py` gains the two holdout2 metrics above, defined exactly as written here, before any r4c run.
- `RESULTS-r4c.md` beside this file, and the shipped rubric in `api/data/decider_rubric.json` with new baselines.
