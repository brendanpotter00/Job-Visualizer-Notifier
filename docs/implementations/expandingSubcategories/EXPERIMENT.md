# Decider experiment: pre-registration

Fixed on 2026-11-27, before any run, and approved by the user. The orchestrator can't change anything in this file. If a rule turns out to be unworkable, it stops that part and records why in the log instead of editing here.

## Goal

One Decider call per job labels the category, the level, and 0 to 2 subcategories, using every category's list in [README.md](README.md). It has to do this at least as well as today's labels, without overfitting.

## Golden set

- **About 450 open prod jobs**, read-only from prod Postgres.
- **Stratified:**
  - every subcategory in README.md gets at least 10 jobs, or all of them if prod has fewer;
  - every category gets at least 30;
  - about 25% come from jobs with no category today;
  - about 10% are deliberately hard, with titles near a slug or category boundary.
- **Labelled by Opus at low effort:** category, level, 0 to 2 subcategories (or none), and a 2-sentence why. The labeller sees the README definitions and the taxonomy level rules, and never sees Decider output.
- **Stored as JSONL**, one job per line, with prod's current labels kept alongside for the regression check.
- **Split 60/40 into tune and holdout**, stratified by category. Holdout is scored only twice: at the baseline (round 0) and at the end.
- **Regression set:** the 57 human-labelled rows in `src/enricher/golden/seed/golden.json`.

## Hypothesis

Scored on holdout against the Opus gold labels:

| Metric | Threshold |
|---|---|
| Category accuracy | ≥ 93% |
| Level accuracy, filter-consistent as the enricher's eval scores it | ≥ 88% |
| Subcategory primary accuracy, over jobs whose gold has a subcategory and whose predicted category is right | ≥ 80% |
| Per-slug F1, for every slug with at least 8 holdout jobs | ≥ 0.60 |
| Category accuracy on jobs with category confidence ≥ 0.9 | ≥ 97% |

## No regressions

- **The 17 existing software engineering slugs:** Decider's overall agreement with gold is at least prod qwen's agreement on the same golden jobs, using the `enrichment_subcategories` already in prod.
- **The 57 human-labelled golden.json rows:** category right on at least 48 of 57, and level on at least 47 of 57. Haiku scored 51 and 50 on 2026-11-27.

## Design under test

- **Round 0 is one Decider call per job.** It asks a category question, a level question, and one subcategory question per category that has subcategories, each with a "none" option. Only the subcategory answer for the category the call picked is kept.
- **A second subcategory is added when its probability is at least 0.25**, as in the v6 test. `full_stack` is never paired with `frontend` or `backend`.
- **Rubrics:** one short shared rubric for category and level, plus one sub-rubric per category that has subcategories.

## Two-call rule

- **Trigger:** two calls are tried only if subcategory primary accuracy on tune is still below 80% after 4 rubric rounds. The first call asks category and level; the second asks only that category's subcategory question.
- **Adoption:** two calls are adopted only if a two-call run on tune beats the best one-call run by at least 3 points of subcategory primary accuracy, while losing no more than 1 point of category accuracy.
- Rubric tuning continues under whichever design is adopted.

## Loop

Each round:
1. Change the rubric(s), with one logged hypothesis: "this change should fix X".
2. Run Decider on tune and score it.
3. Opus grades the errors.
4. Plan the next change.

## Stop

Stop at the first of:
- every threshold is met on tune;
- 3 rounds in a row each improve tune subcategory primary accuracy by less than 1 point;
- 10 rounds;
- a budget cap.

Then score holdout once and record every threshold above as a pass or a miss. A miss is reported as a miss. A tune–holdout gap of more than 3 points on category or subcategory is reported too.

## Anti-overfitting

- **No golden job, title or company is quoted in a rubric.** Examples in a rubric are generic, or drawn from prod jobs outside the golden set.
- **Rubrics stay short:** each sub-rubric under about 400 words, and the shared rubric under about 600.
- **A tune–holdout gap above 5 points** on any headline metric is reported as overfitting.
- **Gold can only be corrected through blind adjudication.** An Opus judge sees the job and two unlabelled answers, without knowing which one is gold. Every change is logged, and at most 5% of gold may change in total.

## Budget

- **Decider spend:** at most $10 in total.
- **Weekly Claude usage (all models):** a hard stop at 80%.
- **5-hour window:** when it passes about 90%, finish the current step, save state to the log, and resume after the reset.

## Outputs

- The golden set JSONL, the rubrics, per-round results (a summary JSON plus an errors JSONL), and a final report.
- A review queue of at most 50 jobs, built by the reusable review skill.
- A running log in `docs/local/decider-experiment/LOG.md`, which is not in git.
