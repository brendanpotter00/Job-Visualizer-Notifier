# Incident: Amazon scraper dark, amazon.jobs pages redirect to atoz.amazon

**Date:** 2026-12-08 18:53Z (failure began), 2026-12-11 (fixed in code)
**Severity:** High (no rows were falsely closed)
**Alert:** `script_error:amazon` from the scraper health watch

## Impact

- Every Amazon run from 2026-12-08 18:53Z failed after ~10s with 0 jobs.
- The last good run was 17:22Z (1,522 jobs seen).
- **1,525 OPEN Amazon rows were frozen, not closed.** The scraper raises on an
  incomplete run, so the incremental lifecycle never saw a short list.
- New Amazon postings were missing until the fix shipped.

## Timeline (UTC)

| When | What |
|---|---|
| 12-08 03:19 | Last Railway deploy before the break. 7 runs after it succeeded. |
| 12-08 17:22 | Last good run. |
| 12-08 18:53 | First failed run. No deploy in between. |
| 12-08 → 12-11 | Every run failed the same way (`TypeError: Failed to fetch` x3). |
| 12-11 | Root cause reproduced locally; fix opened. |

## Root cause

- Amazon now answers **HTML navigations** of www.amazon.jobs
  (`Accept: text/html`) with a **301 to atoz.amazon**, its new jobs site.
- The scraper first opens a session page so its in-page `fetch()` runs on the
  www.amazon.jobs origin. That page was `/en/search?...`, an HTML page.
- So the page landed on atoz.amazon. The fetch to
  `www.amazon.jobs/en/search.json` became cross-origin.
- search.json sends no `Access-Control-Allow-Origin`, so Chromium blocked it:
  `TypeError: Failed to fetch`. Three failures in a row → `JobSearchError`.
- search.json itself did not change: same shape, 200, `hits` ~1,524.
- Our code did not change either. The last scraper commit was 11 days earlier.

## Fix

- `SESSION_PATH` now opens `/en/search.json?offset=0&result_limit=1&...`.
  JSON requests are not redirected, and it is the endpoint we use anyway.
- `_establish_session` raises `JobSearchError` naming the landed URL if the
  page ends up off www.amazon.jobs. A future redirect now reads as one clear
  line instead of three opaque fetch errors.
- Verified locally with the real `scrape_query` in headless Chromium: the page
  stayed on www.amazon.jobs and the run kept 1,505 jobs. With the old path the
  new guard fired with the atoz.amazon URL.

## Prevention / lessons

- **Plain curl does not see the redirect.** It only fires with
  `Accept: text/html`. When debugging, use
  `curl -sI -H 'Accept: text/html' <url>`, or a real browser.
- Stored Amazon apply links (`amazon.jobs/en/jobs/<id>`) also 301 to
  atoz.amazon for users. They still redirect; whether atoz renders every job
  was not checked.

## Follow-up

- Consider fetching search.json with Playwright's `APIRequestContext`
  (`page.context.request.get`) instead of an in-page `fetch()`. It is not
  subject to CORS, so no session page would be needed at all.
- If Amazon retires search.json in favour of atoz.amazon, the scraper needs a
  new API. Not investigated.
