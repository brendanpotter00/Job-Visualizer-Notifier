# verify-onesecondswe — feature map

The maintained source of truth for what to verify. One file per **user-facing
route** in `src/frontend/src/config/routes.ts`, each with the same four H2s:
`## Sub-features`, `## How to get to it (user POV)`, `## Driving it with WebMCP`,
`## Gotchas`. A proof that drives one convenient route is incomplete while this
map lists others. How to start the app and drive it is in [`SKILL.md`](../SKILL.md).

Everything is driven through the 14 tools on `window.__webmcp__` (never raw DOM
clicks). WebMCP arranges/acts; the page and the database are where you read
the proof.

## Mapped routes

| File | Route (`ROUTES.*`) | Primary tools |
|---|---|---|
| [`recent-jobs.md`](recent-jobs.md) | `/jobs` `RECENT_JOBS` | `search_jobs`, `apply_feed_filters`, `reset_feed_filters`, `open_job`, `list_filter_options`, `search_locations`, `list_companies` |
| [`company-hiring-trends.md`](company-hiring-trends.md) | `/companies` `COMPANIES` | `get_company_hiring_trend`, `get_job`, `list_companies` |
| [`curated-companies.md`](curated-companies.md) | `/curated-companies` `CURATED_COMPANIES` | `list_companies` |
| [`saved-filters.md`](saved-filters.md) | `/saved-filters` `SAVED_FILTERS` (login-gated) | `save_filter_defaults`, `set_enabled_companies` |
| [`vote-features.md`](vote-features.md) | `/vote-features` `VOTE_FEATURES` | `upvote_feature`, `submit_feedback` |
| [`account.md`](account.md) | `/account` `ACCOUNT` | `request_sign_in` |
| [`add-companies.md`](add-companies.md) | `/add-companies` `MY_COMPANIES` (flag-gated) | none: the `e2e/add-companies` gate, and `e2e/pages/ui/live-view-url.spec.ts` |
| [`company-name-search.md`](company-name-search.md) | `/add-companies` `MY_COMPANIES` (flag-gated) — the **name** half of the same box | none: `e2e/pages/ui/name-search.spec.ts` ($0), and the `e2e/company-name-search` gate (~$0.27) |
| [`why.md`](why.md) | `/why` `WHY` | none (static) |
| [`landing.md`](landing.md) | `/` `HOME` (signed-out visitors; signed-in ones go to `/jobs`) | none (static marketing) |

## Intentionally unmapped

The **admin** routes: `/qa` (`QA`), `/admin/users`, `/admin/location-normalization`,
`/admin/enrichment`, `/admin/custom-companies`, `/admin/feedback`, and the public-but-
admin-linked `/location-pipeline`. No WebMCP tool touches them. To look at one, sign in as
the local admin: `./local sign-in admin`. That each of them opens is checked by
`e2e/run.sh pages`.

`MY_COMPANY_DETAIL` (`/add-companies/:id`) and `MY_COMPANIES_LEGACY` (`/my-companies`) are
sub-paths/redirects of Add Companies, covered by [`add-companies.md`](add-companies.md).

`/add-companies` has **two** files because its one input box has two backend paths: paste a
careers URL and you are in [`add-companies.md`](add-companies.md); type a company name and
you are in [`company-name-search.md`](company-name-search.md). They are separate features
with separate gates, separate failure modes, and different costs.

## What is in the database

`./local status` says it: by default the live site's own public jobs of the last days, with
their labels and places, so every filter narrows to something. The accounts and what they
saved are invented. Do not assert a count from here; ask the database.
