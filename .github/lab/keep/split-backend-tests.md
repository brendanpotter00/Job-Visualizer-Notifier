# CI Win

1. **Immediate improvement:** 5m35s -> 3m22s for a whole CI run on its own (40% reduction). With the other three CI Win PRs merged too, a run takes about 1m55s and the slowest backend job 1m16s to 1m40s.
2. **Savings over 30 days (140 CI runs):** 13.5 hours of waiting -> 8.6 hours. Runner time goes up from 35.8 to 42.8 hours, because each extra job starts its own database and installs its own packages. $0 on the bill either way, because GitHub's runners are free for public repositories (the extra runner time would cost about $5 at GitHub's list price).
3. **Risk of merging: low.** The same tests run, each exactly once: 1,694 + 1,371 + 1,897 = 4,962. The job names change to "Backend API (1/3)" and so on, and no merge rule depends on them.

**What changes:** the backend tests run in three jobs side by side, and the type check runs in its own job instead of holding the tests up.

**How it was measured:** [three runs on GitHub](https://github.com/brendanpotter00/Job-Visualizer-Notifier/actions/runs/51721393145) with only this change. The slowest backend job took 2m58s, 4m00s and 3m18s. The 30-day numbers replay the last 30 days of CI runs with the changed jobs at their new times.
