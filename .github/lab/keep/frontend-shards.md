# CI Win

1. **Immediate improvement:** 2m04s -> 1m14s for the slowest frontend test job (40% reduction), and 1m12s -> 44s for Frontend checks. On its own this does not shorten a whole CI run, because the backend is slower. Once the backend PRs are merged, the frontend would hold every run at about 2m10s, and this brings it down to about 1m55s.
2. **Savings over 30 days (140 CI runs):** 35.8 hours of runner time -> 32.6 hours, and no waiting time until the backend PRs are merged. $0 on the bill, because GitHub's runners are free for public repositories (the runner time would be worth about $2 at GitHub's list price).
3. **Risk of merging: medium.** Nothing here reaches production, but it has more moving parts than the other CI Win PRs: it decides which job runs which test file, and it reuses installed packages between runs. I checked that all 265 test files and 4,819 tests ran exactly once.

**What changes:**
- The frontend tests run in six jobs instead of four, and the slow test files are spread evenly between them. Four of the slowest used to land in the same job.
- The installed packages are reused until `package-lock.json` changes, instead of running `npm ci` in every job.
- Lint, type check and build run at the same time.

**How it was measured:** [three runs on GitHub](https://github.com/brendanpotter00/Job-Visualizer-Notifier/actions/runs/51721393141) with only this change. The slowest test job took 1m18s, 1m13s and 1m14s.

**Good to know:** a jsdom upgrade in the works cuts the frontend test time by more than half. Once it is merged, four jobs are enough again.
