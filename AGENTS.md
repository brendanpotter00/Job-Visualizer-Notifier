# AGENTS.md

Job Posting Analytics - A monorepo containing a TypeScript + React frontend, Python FastAPI backend, and Python scraping scripts. The frontend visualizes job posting activity over time for multiple companies, all served from the backend's `/api/jobs` endpoint (Greenhouse, Ashby, Lever, Gem, Eightfold/Netflix, and Workday boards, plus Google, Apple, Microsoft, Amazon, TikTok). Built with Redux Toolkit, Recharts, and Material-UI.

## Strategy Check (before every change)

`STRATEGY.md` at the repo root holds the product Vision: what onesecondswe is, what it refuses to become, and the "A change aligns when…" / "A change should be resisted when…" tests at the end.

1. **Before you start any change**, read the Vision and check the change against its principles and the align/resist tests.
2. **If the change conflicts** (the resist test fires, or it contradicts a principle), **stop before writing code and raise it with the user who asked for it**: quote the conflicting STRATEGY.md line, say how the change conflicts, and ask whether to proceed anyway, change the approach, or update STRATEGY.md first.
3. **Don't resolve the conflict yourself.** Don't quietly reshape the request to fit, and don't edit the Vision section of STRATEGY.md without the user's explicit yes.
4. If you find existing code that already contradicts STRATEGY.md, mention it to the user as a follow-up rather than fixing it unasked.

## Project Structure

```
├── STRATEGY.md            # Product vision: accept/resist tests for every change (read first)
├── src/frontend/          # React SPA (see src/frontend/AGENTS.md)
├── src/backend/api/       # FastAPI backend (see src/backend/AGENTS.md)
├── scripts/               # Python scrapers (see scripts/AGENTS.md)
├── api/                   # Vercel serverless functions (ATS proxies)
├── dev/local/             # The ./local command (never deployed; see its README.md)
└── docs/                  # Docs: local setup, implementations, incidents, analysis, enrichment
```

## Commands (run from project root)

```bash
# Development
./local up               # The whole app with real jobs, no keys needed (docs/LOCAL-SETUP.md)
./local sign-in admin    # A link that signs you in; also user, pro, new
./local smoke            # Is the running app up? Says nothing about your changes
./local check            # The gate before a push: what your changes could have broken
npm run build            # Production build (runs tsc + vite build)
npm run type-check       # TypeScript validation only

# Testing
npm test                 # Run all tests (Vitest)
npm run test:coverage -w src/frontend  # Generate coverage report

# Code Quality
npm run lint             # ESLint
npm run format           # Prettier formatting
```

## Backend Development

```bash
./local up                 # Starts it with the frontend, and prints the address of its API docs
./local run board ramp     # Read one company's job board now; schedules are off locally
./local reset              # Run this branch's migrations over a fresh set of jobs

eval "$(./local env)"      # An empty database for the tests
cd src/backend && ../../.venv/bin/pytest -n 4 --dist loadfile
```

## Architecture Quick Reference

