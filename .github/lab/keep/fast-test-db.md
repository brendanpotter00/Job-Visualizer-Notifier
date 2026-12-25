# CI Win

1. **Immediate improvement:** 5m35s -> 2m30s for a whole CI run (55% reduction). The Backend API job goes from 5m26s to 2m25s, and Scraper Scripts from 1m34s to 1m12s.
2. **Savings over 30 days (140 CI runs):** 13.5 hours of waiting -> 6.5 hours, and 35.8 hours of runner time -> 27.9 hours. $0 on the bill, because GitHub's runners are free for public repositories (the runner time would be worth about $6 at GitHub's list price).
3. **Risk of merging: low.** Only the throwaway test database that CI starts is changed. Production and docker-compose are untouched, every test still runs, and undoing it is one revert.

**What changes:** the backend tests clear about 40 tables before every test, and most of that time went into waiting for the disk. The test database now runs in memory with its crash protection off, which is safe because it is deleted when the job ends.

**How it was measured:** [three runs on GitHub](https://github.com/brendanpotter00/Job-Visualizer-Notifier/actions/runs/51721393110) with only this change. Backend API took 2m26s, 2m25s and 2m23s. The 30-day numbers replay the last 30 days of CI runs with the changed jobs at their new times.

**Good to know:** draft PR #448 makes the same table clearing cheaper in a different way, and takes Backend API to 3m05s on its own. The two overlap, so I expect merging both to add little on top of this one. I haven't measured them together.
