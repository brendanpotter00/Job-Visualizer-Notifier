# Incident: Workday Cloudflare challenges come back (wd1/wd5)

**Date:** 2026-12-01 23:00Z (onset). Still open on 2026-12-11.
**Severity:** High. Not Urgent: no rows were falsely closed and the guards held.
**Alert:** health-watch `upstream_down:workday-429`.
**Earlier incident:** [2026-11-16](2026-11-16-workday-cloudflare-challenge.md)
(same failure class, fixed then by the TLS cipher change).

## Impact

- **7 tenants dark:** Blue Origin, Cisco, CrowdStrike, GM, Intel, NVIDIA, PayPal.
  About **6,428 OPEN rows frozen** (stale, not closed).
- **4 tenants intermittent:** Snap, Adobe, Disney, Zoom (pass in 10-25% of runs).
- **5 tenants fine:** Capital One, Salesforce, Slack, Expedia, Turo.

## Timeline (UTC)

| When | wd1 / wd5 pods | wd12 / wd108 pods |
|---|---|---|
| 12-01 23:00 | Cloudflare starts challenging Railway's egress | Same |
| 12-02 to 12-04 | Challenged | Intermittent (Slack, Turo 9-18 of 48 runs OK a day) |
| 12-05 ~06:00 | Still challenged | Recovered on their own, no deploy |
| 12-11 | Still challenged | Fine (Capital One pages 100 pages at ~2 req/s) |

## Root cause: external, not our code

- Workday's Cloudflare answers `429` + `cf-mitigated: challenge`. The origin never
  sees the request.
- **Nothing changed on our side.** The deploy serving at onset had run cleanly for
  ~42h, and `workday_client.py` had not changed since #375 (11-17). The cipher fix
  from #374 is still in place.
- **IP-scoped and per zone.** It hit Railway's egress, one Cloudflare zone (Workday
  pod) at a time, and two pods recovered by themselves. The same client from a
  residential IP passes.
- **Random per request.** On wd1/wd5, page 1 passed ~18% of the time (47/254) and
  later pages ~80%. A run that passes page 1 is still challenged within 2-11 pages.
  Holding cookies does not keep a run passing.

## Why it went from "flaky" to "dark"

- Since #375 a challenge raised `WorkdayBlockedError` on the **first** challenged
  request, with no retry. That rule assumed a challenge never clears from the
  same IP. It was true on 11-16, not now.
- At ~80% per page, a 20-page tenant almost never gets through every page in one
  try, and any failure throws the whole run away (by design: no partial upserts).
- So per-request flakiness became a total outage for every multi-page tenant.

## This fix: bounded in-place retry (PR `fix/workday-challenge-retry`)

- A challenged page is retried on the same client after a 5-20s jittered sleep.
- Up to **6 tries for page 1** and **3 for later pages**.
- At most **240s of retry sleep per run**, so the run stays inside the 600s task
  timeout.
- Only then does it raise `WorkdayBlockedError`. Unchanged: no pod cooldown, no
  Procrastinate re-run, a failed run writes nothing, same User-Agent and TLS
  context, no shared cookie jar, no browser impersonation.
- Logs: `workday_challenge_retry` per retry, `workday_challenge_summary` per
  challenged run. Use them to measure how often a retry clears a challenge.

**Expected limit.** It should bring back the small and mid tenants (~20-27 pages:
Snap, Adobe, Zoom, Disney, PayPal, CrowdStrike, GM). The largest may still fail:
Blue Origin ~96 pages, Cisco ~68, Intel ~46, NVIDIA ~43. They need ~8-17 recovered
challenges per run, and how often a retry passes has never been measured.

When the dark tenants come back, expect a one-time burst of closures for jobs
removed during the outage (`closed_on` = recovery time). That is real, not a bug.

## Follow-ups

- **Residential proxy, needs Brendan.** If the big tenants stay dark, bring back
  #368's proxy (88457f44), scoped to the wd1/wd5 pods, keeping `_tls_context()`.
  It is the fix with direct evidence of working (15/15 on 11-17). It costs money:
  Brendan has to confirm or renew the DataImpulse plan and set `WORKDAY_PROXY_URL`
  in Railway himself.
  - **12-12: the retry was not enough.** After it shipped, Disney, Zoom, Snap and
    Adobe passed, but Blue Origin, Cisco, CrowdStrike, GM, Intel, NVIDIA and PayPal
    still failed on later pages after 3 challenges in a row. The sleep budget was
    never the limit.
  - **12-12: the proxy code is back** (PR `fix/workday-residential-proxy`), off
    until `WORKDAY_PROXY_URL` is set. Only `WORKDAY_PROXY_PODS` (default wd1, wd5)
    go through it. Checked live against a local CONNECT proxy: a wd5 request
    tunnelled through it (200) and a wd12 request did not touch it. See the
    Workday egress section of `src/backend/AGENTS.md`.
  - **After setting it**, check the next ticks: `workday_challenge_summary ...
    egress=proxy` lines, and `scrape_runs` for the 7 tenants with `error_count = 0`.
    Expect a one-time burst of closures for jobs removed during the outage.
- **12-16: Cisco and Blue Origin fetched but still looked dark.** With the proxy
  and the sticky client (#440), both read the whole board on about half their
  runs. Every one of those runs tripped the `partial_scrape` guard: the DB held
  ~400 stale OPEN rows per board from the outage (Cisco 1,847 vs ~1,437 on the
  board; Blue Origin 2,244 vs ~1,860). The guard's auto-release needs 3 skips in
  a row, and each failed run in between reset the count, so it never released
  and nothing was written. Intel, GM and CrowdStrike failed less often and
  released on their own. Fixed in two parts:
  - A failed fetch no longer resets the release count
    (`count_consecutive_partial_skips`, `scripts/shared/database.py`). A healthy
    run or an `empty_scrape` still does, and a released run still closes only at
    the stricter 3-miss threshold.
  - Proxied pods retry transport errors (`ConnectError`, proxy 502s,
    disconnects, timeouts) and plain 403s on a fresh client, within the same 12
    tries. 6h of backend logs had ~60 such transport errors, plus a few 403s.
  - Still the biggest failure: a page challenged 12 times in a row (an estimated ~6%
    of challenged pages at the 12-16 pass rate). Not changed.
- **Capital One is over the 2,000-job cap.** Its board reports total=2080 against
  our cap of 2,000 (`WORKDAY_MAX_PAGES` x 20), so ~80 jobs are never seen. Whether
  any of its daily closures are false is unverified. (NVIDIA is not over the cap:
  with its configured facets the board reports 878.)
- **12-25: a blocked run now keeps the pages it got.** This replaces "no partial
  upserts" and "a failed run writes nothing" above. The jobs from the pages before
  the refused one are stored. The rest is unchanged: the run still fails with
  `WorkdayBlockedError`, is not re-run, closes nothing, counts no misses and records
  `jobs_seen = 0`. From 12-18 to 12-24, 477 of the 3,387 runs on the 11 proxied
  boards were blocked after at least one good page, and about 12,400 pages were lost.
