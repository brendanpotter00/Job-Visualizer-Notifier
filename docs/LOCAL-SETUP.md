# Running it on your machine

```bash
./local up
```

That installs what is missing, builds a database with about 5,000 real jobs, starts the
backend and the frontend, and prints their addresses. It needs no keys, no Vercel login
and no `.env.local`, and it costs nothing. The first time on a machine takes a few
minutes, a new worktree about one, and after that a few seconds.

## Prerequisites

| Tool | Version |
|---|---|
| Docker | any recent one; on macOS `./local up` starts it for you |
| Node.js | 22.13 or newer (`nvm install 22`; an nvm copy is found even if another is on your `PATH`) |
| Python | 3.13 or newer |
| [uv](https://docs.astral.sh/uv/) | optional, makes installing much faster |

## Commands

| Command | What it does |
|---|---|
| `./local up` | Start everything. Add `--sample invented` to work without the internet |
| `./local down` | Stop it |
| `./local reset` | A fresh database, with your branch's migrations run over the jobs again |
| `./local status` | What is running, and how old the jobs are |
| `./local sign-in admin` | A link that signs you in: `user`, `admin`, `pro`, or `new` for onboarding. `--token` prints a token for `curl` instead |
| `./local run board ramp` | Read one company's real job board once |
| `./local run scraper apple` | Run one scraper for 5 jobs |
| `./local run digest` | Send today's email digest, to disk |
| `./local smoke` | Open the main pages as each kind of user |
| `./local env` | Database addresses, for running tests by hand |
| `./local clean` | List the databases of deleted worktrees; `--yes` drops them |

The same sign-in choices are buttons at `/__local`, which is also where the app's own
Sign In button leads. Mail the app sent is at `/__local/outbox`.

Code changes reload by themselves. After pulling or switching branches, run `./local up`
again: it installs what changed and runs new migrations.

## Running the tests

```bash
npm test -- --run                                  # frontend, on Node 22 as in CI (see below)
eval "$(./local env)"                              # then, with an empty database of your own:
(cd src/backend && ../../.venv/bin/pytest -n 4 --dist loadfile)
(cd scripts && ../.venv/bin/pytest)
```

On Node 25 and newer about 40 frontend tests fail on `localStorage`, which Node now has a
version of by itself. That is not your change: `nvm use 22`.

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

## The older e2e sections

`e2e/run.sh` still uses the previous container, `jobscraper-postgres` on port 5432, which
`docker-compose.yml` no longer creates. So does `src/backend/tools/email_digest_e2e.sh`. If
you have it: `docker start jobscraper-postgres`. If not:

```bash
docker run -d --name jobscraper-postgres -p 127.0.0.1:5432:5432 \
  -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=jobscraper postgres:15
```

## When something is wrong

| You see | Do |
|---|---|
| `this database has a migration from another branch` | `./local reset` |
| `the backend did not start` | The reason is printed; the full log is in `dev/local/.run/backend.log` |
| `could not read https://onesecondswe.dev/...` | `./local up --sample invented` |
| A new company's jobs are missing from a filtered list | They have no labels here; clear the category filter |
