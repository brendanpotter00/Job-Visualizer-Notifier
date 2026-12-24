# board-fetch: plan

Gates `src/backend/api/tasks/job_board.py`, the one path that fetches, checks and stores a
Greenhouse, Ashby, Lever or Gem board.

- **Real:** the FastAPI app, the Procrastinate worker lanes, the tasks, the admin trigger
  endpoints, `GET /api/jobs`, Postgres.
- **Stood in for:** the four board APIs. `boards.py` serves each one's real URL and JSON shape on
  `:8210`, inside the pytest process, so a case sets a board's contents directly.
- **How the backend reaches it:** `stack_app.py` replaces the four clients' `*_BASE_URL` constants
  in its own process. No production setting exists for this.
- **Cron off:** `stack_app.py` empties the periodic registry. A real `*/30` tick during a run would
  count an extra miss. The schedules are pinned by `api/tests/test_job_board.py`.
- **Paid proxy:** `WORKDAY_PROXY_URL` points at a dead local port, so any board routed through it
  fails every case.
- **Own database:** `jobscraper_e2e_board_fetch`, a schema-only clone. Cases delete all jobs, runs
  and queued jobs before each test, so nothing else may use it.
