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
./local smoke   # the main pages open, as each kind of user; not a check of your change
./local down    # when you are done
```

Code changes reload by themselves. `./local status` shows what is running;
logs are in `dev/local/.run/*.log`.

| To check | Do |
|---|---|
| A page, signed in | Open the link from `./local sign-in user`, `admin`, `pro`, `new` (onboarding) or `again` (the last new one). `--to /account` picks the page |
| Your change, in a browser | Copy `dev/local/example.spec.ts` to `dev/local/mine.spec.ts`, edit it, `./local smoke dev/local/mine.spec.ts` |
| Something behind a switch | `./local flags`, then `./local up --flag NAME` |
| An API route | `curl -H "Authorization: Bearer $(./local sign-in admin --token)" <app address>/api/admin/users`. Use the app's address, not the backend's, so the `api/` proxy is checked too |
| Reading a job board | `./local run board ramp` prints new, changed and closed jobs. New ones have no labels: clear the category filter and widen the time window. `--answer FILE`, `empty` or `error` pretends the board changed |
| A scraper | `./local run scraper apple` reads 5 jobs, says which fields changed and prints one |
| The email digest | `./local run digest`, then open `/__local/outbox` |
| A migration | `./local up` runs a new one over real rows, `./local reset` an edited one. How to write one: `src/backend/AGENTS.md`, "Schema migrations" |
| Backend tests | `eval "$(./local env)"`, then `cd src/backend && ../../.venv/bin/pytest` |

Use a headless browser. Nothing here costs money or touches production: schedules and
paid services are off. What that leaves unchecked is listed in `docs/LOCAL-SETUP.md`.
