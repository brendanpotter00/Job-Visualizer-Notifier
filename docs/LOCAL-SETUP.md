# Running it on your machine

```bash
./local up
```

That installs what is missing, builds a database with about 5,000 real jobs, starts the
backend and the frontend, and prints their addresses. It needs no keys, no Vercel login
and no `.env.local`, and it costs nothing. The first time on a machine takes a few
minutes, a new worktree about one, and after that 10 to 30 seconds.

## Prerequisites

| Tool | Version |
|---|---|
| Docker | any recent one; on macOS `./local up` starts it for you |
| Node.js | 22.13 or newer (`nvm install`, which reads `.nvmrc`; an nvm copy is found even if another is on your `PATH`) |
| Python | 3.13 or newer |
| [uv](https://docs.astral.sh/uv/) | optional, makes installing much faster |

## Commands

| Command | What it does |
|---|---|
| `./local up` | Start everything. Add `--sample invented` to work without the internet |
| `./local down` | Stop it |
| `./local reset` | A fresh database, with your branch's migrations run over the jobs again. Accounts you made and jobs you pulled are gone |
| `./local status` | What is running, and how old the jobs are |
| `./local sign-in admin` | A link that signs you in: `user`, `admin`, `pro`, `new` for onboarding, or `again` for the last new one. `--token` prints a token for `curl` instead |
| `./local run board ramp` | Read one company's real job board once. `--answer` pretends the board said something else, see below |
| `./local run scraper apple` | Run one scraper for 5 jobs, over what is stored, and say which fields changed |
| `./local run digest` | Send today's email digest, to disk, and say for each account why it got one or not |
| `./local flags` | The feature switches, and which are on. `./local up --flag NAME` turns one on, until the next `up` |
| `./local smoke` | Is the running app up? It stays green with wrong data, so it is not a check of your changes |
| `./local smoke FILE` | Your own browser check; start from `dev/local/example.spec.ts` |
| `./local check` | Before a push: run what your changes could have broken, and say what was not checked |
| `e2e/run.sh onboarding` | One end-to-end section; [e2e/README.md](../e2e/README.md) lists them |
| `./local env` | Addresses, for running tests by hand |
| `./local clean` | List the databases of deleted worktrees; `--yes` drops them |

The same sign-in choices are buttons at `/__local`, which is also where the app's own
Sign In button leads. Mail the app sent is at `/__local/outbox`.

Code changes, and edits of `vercel.json`, reload by themselves. After pulling or switching
branches, run `./local up` again: it installs what changed and runs new migrations.

## Trying a change

**A migration.** Write one as [the backend's AGENTS.md](../src/backend/AGENTS.md#schema-migrations)
says. Run `./local down` before you generate it: while the backend runs, saving any backend
or scraper file restarts it, and that runs a migration nobody has reviewed. So does
`./local run scraper`. The database keeps running, so Alembic still works. Review the file,
then `./local up` runs it over the jobs. It runs once: after editing it, `./local reset`.
`up` and `status` say so when you forget.

**Jobs that change or disappear.** For companies on Ashby, Greenhouse, Lever and Gem:

```bash
./local run board ramp                          # saves the real answer in dev/local/.run/boards/
cp dev/local/.run/boards/ramp.json /tmp/board.json   # then edit it
./local run board ramp --answer /tmp/board.json # or: --answer empty, --answer error
```

A job closes when it is missing twice in a row, so run it twice. Many missing at once are
taken for a broken board and nothing closes.

**Places and labels for new jobs.** Here a new job gets a place only if its text has been
seen before, and no labels, because the models behind both are paid. By hand it is free:

```bash
admin="http://127.0.0.1:21000/api/admin"        # the port that ./local up printed
token="Authorization: Bearer $(./local sign-in admin --token)"

# This text means this place. Then `./local run board` again uses it.
curl -X PUT "$admin/locations/aliases/NYC%20HQ" -H "$token" -H 'Content-Type: application/json' \
  -d '{"locations": [{"kind": "city", "canonicalName": "New York, NY, US", "city": "New York", "region": "NY", "country": "US"}]}'

# The labels of one job: its source_id and id.
curl "$admin/enrichment/jobs/ashby_api/<id>/correct" -H "$token" -H 'Content-Type: application/json' \
  -d '{"category": "software_engineering", "level": "senior"}'
```

## Before you push

```bash
./local check           # picks the checks from your changed files
./local check --list    # only say what it would run
./local check --all     # every free check, about 4 minutes
```

This is the gate; `./local smoke` is not. It ends with PASSED, FAILED and NOT CHECKED. Exit
code 0 means nothing failed, 1 that something did, 2 that a check could not run. Read NOT
CHECKED: a green run proves only what is under PASSED. If it starts with LOOK AT, nothing
failed there, but your change did something you should see for yourself.

## Running the tests yourself

```bash
npm test -- --run                                  # frontend, on Node 22 as in CI (see below)
eval "$(./local env)"                              # then, with an empty database of your own:
(cd src/backend && ../../.venv/bin/pytest -n 4 --dist loadfile)
(cd scripts && ../.venv/bin/pytest)
```

On Node 25 and newer about 40 frontend tests fail on `localStorage`, which Node now has a
version of by itself. That is not your change: `nvm use 22`, or
`NODE_OPTIONS=--no-experimental-webstorage`.

## What is different from the live site

- **Jobs** are a copy of what any visitor can read at onesecondswe.dev, kept in
  `~/.cache/jvn-local`. `./local up --refresh` takes a new one. Their dates are moved so
  that the newest job is minutes old.
- **Schedules are off.** Nothing is fetched, labelled or mailed until you ask with
  `./local run`.
- **Paid services are off:** labels for new jobs, places the app has not seen before,
  finding a company by name, and the Workday proxy.
- **Not covered:** the real Auth0 and Google screens, Stripe checkout, mail delivery, and
  how Vercel and Railway themselves behave.

To try the real sign-in screens, use `npm run dev:vercel -w src/frontend`. It needs
access to the Vercel project, and a backend you run yourself on port 8000 with the
project's Auth0 settings.

How it works, and why none of it can reach production: [dev/local/README.md](../dev/local/README.md).

## When something is wrong

| You see | Do |
|---|---|
| `this database has a migration from another branch` | `./local reset` |
| `the backend did not start` | The reason is printed; the full log is in `dev/local/.run/backend.log` |
| `could not read https://onesecondswe.dev/...` | `./local up --sample invented` |
| A new company's jobs are missing from a filtered list | They have no labels here, and many were posted long ago: clear the category filter **and** widen the time window. Or [label them by hand](#trying-a-change) |
| `migration X changed after it ran here` | `./local reset`; pull the jobs you still need again |
| `migration X is on main, so this edit of it never runs` | Undo the edit and write a new migration |
