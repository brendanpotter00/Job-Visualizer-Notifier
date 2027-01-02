---
name: verify-onesecondswe
description: >
  Drive the onesecondswe (Job-Visualizer-Notifier) app the way a user does and
  capture proof, on the local stack (`./local up`, $0, no keys). Drives the SPA
  through the WebMCP tool surface at `window.__webmcp__` (14 tools) instead of
  clicking, and reads the proof from the page and the database. Reach for it to
  see one user-facing feature work, or to reproduce a UI, feed or filter bug. To
  check a whole change before a push, run `./local check` instead.
---

# verify-onesecondswe

To look at one feature closely, as its user. For "did I break anything", run
`./local check`.

## Start

```bash
./local up              # the whole app, real jobs, no keys. Prints its address
./local smoke           # is it up?
./local sign-in user    # a link that signs you in; also admin, pro, new
./local reset           # a database nobody changed
./local down
```

More in `docs/LOCAL-SETUP.md`.

## The 14 tools

The app registers them on `window.__webmcp__` when `VITE_WEBMCP=1`, which `./local` sets.
Each calls a fetch client, endpoint or action that the app uses itself.

| Tier | Tools |
|---|---|
| 1, read | `search_jobs`, `list_filter_options`, `list_companies`, `search_locations`, `get_job`, `get_company_hiring_trend` |
| 2, drive the page | `apply_feed_filters`, `reset_feed_filters`, `open_job` |
| 3, save (signed in, except `submit_feedback`) | `request_sign_in`, `set_enabled_companies`, `save_filter_defaults`, `upvote_feature`, `submit_feedback` |

**Tools act; the page and the database say whether it worked.** After a tier 2 tool, read
the page. After a tier 3 tool, read the row it wrote.

## Drive

Copy `helpers/drive.spec.ts`, follow the matching file in [`features/`](features/README.md),
and run it on the app that is up:

```bash
eval "$(./local env)"
e2e/node_modules/.bin/playwright test \
  --config .claude/skills/verify-onesecondswe/helpers/verify.playwright.config.ts
```

To read what was saved:

```bash
db() { docker exec jvn-local-postgres psql -U postgres -d "${DATABASE_URL##*/}" -c "$1"; }
db "SELECT * FROM feedback ORDER BY created_at DESC LIMIT 3"
```

- **Go the way a user goes:** `window.__webmcp__.call(...)` or the page itself, never an
  internal setter.
- **Do not count cards.** The feed holds only the ones near the screen. Check that every
  visible card fits the filter.
- **Sign in with `signIn(page, 'user')`** from `e2e/pages/ui/visitor.ts`.
  `request_sign_in` only opens the prompt.
- **`open_job` proves the intent** (`page.on('popup')`); a headless browser blocks the popup.
- On the feed a job title is a `heading` of level 3, the company is text, and every card has
  an `Apply` link. The page title is the only level 1 heading.

## Proof

Save it in `artifacts/` (ignored by Git): the ARIA snapshot of what you checked, a
screenshot, the counts the tool gave, and the row for something saved. `drive.spec.ts` shows
each.

## Keep a check, not only a proof

A bug worth reproducing here is worth a case in `e2e/`, where `./local check` runs it on the
next change. Keep [`features/`](features/README.md) true as the app changes: one file per
route, each with the same four headings.
