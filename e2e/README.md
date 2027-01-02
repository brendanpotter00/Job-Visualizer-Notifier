# e2e: one section per feature

**Before a push, run `./local check`.** It picks the sections your changes need, runs the free
ones, and says what it did not check. To run one yourself:

```
e2e/run.sh <section> [--fast] [--case AC-06] [--keep-up]
```

Each directory here is a **section**, the end-to-end cases of one feature. `e2e/shared/` is what
they share: the backend's entry point, sign-in, database helpers and the Playwright base config.
The program that runs them is `dev/local/e2e.py`.

## Sections

| Section | What it covers | Time (full / `--fast`) | Cost |
|---|---|---|---|
| `add-companies` | Add Companies (E7): careers-URL resolve, ATS add, one-time discovery, delete/purge, flags, ownership isolation, idempotency, the published-board-match suggestion | ~10 min / ~1 min | ~3 live Claude calls on a full run; `--fast` is **$0** and asks no real site |
| `company-name-search` | **Type a company name, get its job board** — the intent test over `POST /api/companies/search-by-name`, against a curated case list. See `company-name-search/README.md` | ~60 s | **~$0.27**: 38 or 39 real searches. `--validate-only` and `--replay` are $0 |
| `live-view` | **The discovery live view stays on screen** — five scripted sessions against a real browser, a real cross-origin iframe and a real poll, asserting the frame never blinks while the session is open and really goes when it ends. See `live-view/README.md` | ~1.5 min | **$0**; `--live` is one billed browser minute |
| `subcategories` | **The SWE subcategory filter** — SC-00..SC-06: the parent category still returns its unlabelled rows, one subcategory returns only its own, filters AND, the `full_stack` widening stays one-way, the reveal flag gates the UI and nothing else, and `NULL` never becomes `[]`. See `subcategories/CASES.md` | ~55 s / 10 s | **$0** |
| `billing` | **Stripe Pro plan** — BL-01..BL-15: checkout pays and grants Pro, renewal, declined card with 3-day grace, recovery, cancel at period end, portal, webhook signature/replay/out-of-order safety. Real Stripe sandbox + test clocks. See `billing/CASES.md` | ~2.7 min | **$0**, in a Stripe sandbox; needs its key and `stripe login` |
| `onboarding` | **The first-sign-in questions** — OB-01..OB-10 (API) and OB-U1..OB-U20 (UI): a brand-new identity is asked once — straight from sign-in, never after a page loads — answers land on the filtered list, signing in again (a new browser context) never asks, Skip/Escape/leaving half-way, a failed save, an older backend, never on `/pricing`, phone layout, Save default search. Fresh identity per case. See `onboarding/CASES.md` | ~1 min / 15 s | **$0** |
| `company-categories` | **The Company type filter** — CC-00..CC-05 (API) and CC-U1..CC-U8 (UI): facets = the committed JSON = the seeded tables, one type returns members only, types OR, AND with category and level, an unknown type returns nothing, a complete keyset walk; the dropdown and URL, a landing card (including Back then another card), a saved default, Reset, facets without the key, and `/jobs` loading skeletons (held requests, nothing moves, reduced motion). See `company-categories/CASES.md` | ~30 s / 10 s | **$0** |
| `board-fetch` | **The Greenhouse, Ashby, Lever and Gem fetch tasks** — BF-01..BF-10, each on all four boards through the real worker: new, changed, missing, returning, empty, truncated and failing boards, location tagging, the half-hourly fan-out, and jobs queued by the previous release. See `board-fetch/CASES.md` | ~40 s / 15 s | **$0**, stand-in boards on this machine |
| `email-digest` | **The daily mail** — who gets one, what is in it, the links, the webhook, and a second run that sends nothing. Cases: `src/backend/tools/email_digest_e2e.py` | ~15 s | **$0**, mails go to files |
| `pages` | **Every page, on the live site's public jobs** — each route opens as its own kind of visitor, the feed, a company's count, the company list and the admin list match the database, no admin route answers an ordinary user, every place the sign-up questions offer has jobs, the live-view address and a typed company name pass through unchanged, the WebMCP tools, and `./local smoke`. New routes are picked up by themselves | ~35 s | **$0** |

Adding a section: one directory here (`CASES.md`, `api/`, `ui/`), one line in
`dev/local/e2e.py`, its name at the end of `SECTIONS` in `dev/local/checkout.py` (its ports and
database) and in `SECTIONS` of `dev/local/check.py`, its files in `dev/local/checks.toml`, one file
under `.claude/skills/e2e-gate/sections/`, one row above. The `PLAN.md` files are designs from the day
they were written, older than the shared runner: ports, databases and scripts they name are gone.

## What every run does

- **A new database**, from this branch's own migrations. `pages` adds the public jobs of the
  live site; the others add their own few rows, or none.
- **Its own ports and database name**, by folder and section, so several sections and several
  worktrees can run at once. The same section twice in one folder is refused.
- **An environment made from nothing.** The calling shell and `.env.local` are not read, except
  for the named keys of the runs that are meant to cost something. The backend refuses to start
  with any other key, so nothing reaches production analytics or a model.
- **The schedules that matter to no section are off**, so a run gives the same result at any
  time of day. Which ones stay is `KEPT_SCHEDULES` in `dev/local/stack_app.py`.
- **The real `api/*.ts`** between browser and backend, with the rewrites of `vercel.json`.
- **A summary** in `artifacts/<run>/summary.md` and `.json`. A board that is down gives BLOCKED,
  an interrupted run ABORTED. Neither is a pass, and neither is a bug.
- **The browser tests stop at the third failure**, so a broken app is red in minutes. The
  cases they did not reach are listed as not run.
- **Everything stops at the end**, also after Ctrl-C. `--keep-up` leaves it running, and
  `./local down` stops it.

Exit codes: 0 all passed, 1 a case failed or the app did not start, 2 it could not run (no
Docker, a missing key) or only in part (`pages` without the public jobs).

To run a single test file by hand on a stack that is up: `eval "$(./local env --section NAME)"`.

## Money

`company-name-search` is the one section that may search for real; it still refuses to open a
paid browser. `live-view --live` is the one run that opens one, because only a real session shows
Browserbase's own frame. Neither runs unless you type it, and neither belongs in CI.
