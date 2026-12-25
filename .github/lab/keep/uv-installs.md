# CI Win

1. **Immediate improvement:** 5m35s -> 5m23s for a whole CI run (4% reduction). Installing Python packages goes from 20s to 8s in the backend job, and from 12s to 5s in the scraper job.
2. **Savings over 30 days (140 CI runs):** 13.5 hours of waiting -> 13.0 hours, and 35.8 hours of runner time -> 35.1 hours. $0 on the bill, because GitHub's runners are free for public repositories.
3. **Risk of merging: low.** Only CI installs packages this way. I compared the result with pip's, and the same versions were installed.

**What changes:** CI installs Python packages with uv instead of pip. It is fast enough that there is no pip cache to restore.

**How it was measured:** [three runs on GitHub](https://github.com/brendanpotter00/Job-Visualizer-Notifier/actions/runs/51721393083) with only this change.

**Good to know:** this is worth more once the backend tests run in three jobs, because every backend job installs the same packages.