**State Management:**
- Redux Toolkit Query (RTK Query) for jobs data fetching with caching
- Traditional Redux slices for filters, app, and ui state
- Factory patterns: `createAPIClient` (src/frontend/src/api/clients/baseClient.ts) and `createFilterSlice` (src/frontend/src/features/filters/slices/createFilterSlice.ts)
- The company hiring-trend page has a single filter source (`graphFilters`) that drives both the graph and the job list — the list reflects the graph
- Three job read paths, and they do NOT share a cache shape. The company hiring-trend
  page uses `getJobsForCompany` (one RTK Query entry per company id). The Recent
  Jobs page pages `GET /api/jobs/search` through the `searchJobs` **infinite**
  query, whose cache key is the whole filter set and whose entry is a list of
  server-returned pages. The landing page's "Just Posted" section uses
  `searchJobsBatch`, a plain query that runs three anonymous page-1 searches in
  parallel (never sends `Authorization`, all-or-nothing: one failure fails the
  batch), keyed by the constant `TRIPTYCH_REQUESTS` in
  `pages/LandingPage/sections/triptychJobs.ts`; it holds at most 30 rows, software
  engineering only. The old `byCompanyId` map — the all-companies fan-out both
  pages once shared — was removed with the client-side walk; there is no store-wide
  index of every job any more (`searchJobsBatch` is not one either), and re-adding
  one would put the whole corpus back in memory (see Gotcha #7 / #10)

**Data Flow:**
User selects company → `getJobsForCompany` RTK Query endpoint (src/frontend/src/features/jobs/jobsApi.ts) → Factory selects API client → Transform to normalized Job model → RTK Query cache update → Memoized selectors filter data → Components render

**API Clients:**
Backend-Scraper (src/frontend/src/api/clients/backendScraperClient.ts) is the only production client — every company flows through the backend `/api/jobs` endpoint. Greenhouse, Ashby, Lever, Gem, Eightfold/Netflix, and Workday boards are fetched by the backend Procrastinate worker (SSRF allowlist for Eightfold lives in Python `src/backend/api/services/eightfold_client.py`; Workday's Cloudflare challenges Python's stock TLS fingerprint, so the Workday client uses OpenSSL `DEFAULT` ciphers, and the wd1/wd5 pods can go through an optional residential proxy (`WORKDAY_PROXY_URL`) — see the Workday egress section of `src/backend/AGENTS.md`); Google, Apple, Microsoft, Amazon, TikTok, and Meta are scraped via Python scripts. The `createAPIClient` factory (src/frontend/src/api/clients/baseClient.ts) is retained as scaffolding for future ATS integrations; no production client currently consumes it.

**Key Selectors:**
- `selectCurrentCompanyJobsRtk` (src/frontend/src/features/jobs/jobsSelectors.ts) - Jobs for selected company
- `selectGraphFilteredJobs` (src/frontend/src/features/filters/selectors/graphFiltersSelectors.ts) - Apply graph filters
- `selectGraphFilteredJobsSorted` (src/frontend/src/features/filters/selectors/graphFiltersSelectors.ts) - Graph-filtered jobs sorted most-recent-first; feeds the job list view
- `selectGraphBucketData` (src/frontend/src/features/filters/selectors/graphFiltersSelectors.ts) - Filtered jobs + time bucketing

**Key Algorithms:**
- Time Bucketing: src/frontend/src/lib/timeBucketing.ts (dynamic bucket sizing for graph visualization)

## Common Tasks

**Adding a Company:**
Use the `add-company` skill (`.claude/skills/add-company/`, `/add-company`) — the single source of truth for onboarding a company end-to-end: the `companies.ts` entry + `COMPANY_IDS`, the single-head-safe backend `companies` seed migration (Greenhouse/Ashby/Lever/Gem, plus the Eightfold/Workday `provider_config` variants), its company categories in `src/backend/api/data/company_categories.json` (required: 1+ per company, sources for the factual ones), and brand logos via the `fetch-company-logo` skill.

**Checking Scraper Health:**
Use the `scraper-health-watch` skill (`.claude/skills/scraper-health-watch/`) — detects dead/stale scrape sources, mass closures, and worker death against prod; researches moved boards and opens a fix PR (never merges); texts Brendan only when something is wrong. Runs daily via launchd (`com.bp.jvn-health-watch`); ops runbook in `scripts/health_watch/README.md`.

**Job labelling (category, level, subcategories):**
Runs only in the backend: the `enrich_pending` Procrastinate task (`src/backend/api/tasks/enrich_pending.py`) labels claimed jobs with Perplexity Decider whenever `PERPLEXITY_API_KEY` is set, and it ships with every backend deploy. New jobs go first; spare batch room relabels OPEN jobs still carrying stale labels: a retired model's, or an old Decider rubric's listed in `enrichment_claim.RELABEL_STALE_DECIDER_PREFIXES` (they keep showing their old labels until the new ones land). Subcategories exist for five categories (SWE, Hardware, Design, Growth, Business Ops), defined once in `enrichment_writer.SUBCATEGORIES_BY_CATEGORY`. Rubric changes are measured with the golden-set eval (`src/backend/api/eval/decider_eval.py`, the `decider-review` skill). The laptop enricher (`src/enricher/`, launchd `com.bp.job-enricher`) was removed in November 2026.

**Reading the North Star metrics:**
The USER-METRICS.md definitions live as read-only views in the Postgres `metrics` schema: `SELECT * FROM metrics.north_star_weekly ORDER BY cohort_week` (also `metrics.signup_retention`, one row per user, `metrics.apply_clicks_weekly`, and `metrics.email_clicks_daily`, the email digest's sends and clicks per America/Chicago day, bots and admin test sends left out of `clicks`). Use only rows with `mature = true`. Accounts with `users.is_internal` are skipped. The same numbers are tiles on the PostHog "North Star" dashboard, computed from the mirrored `user_signed_up` / `user_visited` / `job_apply_clicked` events.

**The daily email digest:**
One email a day at 5pm America/Chicago with new jobs matching a reader's saved filters, only when 1+ clear the confidence bar (0.9 for category and level, 0.6 for the job's main subcategory). Plan, decisions and rollout: `docs/implementations/emailDigest/PLAN.md` (send rules in its `README.md`). Code: `src/backend/api/services/email_digest_*.py`, `routers/email.py` (click redirect, unsubscribe, Resend webhook), `tasks/send_email_digest.py`; everything is in `src/backend/AGENTS.md`. It goes to everyone eligible; the launch flag `EMAIL_DIGEST_ENABLED` was removed on 2026-12-02, and `EMAIL_DIGEST_TEST_RECIPIENTS` now only limits the owner's prod simulate CLI. Locally, `./local run digest` sends today's mails to disk (read them at `/__local/outbox`), and `e2e/run.sh email-digest` checks the whole cycle (`E2E.md`). Production check after a deploy: the `email-digest-prod-check` skill (`PROD-CHECK.md`). Never commit a real address; tests use `@example.com`.

**Adding ATS Provider:**
1. Create transformer in `src/frontend/src/api/transformers/[provider]Transformer.ts`
2. Create client using `createAPIClient` factory (~15 lines)
3. Add Vercel serverless proxy in `api/[provider].ts`
4. Add to company configs and client selection logic

**Adding Filters:**
1. Add field to `GraphFilters` type (src/frontend/src/types/index.ts)
2. Update `createFilterSlice` factory (src/frontend/src/features/filters/slices/createFilterSlice.ts)
3. Update filtering logic (src/frontend/src/features/filters/selectors/graphFiltersSelectors.ts)
4. Add UI control (src/frontend/src/components/companies-page/GraphFilters.tsx)

**Deploying a Vercel Preview:**
Automatic per-PR preview deploys are **off** — root `vercel.json` sets `git.deploymentEnabled` to `{ "main": true, "**": false }`, so merging to `main` still auto-deploys production but no other branch auto-deploys on push. For a one-off preview that posts the native Vercel comment on the open PR, use the `deploy-to-vercel` skill (`.claude/skills/deploy-to-vercel/`, `/deploy-to-vercel`) — say "deploy to vercel".

**Before you push:** run `./local check` and paste its final list into the PR. It picks the types, tests and end-to-end sections your changed files need (`dev/local/checks.toml`), 1 to 4 minutes, free. Its NOT CHECKED list is what nobody has verified yet.

**Opening a PR (no-mistakes gate):**
Every PR to `main` needs one completed run of the local no-mistakes pipeline: `git push no-mistakes <branch>` (or the `/no-mistakes` skill). The required `PR must be raised via no-mistakes` check (`.github/workflows/no-mistakes-required.yml`) reads the attestation the pipeline writes into the PR body. Unlike upstream, it accepts any completed run, even one for an older commit, so the pipeline runs once per PR, not on every push. Follow-up commits (review fixes, merges from `main`) can be pushed straight to `origin`; they get normal CI but no no-mistakes review. Don't replace the PR body's `## Pipeline` section, which holds the attestation. A direct push pauses the no-mistakes CI monitor for approval; `no-mistakes axi abort` ends it. Only the automation branches listed in that workflow's `exempt-head-branches` skip the check. Repo settings live in `.no-mistakes.yaml`; its `commands` take effect only from `main`. Transcript-based intent is off, so pass `--intent "..."` when driving it with `no-mistakes axi run`.

**Debugging:**
- Redux DevTools for state inspection
- Selector tests: src/frontend/src/__tests__/features/filters/
- API transformer tests: src/frontend/src/__tests__/api/transformers/
- Time bucketing tests: src/frontend/src/__tests__/lib/timeBucketing.test.ts

## Critical Gotchas

1. **Run the app with `./local up`**, not `npm run dev`: plain Vite does not run the functions in `api/`, so most requests fail. `npm run dev:vercel -w src/frontend` is only for trying the real Auth0 and Google sign-in screens, and needs access to the Vercel project.
2. **Single Filter Source (companies page)**: The graph and the job list share one filter slice (`graphFilters`) — the list reflects the graph. There is no separate list-filter slice and no sync buttons.
3. **Empty Buckets Matter**: Time bucketing creates empty buckets for full range - don't filter them out
4. **Factory Patterns**: When modifying API or filter logic, update the factory functions, not individual implementations
5. **Zero TypeScript Errors Required**: Run `npm run type-check` before committing
6. **Test Coverage**: Maintain >80% coverage (1300+ tests passing)
7. **Memory Management with Large Datasets**: When rendering large job lists:
   - Always use pagination for tables with 100+ rows (see QAPage pattern)
   - Use `useMemo` for derived data and avoid creating large arrays in render methods
   - Never render unbounded lists - Chrome can consume 50+ GB memory with large unpaginated tables
8. **Postgres MCP timezone bug**: When debugging time-sensitive state through `mcp__postgres-prod__query`, `now() AT TIME ZONE 'UTC'` (and any `timestamptz → timestamp without time zone` cast) drops the timezone tag and the MCP's JSON serializer then re-renders the naked timestamp **as if it were already local time**. The visible result is a phantom shift equal to your local UTC offset (CDT = +5h, CST = +6h, PDT = +7h, UTC = 0). Always cross-check elapsed time with `EXTRACT(EPOCH FROM now())::bigint` or compare against bare `now()` which renders correctly as `…Z`. This one-time confusion produced a phantom "5h hang" investigation in May 2026 on a CDT machine that wasn't real.
9. **Static file caching lives in `vercel.json` `routes`, after `{ "handle": "hit" }`**: rules there run only when the path is a real file, so hashed `/assets/` files get a year while a missing one keeps `max-age=0`. A plain `headers` rule also applies to 404s: a tab left open across a deploy would keep the 404 for its old chunk for a year, and stay broken if a rollback brings that chunk back. Vercel appends top-level `redirects` and `headers` after `routes`, which would put them behind the marker, so add redirects and `/api` headers inside `routes`, before it (`src/frontend/src/__tests__/config/vercelStaticCaching.test.ts` enforces it). Logo names carry no hash, so browsers recheck them after three days: until then a returning reader can see the old art of a corrected logo. Shorter is not much better, because Vercel's `Age` header grows while a deployment is live and browsers count it against the lifetime.

## Vercel Serverless Functions (api/)

**Hobby plan cap: 12 functions per deployment.** Vercel counts every file under `api/` as a function, subfolders included, unless its path starts with `_`. Shared helpers therefore live in `api/_utils/`. Going over the cap fails the production deploy after a green build (`exceeded_serverless_functions_per_deployment`), so count `api/*.ts` before adding a proxy (9 today).

- `api/jobs.ts` - Backend jobs API proxy for `GET /api/jobs`, `GET /api/jobs/search` (the Recent page's server-side filtered read path; see `src/backend/AGENTS.md`), `GET /api/jobs/facets`, `GET /api/jobs/settings`, and `GET /api/jobs/{source_id}/{job_id}` (single-job detail, used by the WebMCP `get_job` tool) — the reachable sub-paths are `facets`, `search`, `settings`, and `:source/:job`. Its repeatable search params are `category`, `subcategory`, `level`, `company`, `company_category`, `location`, `include`, `exclude`; each is **appended**, never `set`, because `String()` on an array comma-joins it and two selected slugs would arrive as one bogus slug that matches nothing, with a 200. Note it **allow-lists** sub-paths AND query params (an unforwarded param is silently dropped, not an error) and must **explicitly re-emit any response header** — the shared `forwardResponse` helper copies status + body only. `X-Next-Cursor` (keyset pagination) is forwarded for exactly this reason; see the keyset section in `src/backend/AGENTS.md`.
- `api/jobs-qa.ts` - Backend QA endpoints proxy
- `api/users.ts` - Backend users API proxy (forwards Authorization header). An allowlist (`PROXIED_ROUTES`) of every route under `/api/users`, including `email-preferences` (GET/PUT, the Recent Jobs daily email button, "Email me new matches" / "Emailing you daily"); `dev-reset` is deliberately absent
- `api/features.ts` - Feature voting API proxy (forwards Authorization header)
- `api/admin.ts` - Admin API proxy (forwards Authorization header; admin-only endpoints). An allowlist (`PROXIED_ROUTES`) of the `/api/admin` routes, including the email digest's `email-digest/stats` (Admin · Users "Email clicks"), `email-digest/preview`, `email-digest/send-test` and `email-digest/run-now`. `src/backend/api/tests/test_proxy_path_allowlists.py` fails the backend build when a proxy's list and the backend routes disagree in either direction
- `api/companies.ts` - Curated-companies directory proxy (public, unauthenticated)
- `api/feedback.ts` - User feedback submission proxy (public, optional auth — stores anonymous if token missing/invalid)
- `api/locations.ts` - Canonical-location search proxy (public, internal-key auth; feeds Location filter dropdowns)
- `api/billing.ts` - Stripe billing proxy (forwards Authorization): `subscription`, `checkout-session`, `portal-session` only. The Stripe **webhook is deliberately NOT proxied** — Stripe calls `POST /api/billing/webhook` directly on Railway (its signature covers the raw body, which a Vercel hop would re-serialize). Setup + test runbook: `docs/implementations/pricingStripe/SETUP.md`
- **Not functions:** the email digest's links, `/c/:token` (click) and `/u/:token` (unsubscribe), are external rewrites in `vercel.json` straight to Railway's `/api/email/c/:token` and `/api/email/u/:token`, like the PostHog `/ingest` rewrites, so they use no function slot. They sit before the SPA rewrites. The backend exempts those paths from `X-Internal-Key`, which a rewrite cannot add (`src/backend/AGENTS.md`, Email Router). Resend's webhook is not proxied at all: Resend calls Railway directly, like Stripe

## See Also

- **src/frontend/docs/architecture.md** - Comprehensive Mermaid diagrams for data flow, state shape, factory patterns
- **src/frontend/docs/IMPLEMENTATION.md** - Detailed implementation notes
- **src/frontend/AGENTS.md** - Frontend-specific documentation
- **src/backend/AGENTS.md** - Backend API documentation
- **scripts/AGENTS.md** - Python scraper documentation
- **Greenhouse API**: https://developers.greenhouse.io/job-board.html
- **Lever Postings API** (used by backend client): https://github.com/lever/postings-api
