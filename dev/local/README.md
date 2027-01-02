# How `./local` works

Using it is described in [docs/LOCAL-SETUP.md](../../docs/LOCAL-SETUP.md). This is for
changing it.

## Several copies at once

Every git worktree has its own servers, ports, databases and sign-in key. All of them
share one Postgres container (`docker-compose.yml`, port 55432) and one cache
(`~/.cache/jvn-local`, or `JVN_LOCAL_CACHE`).

- **Ports:** `slots.json` in the cache gives each worktree its own: two
  for the app from 21000 up, two for each e2e section from 25000 up.
- **Databases:** `jobscraper_e2e_<hash of the folder>`, plus `_<section>` for a section.
- Scripts get both from `./local env --section NAME`.

## The database

1. **Template**, shared by all worktrees: `pre_alembic.sql` (the tables that existed
   before Alembic), every migration of `main`, then the sample, loaded with `main`'s
   code. Its name is a hash of all that went in, so it is rebuilt when any of it changes.
2. **Copy**, one per worktree: a clone of the template, then *this branch's* migrations,
   over real rows, as in production. Then the accounts.

"`main`" is the commit where the branch left `origin/main`.

The app runs new migrations whenever it starts. `migration_log.py` remembers what was in
each file that ran, in the schema `local_stack`, which is how `up` and `status` notice one
that was edited afterwards. The template already holds that record for `main`'s files.

The loader skips a column that no longer exists and says so in `./local status`. It fails
if there are no jobs, labels, places or companies.

`invented_sample.json` is for CI and for working offline. Everybody in it is made up, and
so are the accounts, their feedback and the label confidence in both samples.

## The checks

- **`checks.toml`** says which checks a changed file needs. A new folder nobody added there
  shows up under NOT CHECKED, and a pattern that matches nothing fails a test.
- **`check.py`** runs them side by side: type checks, lint, build and unit tests of the
  area, and at most two e2e sections at a time. Logs are in `.run/check/`, the result in
  `.run/check.json`.
- **`e2e.py`** runs one section (`e2e/run.sh` is only a shortcut to it): a new database, the
  servers, pytest, Playwright, a summary, and everything stopped again.

Keep one promise when you change them: never say more than was proved. A check that ran no
test fails, a skipped case is listed as not checked, and a check that could not run makes the
exit code 2.

A check that is green and still found something a person should see calls
`look_at("places: 1,418 of 1,632 texts move")` from `check.py`. The line comes first in the
final list, under LOOK AT, and does not change the exit code.

## Nothing of production gets in

Settings are not blanked one by one, because that fails the day somebody adds a key. The
servers get an environment built from nothing (`environment.py`) and start in an empty
folder, so there is no `.env` file to read. On top of that `stack_app.py` refuses to
start if any credential is set, or if the database is not one of ours on this machine.

Addresses outside that `vercel.json` rewrites to are never followed.

## Nothing of this gets into production

Sign-in here accepts tokens signed by a key on your disk.

- The Docker image does not contain `dev` or `e2e`, and the `/__local` pages are a Vite
  dev-server plugin that a build never runs.
- Production checks tokens against Auth0's keys and issuer, so a local token fails twice.
- `stack_app.py` refuses to start if any `RAILWAY_*` or `VERCEL*` variable is set.
- Both servers listen on 127.0.0.1 only, and the token route refuses any other host name.

`src/backend/api/tests/test_local_env_not_shipped.py` checks the image, the tokens and the
refusals to start in CI.

## Tests

```bash
PYTHONPATH=src/backend:. .venv/bin/pytest dev/local/tests
MYPYPATH=src/backend:. .venv/bin/mypy --config-file dev/local/mypy.ini dev/local
npx tsc -p dev/local
```
