# Decider experiment: results (2026-11-28)

Run as pre-registered in [EXPERIMENT.md](EXPERIMENT.md), unattended, overnight. The running log with every step is in `docs/local/decider-experiment/LOG.md` (not in git). The data is in `src/enricher/golden/decider/`.

## Outcome

4 of the 5 thresholds pass on holdout. Per-slug F1 misses: `data_engineering` scores 0.55 because Decider finds only 3 of its 8 holdout jobs. The no-regression check passes for the 17 old slugs. On the 57 human rows, category passes and level misses by one row.

| metric (holdout, 210 jobs) | result | threshold | |
|---|---|---|---|
| Category accuracy | 96.2% | ≥ 93% | pass |
| Level accuracy, filter-consistent | 92.4% | ≥ 88% | pass |
| Subcategory primary accuracy (175 jobs) | 92.6% | ≥ 80% | pass |
| Per-slug F1, slugs with ≥ 8 holdout jobs | min 0.55 (`data_engineering`) | ≥ 0.60 | **miss** |
| Category accuracy at confidence ≥ 0.9 (80% of jobs) | 100% | ≥ 97% | pass |

The other gated holdout slugs: `backend` 0.80, `full_stack` 0.78, `infrastructure_platform` 0.73, `program_project_mgmt` 0.93. `data_engineering` has precision 1.00 and recall 0.38. Four of the five misses are a missing *second* slug: Decider gets the primary right (`quantitative` ×3, `ai_engineering`) and leaves off the data pipeline work that Opus listed second. The fifth is a "Full Stack Engineer, Data Platform" where Decider kept only `full_stack`.

**No regressions**
- The 17 original software engineering slugs: Decider agrees with gold on the primary slug for 81.6% of holdout jobs, against 65.3% for prod's qwen labels on the same jobs (49 jobs; on tune, 88.0% against 79.3%). **Pass.**
- The 57 human-labelled rows in `golden/seed/golden.json`: category right on 52 (**pass**, bar 48), level right on 46 (**miss**, bar 47; Haiku scored 51 and 50). The level misses are "Senior Manager, …" and "FDE Lead" titles answered as senior instead of manager, and a few forward-deployed roles answered as mid instead of senior or the reverse.
- Against prod's qwen labels on the 160 holdout jobs prod has labelled: category 96.3% for Decider vs 94.4% for prod, level 93.1% vs 83.8%.

**Overfitting check:** the tune–holdout gap is 0.3 points on category, 1.3 on subcategory and 3.2 on level. None is above 5 points.

## What ran

- **Golden set:** 535 open prod jobs, 527 scored (8 flagged `fits_no_category`: technicians, warehouse staff, designers). Every README subcategory has at least 10 jobs, and every category at least 30. 22.8% had no category in prod, and 9.3% are deliberately hard boundary titles. It is split 60/40 into tune (322) and holdout (213) within each category and primary slug. 477 jobs came from the first stratified draw; 58 were added to fill slugs that came in under 10.
- **Labels:** Opus at low effort, by [LABELLING-GUIDE.md](../../../src/enricher/golden/decider/LABELLING-GUIDE.md) (the README definitions and the taxonomy level rules). Read-only agents, with jobs passed as data inside delimiters. Anthropic's safeguards stopped one chunk of 12 jobs, which were dropped.
- **Gold corrections:** one blind adjudication covered 13 rows the grader doubted. A judge saw each job and two unlabelled answers. Gold changed on 6 rows, 1.1% of the set against a 5% cap.
- **Call design:** one Decider call per job (`pplx-decider-v1.3`). It asks a category question, a level question and one subcategory question per category with subcategories, each with `none`. Only the chosen category's answer is kept. A second slug is added at p ≥ 0.25. The two-call design was never triggered: subcategory primary accuracy stayed above 80%.
- **Rounds:**

| round | change | tune: subcategory primary | tune: per-slug F1 min |
|---|---|---|---|
| r0 | first rubric | 92.7% | 0.31 (`ai_engineering`) |
| r1 | stop routing *away* from `ai_engineering` on an AI mention; code built on someone else's model is `ai_engineering`, often second to backend/frontend/full_stack | 93.9% | 0.67 (`infrastructure_platform`) |

  r1 met every threshold on tune, so the pre-registered stop rule ended the loop after one rubric round. `ai_engineering` F1 went from 0.31 to 0.82, and `infrastructure_platform` precision from 0.64 to 0.90.
- **Rubric:** [`src/enricher/decider/rubric.json`](../../../src/enricher/decider/rubric.json) (r1). It has 509 words shared, 368 for software engineering, 121 for hardware, 119 for business ops and 73 for growth. No golden title or company is quoted: `decider-run` refuses to run if one is.
- **Cost:** $0.067 of Decider in total, about 2,200 input tokens per call, which is about $0.045 per 1,000 jobs.

## What it means

- Decider is better than prod's labels on every facet measured here: category, level and the 17 old slugs.
- The one measured weakness is second slugs. Decider puts most of its probability on one option, so a real second deliverable often lands under the 0.25 bar; `data_engineering` shows it most. The grader's "give a clear second deliverable real weight" change targets exactly this, and is the obvious next round.
- The level misses on the human rows point at one rule. "Senior Manager, X", "Senior Director" and "Lead" with reports should be checked for management before the seniority word. The grader proposed this and it was not applied, because the stop rule fired first.
- Data scientist is the weakest holdout category: 8 of 12 right, with 4 answered as software engineering on the applied/ML scientist line.

## Review queue

[`src/enricher/golden/decider/review/r1-review.html`](../../../src/enricher/golden/decider/review/r1-review.html) holds 50 jobs, spread across all 6 categories. They are the jobs where Opus and Decider disagree, plus low-confidence answers. Open it with:

```bash
cd src/enricher && uv run python -m job_enricher.cli decider-review-serve --page golden/decider/review/r1-review.html --decisions golden/decider/review/r1-decisions.jsonl
```

and go to `http://127.0.0.1:8766/`. The [decider-review skill](../../../src/enricher/.claude/skills/decider-review/SKILL.md) reads your picks back and reruns the whole loop when a slug or category changes.
