# Saved Filters — `/saved-filters` (`ROUTES.SAVED_FILTERS`, login-gated)

A signed-in page to set default time windows (per page), shared locations,
category/level defaults, the saved-companies picker, and reusable keyword lists.
Both Tier-3 writes here are asserted by their DB side effect.

Page: `src/frontend/src/pages/SavedFiltersPage/SavedFiltersPage.tsx`.

## Sub-features

- **Scalar saved filters** — `recentTimeWindow`, `trendTimeWindow`, `locations`, category /
  level / company-type defaults, active keyword-list pointers. Written by `save_filter_defaults`
  (`PUT /api/users/saved-filters`).
- **Enabled-companies picker** — the set of companies the feed is scoped to. Written by
  `set_enabled_companies` (`PUT /api/users/enabled-companies`).
- **Sign-in gate** — signed-out, the page prompts to sign in; nothing is drivable until
  authenticated.

## How to get to it (user POV)

Sidebar "Saved Filters", route `/saved-filters`. **Login-gated**: `signIn(page, 'user')`
first; `request_sign_in` cannot complete headlessly.

## Driving it with WebMCP

After `signIn(page, 'user')`. Signed out, both tools return `Sign in required`.

- **Save scalar defaults (Tier-3):**
  ```ts
  const saved = await call(page, 'save_filter_defaults', {
    recentTimeWindow: '7d', trendTimeWindow: '90d', locations: ['Seattle, WA'],
  });                                                    // returns the server echo
  ```
  **DB proof** — the row (`db` is in [`SKILL.md`](../SKILL.md)):
  ```bash
  db "SELECT f.* FROM user_saved_filters f JOIN users u ON u.id = f.user_id WHERE email = 'user@local.test'"
  ```
- **Set enabled companies (Tier-3):**
  ```ts
  const echo = await call(page, 'set_enabled_companies', {
    companyIds: ['apple', 'spacex'], autoEnroll: true,
  });                                                    // { companyIds, autoEnroll }
  ```
  **DB proof** — `user_enabled_companies` rows (this is what `helpers/drive.spec.ts` drives):
  ```bash
  db "SELECT c.* FROM user_enabled_companies c JOIN users u ON u.id = c.user_id WHERE email = 'user@local.test'"
  ```
- **Feed reflects the enabled set after a reload** — after `set_enabled_companies`, reload
  `/` and confirm the fetch-progress chips / feed scope narrow to the enabled set.

## Gotchas

- **`save_filter_defaults` copies the `SavedFilters` field set** — pass only real fields
  (`recentTimeWindow`, `trendTimeWindow`, `locations`, `category`, `subcategory`, `level`,
  `companyCategory`, `recentActiveKeywordListId`, `trendActiveKeywordListId`); an omitted
  `companyCategory` keeps the stored value; an unknown/owned-elsewhere keyword-list pointer
  is a 409 server-side.
- **`set_enabled_companies` also refreshes the store** (best-effort `loadEnabledCompanies`)
  after the write — the DB row is the authoritative side effect, asserted above.
- **Starting over:** `./local reset` gives a database nobody changed.
