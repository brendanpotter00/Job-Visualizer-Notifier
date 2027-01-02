# Job-board fetch (Greenhouse, Ashby, Lever, Gem) — e2e gate runbook

Design: `e2e/board-fetch/PLAN.md`. Cases: `e2e/board-fetch/CASES.md`.

## Run it

```bash
e2e/run.sh board-fetch              # full gate, ~45 s
e2e/run.sh board-fetch --fast       # everything but the retry case, ~15 s
e2e/run.sh board-fetch --case BF-03 # one case, on all four boards
e2e/run.sh board-fetch --keep-up    # leave it running for a fix loop
```

**Cost: $0, unconditionally.** The boards are a stand-in on this machine, and no key reaches the
backend: it refuses to start with one.

## When to run it

Before "ready to test" on anything touching:

- `src/backend/api/tasks/job_board.py`, `tasks/{greenhouse,ashby,lever,gem}_board.py`
- `src/backend/api/services/{greenhouse,ashby,lever,gem}_client.py`
- `scripts/shared/incremental.py` (the safety guard, the miss thresholds)
- the job write path in `scripts/shared/database.py` (upsert, last seen, misses, close, `record_scrape_run`)
- the `trigger-<board>-fetch` / `trigger-<board>-fan-out` endpoints in `routers/jobs_qa.py`

## On red, check first

| Symptom | First thing to check |
|---|---|
| Every case fails | `stack/backend.log`. `ConnectError` on every fetch = a board client was given the Workday proxy |
| One board only | Its `<board>_client.py`, or the payload `boards.py` serves for it |
| BF-03 closes too early or never | The miss threshold passed to `get_jobs_exceeding_miss_threshold`, or a job seen twice |
| BF-04 keeps misses | `update_last_seen` no longer runs before the misses are counted |
| BF-05 closes or adds jobs | The guard no longer returns before `_store` |
| BF-09 job never leaves `todo`, or fails | A task name or argument name changed; jobs already queued in production would be lost |

## Files this suite does not own

Everything under `src/` and `scripts/`. A red case is a bug report against them.
