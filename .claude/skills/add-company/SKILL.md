---
name: add-company
description: |
  Add (track) a new company end-to-end in this repo: the frontend
  companies.ts entry + COMPANY_IDS enum member, a single-head-safe backend
  Alembic seed migration for the companies table, a curated blurb, its
  company categories, and brand logos via the fetch-company-logo skill. This is the single source
  of truth for onboarding a company — a zero-context agent should be able to
  follow it without reading anything else. Use when asked to add, track, or
  onboard a company / a new job board.
trigger_phrases:
  - add a company
  - add a new company
  - track a new company
  - onboard a company
  - add a company to the backend table
  - add a company to the tracked companies
  - start tracking a company's job board
required_tools:
  - Bash
  - Read
  - Edit
  - Write
  - WebFetch
  - WebSearch
mode: read-write
---

# Add a Company

Onboarding one company means **five edits plus logos and the list made from them**, all keyed by a single
lowercase `id` (the slug, e.g. `reducto`, `spacex`, `happyrobot.ai`):

| # | What | File |
|---|------|------|
| 1 | Frontend config entry + enum member | `src/frontend/src/config/companies.ts` |
| 2 | Backend seed migration (one `companies` row) | `src/backend/alembic/versions/<ts>_<rev>_seed_<id>_company.py` |
| 3 | Brand logos (icon + wordmark) | `src/frontend/public/logos/{icons,wordmarks}/<id>.png` |
| 4 | Curated blurb + accomplishment | `src/backend/api/data/company_profiles.json` |
| 5 | Company categories (1+) | `src/backend/api/data/company_categories.json` |
| 6 | The icons the email digest may show (generated) | `src/backend/api/data/email_logo_icons.json` |

