# Enrichment — frontend + admin monitoring

> **Keyword tags (`job_tags`) were removed from the product on 2026-12-25, on purpose.**
> Where this document mentions them it describes the past. Don't bring them back or
> tune them: see "Keyword tags" in `src/backend/AGENTS.md`.

> **Status update:** both follow-up surfaces are now BUILT in
> this PR — the facet frontend (Category/Level dropdowns on the Recent + Trend
> pages, tag chips on job cards, `GET /api/jobs/facets`) and the admin
> dashboard (`/admin/enrichment`: verdict banner, backlog funnel, tick EKG +
> charts via the new metrics push, eval scorecard, needs-human queue with
> human corrections + re-enrich). This document remains the design record; the
> per-section notes below flag what shipped and what changed.

> **2026-11 update:** the laptop-side enricher (`src/enricher/`) and the
> `/api/internal/enrichment/*` endpoints it called are gone.
> Labelling now runs in the backend task `src/backend/api/tasks/enrich_pending.py`
> (Perplexity Decider), which records its ticks in the same `enrichment_ticks`
> table; `ENRICHMENT_USE_EXTERNAL` no longer exists.
>
> **Later 2026-11 update:** the admin page was rebuilt to do two things only: count
> the OPEN jobs the current model has labelled, per category
> (`GET /api/admin/enrichment/summary`), and page through its labels scored below
> 0.7 with Correct and Re-label (`GET /api/admin/enrichment/low-confidence`). The
> verdict banner, funnel, tick charts, scorecard, needs-human queue, recent table,
> Confirm action and their endpoints (`health`, `needs-human`, `ticks`, `recent`,
> `confirm`) are gone. Later still,
> `low-confidence` gave way to `GET /api/admin/enrichment/jobs`: every labelled job,
> drillable to a subcategory, with a below-0.7 switch and three sorts.
>
> **2026-11-30 update:** Decider rubric r5 splits Business Ops' `finance_accounting`
> into `finance` and `accounting` (40 subcategories). Migration `0b546c556b05` clears
> the subcategories of jobs that held the old slug; category and level stay. The
> relabel tier in `enrich_pending` now also relabels every OPEN job on rubric r3,
> those cleared jobs first. Jobs the old container labels `finance_accounting` during
> the deploy (it keeps running until cutover) also go first. Which old rubrics count
> as stale is a hand-kept list,
> `enrichment_claim.RELABEL_STALE_DECIDER_PREFIXES`, so a rubric edit never starts a
> paid relabel by itself. See `docs/implementations/financeSplitManagerLevel/`.

---

## 1. What the backend already exposes (build against this)

### Read / filter (public jobs API — behind the existing internal-key proxy)
`GET /api/jobs` now returns four extra fields on every `JobListingResponse`
(camelCase): `category`, `level`, `tags: string[]`, `enrichmentStatus`. They are
`null` / `[]` until a job is enriched, so nothing changes visually until data lands.

New query params:
- `GET /api/jobs?category=software_engineering`
- `GET /api/jobs?level=entry` — **note the hierarchy: `entry` also returns `new_grad`
  jobs; `new_grad` returns only new-grad jobs.** This is the load-bearing contract.

The category enum is `software_engineering | hardware_engineer | product_manager |
project_manager | data_scientist | growth | business_ops`. The level enum is `intern | new_grad | entry | mid |
senior | senior_plus | manager`, seeded (with labels + ordering + the `new_grad→entry`
parent) in `job_levels` / `job_categories` so a dropdown can be **driven from data**.
`intern` is standalone (no parent) — an internship is its own filter and does not
surface under `entry`/`new_grad`.

---

## 2. Frontend (React dropdowns) — SHIPPED

Implemented as specified below, with one delta: the Job model gained a separate
`enrichmentTags` field (backend `tags`) because `Job.tags` was already occupied
by ATS-derived tags feeding free-text search. Dropdown options are data-driven
via `GET /api/jobs/facets` (with seed-mirroring fallbacks in
`constants/enrichment.ts`), and the client-side level expansion is derivable
from the facets' `parentSlug` (`buildLevelExpansion`).

1. **Types** (`src/frontend/src/types/index.ts`): add `category?: JobCategory` and
   `level?: JobLevel` to `GraphFilters`; add the two union types + a `tags: string[]`
   field to the job model (the transformer already receives them from the API).
2. **Dropdown data**: either hard-code the enums or add a tiny `GET /api/jobs/facets`
   endpoint (returns `job_categories` + `job_levels` rows with labels/order) so the
   dropdown labels stay data-driven. Recommend the endpoint — it future-proofs the
   taxonomy.
3. **Filter slice** (`createFilterSlice`): add `setCategory` / `setLevel`; thread
   into `graphFilteredJobs` selector. Server-side filtering is available
   (`?category=&level=`), but the list is already client-filtered per company, so
   filtering the already-fetched array is simplest — just match `job.category` and
   apply the **`entry`→{entry,new_grad}** expansion client-side too (mirror
   `_LEVEL_FILTER_EXPANSION`).
4. **UI**: two `<Select>`s in `GraphFilters.tsx`. Show `tags` as chips on the job
   row. Keep the "entry includes new grad" note in a tooltip so the hierarchy is
   discoverable. (Shipped, then removed: the Job Category and Level dropdowns no
   longer carry hover tooltips, so the UI no longer states the hierarchy.)
5. **Tests**: selector tests under `src/frontend/src/__tests__/features/filters/`
   for the level-expansion behavior.

Gotcha: the level filter must expand on BOTH ends (server already does; if you
filter client-side, replicate it) or new-grad jobs vanish from the entry view.
