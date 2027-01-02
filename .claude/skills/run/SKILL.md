---
name: run
description: |
  Launch and drive this project's app to see a change working. Use when asked to
  run, start, or screenshot the app, or to confirm a change works in the real
  app (not just tests). One command starts the frontend, backend and a database
  with real jobs; you can sign in as a user, an admin, a Pro user or a new
  account, pull a company's board, run a scraper and send the email digest. A
  zero-context agent should be able to follow this without reading anything else.
trigger_phrases:
  - run the app
  - start the app
  - start the dev server
  - run the project
  - run locally
  - start locally
  - launch the frontend
  - start the backend
  - run the backend
  - run the full stack
required_tools:
  - Bash
mode: read-write
---

# Run this project locally

From the repo root, in any worktree, with no keys and no login:

```bash
./local up      # prints the addresses; run it again after a pull or a branch switch
./local smoke   # the main pages work, as each kind of user
./local down    # when you are done
```

Code changes reload by themselves. `./local status` shows what is running;
logs are in `dev/local/.run/*.log`.

| To check | Do |
|---|---|
| A page, signed in | Open the link from `./local sign-in user`, `admin`, `pro` or `new` (onboarding). `--to /account` picks the page |
| An API route | `curl -H "Authorization: Bearer $(./local sign-in admin --token)" <app address>/api/admin/users`. Use the app's address, not the backend's, so the `api/` proxy is checked too |
| Reading a job board | `./local run board ramp` prints new, changed and closed jobs. New ones have no labels: clear the category filter |
| A scraper | `./local run scraper apple` saves 5 jobs |
| The email digest | `./local run digest`, then open `/__local/outbox` |
| A migration | `./local reset` runs it over real rows |
| Backend tests | `eval "$(./local env)"`, then `cd src/backend && ../../.venv/bin/pytest` |

Use a headless browser. Nothing here costs money or touches production: schedules and
paid services are off. What that leaves unchecked is listed in `docs/LOCAL-SETUP.md`.
