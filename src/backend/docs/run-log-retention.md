# Run logs: what is deleted, and how to get the space back

`tasks/prune_run_logs.py` deletes old run logs every hour. Before it, nothing did: on
2026-12-24 three log tables were 2.2 GB of the 4.2 GB production database, and Railway
bills the memory Postgres uses to cache its files.

| Table | Size | Rows | Kept |
|---|---:|---:|---|
| `procrastinate_events` | 1,041 MB | 9.8 M | as long as its job |
| `procrastinate_jobs` | 570 MB | 2.6 M | 14 days after the last event, finished jobs only |
| `scrape_runs` | 606 MB | 1.9 M | 30 days after `started_at` |

**The deletes cannot be undone.** `todo` and `doing` jobs are never deleted, however old.

It runs inside the existing worker, so it adds no service and no cost. Once the backlog is
gone a run deletes about an hour's worth of rows (700 jobs) in well under a second.

## Why it stays small, and how we would notice if it stopped

Each day adds about as many rows as it deletes, and Postgres reuses the space. In normal
use that is about 16,000 jobs, 50,000 events and 12,000 scrape runs a day, so roughly
220,000 jobs, 700,000 events and 370,000 scrape runs at any time.

If the cleanup stops, nothing breaks, so nobody would see it. The health-watch skill's
Check E looks at the age of the oldest finished job and the oldest scrape run, and texts
when either is two days past what is kept. A run that fails also shows as a `failed`
`prune_queue_jobs` or `prune_scrape_runs` job.

## Who reads this history

Check these before making either period shorter.

| Reader | Looks back |
|---|---|
| Admin location health page (`windowHours`) | up to 7 days of jobs and events |
| Backend audit skill | up to 7 days of both |
| `monitor_prod.py` | 24 h; its per-status job counts cover the kept window |
| Partial-scrape guard (`count_consecutive_partial_skips`) | last 50 runs per company, about 3 days |
| Custom-company fleet breaker | 24 h of `scrape_runs` |
| QA page | latest 100 runs (API limit 1,000) |
| Health-watch skill | 24 h, the last 4 runs, and `last_ok` (NULL once older than 30 days) |

What is lost: tuning a scraper guard against months of old `scrape_runs`, which has been
done by hand before. That now has 30 days to work with.

## Getting the space back

Deleting frees space inside the table files but does not shrink them. Only a rewrite does.
A person runs this by hand. Never put it in a migration or a task.

**When.** Once `prune_queue_jobs` and `prune_scrape_runs` stop logging "more left for the
next run" (under a day after the first deploy). Once is enough. The failed location
retries of 17 to 24 December 2026 wrote about 3.2 million extra events, which age out by
7 January 2027. A second rewrite after that is optional and worth at most about $3 a month.

**Start at about :22 past the hour, between 08:00 and 11:00 UTC.** Those are the quietest
hours on the site, and :22 falls after the :20 cleanup and before the :30 fetches.

**What it blocks.** Each table is locked against reads and writes while it is rewritten:

| Table | Local, 1/5 of the size | Allow in production | Blocked meanwhile |
|---|---:|---:|---|
| `procrastinate_events` | 1.1 s | 30 s | the queue, `/health/worker` |
| `procrastinate_jobs` | 0.5 s | 15 s | the queue |
| `scrape_runs` | 0.4 s | 15 s | saving a scrape run, the QA page |

The production column is an estimate: five times the rows, plus room for a slower disk.
The job pages do not read these tables. The worker gives up on a query after 60 s, so stop
if one table takes longer than that.

1. Take a manual backup of the Postgres service in Railway. There is no backup schedule.
2. Check the volume has 5 GB free. A rewrite makes a full copy first and writes it to the
   WAL too (`docs/incidents/2026-04-18-migration-filled-postgres-volume/`).
3. In `psql`, one at a time:

```sql
SET lock_timeout = '5s';        -- give up instead of making everyone queue behind us
SET statement_timeout = '60s';  -- a cancelled rewrite leaves the table as it was
VACUUM (FULL, ANALYZE) procrastinate_events;
VACUUM (FULL, ANALYZE) procrastinate_jobs;
VACUUM (FULL, ANALYZE) scrape_runs;
```

4. Check that `/health/worker` returns 200 and the sizes went down:

```sql
SELECT relname, pg_size_pretty(pg_total_relation_size(oid)) FROM pg_class
WHERE relname IN ('procrastinate_events', 'procrastinate_jobs', 'scrape_runs');
```

By the local test, expect about 0.5 GB for the three together, more while rows from a
retry storm are still inside the 14 days.

## Did it lower the bill?

Compare the same measure over 24 hours, before and after each step. Railway bills memory
by the minute, so the monthly total only shows a change made early in the period.

| Measure | 2026-12-24 | RailQL |
|---|---:|---|
| Postgres memory | 3.0 to 3.3 GiB | `metric railway.memory.usage{service=Postgres} \| sum \| to GiB` |
| Postgres CPU when idle | 0.023 cores | `metric railway.cpu.time{service=Postgres} \| sum \| rate` |
| Volume used | 7.17 GiB | `metric railway.volume.usage{service=Postgres} \| sum \| to GiB` |
| Bill, 4 Dec to 4 Jan | $50.16 projected | Railway usage page |

- **Health check fix.** `/health/worker` scanned all of `procrastinate_events` every 30 s
  from 2026-12-17 04:18 UTC. Memory rose from 2.56 to 3.0 GiB in the ten minutes that
  began, and idle CPU from 0.005 to 0.023 cores. Expect about that much back: $5 a month.
- **Deleting rows.** Expect little change by itself, because the files stay as big.
- **The rewrite.** Up to 1.7 GB less to cache, so at most about $17 a month. That is a
  ceiling, not a forecast: it assumes all of it was in memory.

A deploy or restart also empties the cache, so wait a day before you read the new level.
