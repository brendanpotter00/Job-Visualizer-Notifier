# Decision model for the enricher

Use a decision model, instead of qwen, to label each job's category, level and subcategory.

Source: [A practical guide to choosing decision models](https://www.raindrop.ai/blog/choosing-decision-models/) (Raindrop, Nov 18 2026).

## Decisions (2026-11-27)

- **We're switching to Decider.** The new subcategory list ([../expandingSubcategories/README.md](../expandingSubcategories/README.md)) is written for Decider only, not qwen.
- **The switch fixes categories and levels too.** That covers the misses listed below and the wrong-category jobs in the subcategory README.
- **Accuracy comes from a review app and a JSONL eval set built from your picks,** not from `golden.json`, since most of its labels are qwen's own drafts.
- **Only unlabelled jobs get labelled.**
- **No tags.** The enricher only classifies.
- **Start with one call per job, and switch to two if the review loop shows bad results.** Two calls would ask the category first, then a subcategory from only that category's list.
- The order of the work is in [../expandingSubcategories/subcategories-todo.html](../expandingSubcategories/subcategories-todo.html).

| | Decider (Perplexity) | Jev (TypeSafe) | GLiDE (Fastino) |
|---|---|---|---|
| Raindrop accuracy, overall | 91.4% | 88.8% | 94.9% |
| Raindrop accuracy, categorization questions | 96% | 97% | 97% |
| Price per 1M input tokens | $0.02 | $0.042 | $0.04 |
| Job text billed | once per request | once per request (inferred) | once per question |
| Per month, 34 subcategories | $0.63–1.03 | $1.57–2.40 | $2.02–4.40 |
| Per month, up to 2 subcategories per job | $0.63–1.03 | $1.57–2.40 | $14.47–43.00 |
| Backfill of ~24k jobs, 34 subcategories | $0.81–1.31 | $2.00–3.06 | $2.58–5.61 |
| Run it yourself | Yes, open source, with an official Mac app | No, API only | Unofficial Mac builds only |

Prices were checked on 2026-11-26 against [Perplexity](https://docs.perplexity.ai/docs/getting-started/pricing.md), [TypeSafe](https://docs.typesafe.ai/models) and [Fastino](https://docs.fastino.ai/pricing.md).

Assumptions:
- 6 categories, 7 levels and 34 subcategories (double today's 17), with no tags.
- 629 new jobs a day.
- 470–1,550 tokens of job text per job.
- One-line option descriptions.

## Decider test (2026-11-26)

Model `pplx-decider-v1.3`. Each job gets one request with three choice questions: category, level and subcategory. The tuned request is in [decider-request-v6.json](decider-request-v6.json). Subcategory rules:
- The top option is the primary subcategory, and "none" means no subcategory.
- The second option is added when its probability is at least 0.25.
- `full_stack` is never combined with `frontend` or `backend`.

**Holdout: 150 fresh prod jobs, never used for tuning.** Agreements count as correct. Where prod, v2 (first prompt) and v6 (tuned) differ, a blind Claude judge picked the right answer using the taxonomy rubric.

| | Prod labels today (qwen) | Decider v2 | Decider v6 |
|---|---|---|---|
| Category | 94.7% | 96.0% | **97.3%** |
| Level | 93.3% | 94.7% | **94.7%** |
| Subcategory (n=28) | 82.1% | not asked | **100%** |

The gold set has 285 jobs, but only 21 are human-labelled. The other 264 are qwen's own drafts. On the 21 human-labelled jobs, v6 got category 81.0% and level 85.7%; v2 got 76.2% and 61.9%.

- **Confidence:** 78% of jobs come back with a category confidence of 0.9 or higher, and those match prod 98% of the time.
- **Cost:** about $0.054 per 1,000 jobs, so about $1 a month and about $1.30 for the backfill. The whole test cost about $0.17.

Known v6 misses:
- "Senior Staff" comes back as senior, because the "two levels listed, take the lower" rule catches it. It should be senior_plus.
- Security analyst and strategist titles with no description go to software_engineering.
- "Director" sales titles come back as manager.

Caveats:
- Small samples.
- The judges are Claude subagents, not people.
- 43 of 150 holdout jobs had no description, only a title.