> **Canonical reference commits** — copy these patterns exactly, but only for the
> files in the table above (all three also edited a file that has since been
> removed; skip that part):
> `246b24e` — Reducto, Ashby (#157) (single company),
> `80494df` — Sierra, Ashby (#135),
> `c41d8b7` *Add 8 quant trading firms (#146)* (multiple at once).

Every company added this way flows through the backend `/api/jobs` endpoint: a
backend Procrastinate worker fetches its jobs on a ~30-min cron once the
`companies` row exists. (The exceptions are Amazon, Apple, Google, Microsoft and
TikTok, which use `ats='script'` Python scrapers — mostly **not** added with this
skill, but see **Step 6** for the one step a new script company still owes.)

## Inputs you need first

- **`id`** — lowercase slug, unique, used as the PK and every filename. Keep it
  stable; it's hard to change later.
- **display name** — e.g. `Reducto`.
- **jobs URL** — the human careers page (e.g. `https://reducto.ai/careers`).
- **`sourceAts`** — one of `greenhouse | ashby | lever | gem | eightfold | workday`.
- **`board_token`** — the ATS board slug. **Often equals `id`, but verify live**
  (step 0). For eightfold/workday you also need a `provider_config` blob.
- *(optional)* a one-line recruiter LinkedIn search URL.
- a curated blurb + accomplishment (step 4 — required).
- its company categories, with sources for the factual ones (step 4.5 — required).

The helper scripts in `scripts/` are **stdlib-only** — run them with plain
`python3` (no venv needed).

---

## Step 0 — Verify the board_token is live (do this before writing anything)

`board_token` is the most common mistake. Confirm the board returns jobs:

| ATS | Live check (expect JSON with postings) |
|-----|----------------------------------------|
| greenhouse | `https://boards-api.greenhouse.io/v1/boards/<token>/jobs` |
| ashby | `https://api.ashbyhq.com/posting-api/job-board/<token>` — **case-sensitive, lowercase** |
| lever | `https://api.lever.co/v0/postings/<token>?mode=json` |
| gem | `https://api.gem.com/job_board/v0/<token>/job_posts/` |
| eightfold | the careers API on the tenant host (see provider_config below); host must be on the SSRF allowlist |
| workday | the careers site under `<base_url>/<tenant_slug>/<career_site_slug>` |

The token can differ from `id` (e.g. Greenhouse `optiver` → `optiverprivate`,
`drw` → `drweng`). If unsure which client/endpoint applies, read the matching
`src/backend/api/services/<ats>_client.py`. Use WebFetch to hit the URL.

---

## Step 0.5 — Note what the board publishes as a posting date

While you still have the Step 0 URL open, look at the date field in the payload.
**Informational only — there is nothing to configure.** It tells you which date this
company's jobs will show, and it is the cheapest moment to notice a board whose dates
are junk.

| What the board gives you | Example | What lands in `first_seen_at` |
|---|---|---|
| A real timestamp | `"2026-08-19T14:02:11Z"`, `1787617881` | the board's date |
| Relative but pinned to a day | `"Posted Today"`, `"Posted 3 Days Ago"` | the board's date |
| **A bucket** | `"Posted 30+ Days Ago"` | **first sight** — a bucket is not a date |
| Nothing / `null` | — | first sight |

`first_seen_at` is the **effective posted date** — the field every recency surface sorts
by (**`scripts/AGENTS.md` § Job Lifecycle**). If a board's dates are wrong, the fix belongs
in `src/backend/api/services/<ats>_client.py`, or in the recipe for a custom company —
**never a per-company config toggle.** There is no date-policy column and there is not
going to be one: every company on the same ATS gets the same rule.

---

## Step 1 — Frontend: `companies.ts`

Add a `createBackendScraperCompany(...)` call in the section for that ATS, and a
`COMPANY_IDS` enum member (keep it **alphabetical**):

```ts
// in COMPANIES[], in the <ats> group:
createBackendScraperCompany('reducto', 'Reducto', 'https://reducto.ai/careers', {
  sourceAts: 'ashby',
}),

// in `export const enum COMPANY_IDS { ... }` (alphabetical):
Reducto = 'reducto',
```

Omitting `sourceAts` drops the company into "Custom Web Scrapers" — only correct
for script-scraped companies, which this skill does not handle.

---

## Step 2 — Backend: the seed migration (single-head discipline)

The `companies` row is added by a **hand-written Alembic data migration** in
`src/backend/alembic/versions/` (the documented exception to the
autogenerate-only rule). It is applied on backend boot by `main.py`'s lifespan
hook.

> ⚠️ **The #1 hazard.** The migration's `down_revision` MUST be the current
> single head. Chaining off the wrong revision creates a **multi-head**, and the
> backend **crash-loops on boot** (a real prod incident in this repo). The
> helper below removes the guesswork — note migrations mix `'` and `"` quotes,
> so eyeballing the head is error-prone.

Scaffold it (auto-chains off the current head):

```bash
# Greenhouse / Ashby / Lever / Gem:
python3 .claude/skills/add-company/scripts/scaffold_migration.py \
  --id reducto --display-name Reducto --ats ashby --board-token reducto

# Eightfold (provider_config required; tenant_host must be on the SSRF allowlist
# in src/backend/api/services/eightfold_client.py):
python3 .claude/skills/add-company/scripts/scaffold_migration.py \
  --id netflix --display-name Netflix --ats eightfold --board-token netflix \
  --provider-config '{"tenant_host":"explore.jobs.netflix.net","domain":"netflix.com"}'

# Workday (provider_config required; default_facets optional):
python3 .claude/skills/add-company/scripts/scaffold_migration.py \
  --id nvidia --display-name NVIDIA --ats workday --board-token nvidia \
  --provider-config '{"base_url":"https://nvidia.wd5.myworkdayjobs.com","tenant_slug":"nvidia","career_site_slug":"NVIDIAExternalCareerSite"}'
```

Add `--dry-run` to preview without writing. After writing, **confirm a single
head**:

```bash
python3 .claude/skills/add-company/scripts/current_head.py   # exits non-zero on multi-head
```

The generated migration uses `INSERT ... ON CONFLICT (id) DO NOTHING` (idempotent
/ safe on partial prior runs) and a `downgrade()` that deletes the row.

**Merge hazard (carry into the PR):** if `main` gains another migration before
this merges, you'll have two heads that GitHub can't see and the backend will
crash-loop. Simulate the merge and re-run `current_head.py` before merging; if it
reports two heads, re-chain this migration's `down_revision` onto the new head.

---

## Step 3 — Logos (delegate to `fetch-company-logo`)

The CI gate `src/frontend/src/__tests__/config/companyLogoAssets.test.ts` fails
if either `icons/<id>.png` or `wordmarks/<id>.png` is missing. **Invoke the
`fetch-company-logo` skill** for this `id` to generate them — it finds on-brand
vector art, composites opaque tiles, and visually verifies. Do not hand-roll
logos; use that skill.

Then make the email digest's list of icons again, or `test_email_logo_manifest.py` fails:

```bash
(cd src/backend && ../../.venv/bin/python tools/generate_email_logo_manifest.py)
```

---

## Step 4 — Curated blurb + accomplishment

Every public company needs a Company List description. Add the `id` to
`src/backend/api/data/company_profiles.json`:

```json
"reducto": { "blurb": "<1-2 sentences>", "accomplishment": "<recent milestone>" }
```

`companies_seed.py` upserts `blurb`/`accomplishment` onto the row on every boot.
Required. The page renders a company without one, but it shows a bare card — in
Oct 2026, 26 companies had shipped that way and needed a backfill. Keep keys
sorted; one plain sentence each; only facts you found in a source.

---

## Step 4.5 — Company categories (required)

Every company is in **at least one** category. Categories drive the Recent
page's "Company type" filter, the landing cards and onboarding step 4. The file
is `src/backend/api/data/company_categories.json`. The backend seeds its tables
from it on every boot, and the frontend imports the same file.

1. **Read each category's `definition` in the file.** The definitions are the
   rules, not the labels.
2. **Pick every category that fits.** At least one. A company can be in several
   (Google is Big Tech, AI Labs and Household Names).
3. **Never add, rename or remove a category.** If none fits, stop and ask
   Brendan.
4. **Put sources for the factual ones in the PR body:**

   | Category | What the PR needs |
   |---|---|
   | YC Alumni | the company's `ycombinator.com/companies/<slug>` page (it shows the batch) |
   | Unicorns | a dated source for a $1B+ valuation. Private and independent only |
   | Big Tech | a dated $100B+ market cap or priced round. Independent only, never a subsidiary |
   | AI Labs | strict: it trains its own frontier general-purpose models |
   | Breakout Startups, Household Names | editorial. No source, but stay conservative |
   | the rest | fits the definition. Link the product page if it isn't obvious |

5. **Insert the `id` into each chosen `companyIds` list.** List order is the
   landing logo order, most recognizable first, and only the first 6 show on a
   card. Put it at its recognizability rank; if unsure, append it.
6. **Check it:** `python3 .claude/skills/add-company/scripts/check_categories.py <id>`
   prints the id's categories and fails if it has none.

Big Tech stays the giants only (about 20). The data test fails past 25 members
or on a subsidiary, so ask before adding one.

---

## Step 5 — Verify

```bash
./local up                      # runs the seed migration; edited it since? ./local reset
./local run board <id>          # its real jobs, once; a wrong board_token ends in "404"
python3 .claude/skills/add-company/scripts/current_head.py          # exactly one head
npm run type-check                                                  # zero TS errors
npm test                                                            # incl. companyLogoAssets + config tests
python3 .claude/skills/add-company/scripts/check_categories.py      # every company has 1+ category
# categories (Node 22.14.0; never pipe a test run through tail/head):
cd src/frontend && npx vitest run src/__tests__/config/companyCategories.test.ts
# backend:
eval "$(./local env)"; (cd src/backend && ../../.venv/bin/pytest api/tests/test_company_categories_data.py api/tests/test_email_logo_manifest.py)
```

Then look at it: its page, its logo, and its jobs in the list (clear the category filter
and widen the time window, since new jobs have no labels here; docs/LOCAL-SETUP.md).

Checklist before declaring done:
- [ ] `companies.ts` entry + `COMPANY_IDS` member (alphabetical), `sourceAts` set
- [ ] seed migration present, `down_revision` == current head, **single head**
- [ ] confirmed what the board's posted date actually is (step 0.5)
- [ ] `company_profiles.json` entry with `blurb` + `accomplishment`
- [ ] `company_categories.json`: id in 1+ categories, sources for the factual ones in the PR
- [ ] `icons/<id>.png` + `wordmarks/<id>.png` committed (logo skill), and the id in `email_logo_icons.json`
- [ ] `npm run type-check` + `npm test` green
- [ ] **script-scraped company only:** careers hosts registered (step 6)

---

## Step 6 — Script-scraped companies only: register the careers hosts

**Skip this for every ATS company.** It applies to the `ats='script'` five —
Amazon, Apple, Google, Microsoft, TikTok — and to any sixth bespoke scraper.

A script company has no `(ats, board_token)` pair a URL can spell, so the Add
Companies page cannot recognise its careers URL the way it recognises
`boards.greenhouse.io/<token>`. Without an entry here, a user who pastes your new
company's careers page gets a **one-time discovery** — a Claude call and a headless
Chromium session — that builds a private duplicate of the board you just published.
That is a real bug that shipped once; this step is what stops it recurring.

Add the company to **`SCRIPT_COMPANY_CAREERS_HOSTS`** in
`scripts/shared/constants.py`, immediately below the `SourceId` member you are
already adding:

```python
SCRIPT_COMPANY_CAREERS_HOSTS = {
    ...
    "<id>": (
        ("<careers-host>", ""),          # a host that IS the board
        ("<vanity-host>", ""),           # anything that redirects to it
        ("<host>", "/path/prefix"),      # only if the board is a PATH, like google.com
    ),
}
```

Rules, all enforced by `src/backend/api/tests/test_careers_host_match.py`:

- **Normalized form only** — lowercase, **no `www.`**, no port, no trailing dot.
  `www.amazon.jobs` is written `amazon.jobs`; the matcher strips the `www.` label.
- **Exact hosts, never a registrable domain.** List `jobs.careers.microsoft.com`,
  not `microsoft.com` — a domain-level rule answers "we already track Microsoft"
  for `learn.microsoft.com`. Use the path-prefix form when the board is a path on
  a domain that is mostly something else (`google.com` + `/about/careers`).
- **Include every host that redirects into the board**, not just the one your
  scraper calls. Check with
  `curl -s -o /dev/null -w '%{http_code} %{redirect_url}\n' <url>` and record what
  you saw in the comment, with the date — the existing entries do.
- **A host may be claimed by exactly one company.**

There is a guard test that fails if a `*_scraper` `SourceId` exists with no entry
here, so forgetting this step breaks the build rather than silently shipping the
bug. Verify with:

```bash
PYTHONPATH=src/backend:. pytest src/backend/api/tests/test_careers_host_match.py
```

### The name check needs no registration — but read this if your company's name is short or common

A third dedupe rung (`src/backend/api/services/company_name_match.py`) reads the company
name out of the pasted URL's registrable domain — `lifeatspotify.com` → Spotify. It builds
its index from the `companies` table on every add, so **your new company joins it the
moment its seed migration lands. There is nothing to register.**

Two consequences worth knowing when you pick an `id` and `display_name`:

- **A name of 4 characters or fewer matches only as the WHOLE domain label.** `gm.com` is
  General Motors; `lifeatgm.com` is not. That line is what stops `dropbox` from being read
  as `box`, and it is not negotiable — but it does mean a short-named company is caught
  less often. Nothing to do about it; just know the rung is quieter for them.
- **The five `ats='script'` companies above are excluded from this index entirely**,
  because the exact host table you just edited already answers for them and its refusals
  (`learn.microsoft.com` is not a job board) must not be second-guessed by a name guess.
  So for a script company, the table above really is the whole dedupe.

---

## Per-ATS reference

| ATS | `ats` column | `provider_config` | board_token notes | Posted date (step 0.5) |
|-----|--------------|-------------------|-------------------|------------------------|
| greenhouse | `greenhouse` | — | often `id`; can differ (optiver→optiverprivate) | `first_published` ‖ `updated_at` |
| ashby | `ashby` | — | lowercase, case-sensitive | `publishedAt` |
| lever | `lever` | — | company slug | `createdAt` (unix ms); never refreshed when a job is re-listed |
| gem | `gem` | — | company slug | `first_published_at` ‖ `created_at` |
| eightfold | `eightfold` | `{tenant_host, domain}` | tenant_host on SSRF allowlist (`eightfold_client.py`) | `t_create` (unix s) |
| workday | `workday` | `{base_url, tenant_slug, career_site_slug, default_facets?}` | slug under base_url | `postedOn` — **relative English; the `30+` bucket is not a date** |

## Bundled scripts (`.claude/skills/add-company/scripts/`)

- **`current_head.py`** — prints the single current Alembic head (handles both
  quote styles); exits non-zero on 0 or >1 heads. Use it to set `down_revision`
  and to confirm the chain stays single-headed.
- **`check_categories.py`** — `check_categories.py <id> ...` prints each id's
  categories and exits 1 if one has none. With no args it checks the whole
  roster (`company_profiles.json`) against the categories, both ways.
- **`scaffold_migration.py`** — writes a Reducto-template seed migration chained
  off the current head; `--provider-config` switches to the JSONB-cast variant
  for eightfold/workday; `--dry-run` previews; refuses to duplicate an existing
  `*_seed_<id>_company.py`.

## Hard-won lessons (do not relearn these)

- **Single head or bust.** Always set `down_revision` to `current_head.py`'s
  output and re-check after writing *and* before merging. Multi-head =
  crash-loop on boot.
- **Verify `board_token` live first** (step 0). A wrong/cased token = a company
  that silently fetches zero jobs.
- **A bucket is not a posting date.** A board that publishes a relative date it
  cannot pin to a day — `"Posted 30+ Days Ago"`, `"about 12 hours"` — has not
  published a posting date. **Do not synthesise one**; the row correctly falls
  back to first sight. (`"Posted Today"` / `"Posted 3 Days Ago"` do pin to a day
  and are kept.)
- **`id` is forever.** It's the PK, every filename, and the logo key. Choose it
  carefully; renaming later touches the DB, frontend, and assets.
- **Logos are CI-gated** — generate them with `fetch-company-logo` or `npm test`
  fails.
- **Categories are CI-gated too.** A company with no category fails both the
  frontend and backend data tests. Never invent a category to make one fit.
- **Don't hand-edit frozen per-ATS seed migrations** or add files under
  `scripts/shared/migrations/` (frozen). New companies = a *new* migration in
  `src/backend/alembic/versions/` only.
