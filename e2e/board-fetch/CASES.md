# board-fetch: cases

BF-01 to BF-09 run once per board (Greenhouse, Ashby, Lever, Gem); BF-10 covers all four at once.

| ID | Proves |
|---|---|
| BF-01 | A new job shows up in `GET /api/jobs`, dated by the board's own posting date; the run counts it |
| BF-02 | A changed title updates; `firstSeenAt` stays, `lastSeenAt` moves |
| BF-03 | A missing job stays open after one miss and closes on the second |
| BF-04 | A closed job that comes back reopens with its original date and no misses |
| BF-05 | An empty board (`empty_scrape`) or a truncated one (`partial_scrape`) closes nothing and adds nothing, twice in a row, and records why |
| BF-06 | A 503 records a failed run and changes no job |
| BF-07 | Only new jobs queue `normalize_location`, under the lock `normalize:<id>` |
| BF-08 | The half-hourly task queues one fetch per enabled company, under `<board>:<id>`, and skips disabled ones |
| BF-09 | A job row written as the previous release queued it still runs |
| BF-10 | A failed fetch is retried by the worker and succeeds once the board is back (slow; skipped by `--fast`) |
