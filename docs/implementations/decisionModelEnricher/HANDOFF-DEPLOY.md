# Handoff: deploy the Decider classify engine to prod

## Prompt for the server laptop

Paste this into a Claude Code session on the server laptop, in the JVN repo:

> Read `docs/implementations/decisionModelEnricher/HANDOFF-DEPLOY.md` and PR #407
> (https://github.com/brendanpotter00/Job-Visualizer-Notifier/pull/407, merged into `main`).
> Take the `decider` classify engine all the way to production by following the doc: deploy
> `main` to the prod enricher, put the Perplexity key in the prod `.env.local`, switch
> `classify:engine` to `decider`, and verify. If anything in the doc's rollback triggers
> happens, roll back to the Ollama (qwen) engine as the doc says, and tell me what happened.
> Ask me before any step the doc marks **ask first**.

## What this deploys

PR #407 adds a `decider` classify engine. It labels each job's category, level and subcategories with one call to Perplexity's Decider (`pplx-decider-v1.3`), using the rubric in `src/enricher/decider/rubric.json`. Results and the experiment are in `docs/implementations/expandingSubcategories/RESULTS.md`.

- **Merging and deploying change nothing on their own.** `classify:engine` still defaults to `ollama` (qwen). Decider runs only after the knob is set.
- **Labels only.** A Decider row ships category, level and subcategories, with no tags and `locations: []`. JVN skips the location write when `locations` is empty, so a job's existing locations are kept.
- **Never judged.** `judge-queue` skips rows whose `classify_model` starts with `pplx-decider`.
- **New slugs wait.** When Decider answers with a slug prod doesn't have yet (`ai_research`, `low_level_systems`, or any non-software slug), the row's subcategories stay NULL.
- **Subcategories ship only if `writeback:send_subcategories` is on.** Category and level ship either way.
- **Cost:** about $0.045 per 1,000 jobs, so about $1 a month at today's volume.

## Where the key goes

- **Railway: nothing.** JVN never calls Decider.
- **The prod enricher checkout on this laptop:** add `PERPLEXITY_API_KEY=<key>` to `~/developer/personal/enricher-prod/src/enricher/.env.local`. That file is gitignored and keeps mode 600. Use a key made for prod, and set a spend limit on it in the Perplexity console. Never print, log or commit the key.
- Check that it's there without printing it:
  ```bash
  cd ~/developer/personal/enricher-prod/src/enricher && grep -c '^PERPLEXITY_API_KEY=.\+' .env.local
  ```
  This prints `1` when the key is set.

## Steps

All commands run from the **prod** checkout, `~/developer/personal/enricher-prod/src/enricher`, after `cat .checkout-role` prints `prod`. Read `src/enricher/docs/ENVIRONMENTS.md` before step 2.

1. **Check what prod runs today.**
   ```bash
   git -C ~/developer/personal/enricher-prod describe --tags --always
   uv run python -m job_enricher.cli health
   ```
   Note the ref and the `classify_engine`/`judge_engine`. This is the rollback target.

2. **Deploy `main`.**
   - If prod is still on `enricher-prod-eeff1c9` (the September pin), this is the **first deploy of `main`**. It carries the one-way store v4 migration. **Ask first**, then follow ENVIRONMENTS.md "Deploying `main` for the first time": rehearse the migration, take the `.backup` copy, and deploy with main's script.
   - If prod already runs a `main` ref, `scripts/deploy.sh <main sha>` is enough.

   After the deploy, `cli health` must show the same engines as before, and one tick must close `ok` in `~/Library/Logs/job-enricher.log`.

3. **Add the key** (see above). The worker reads `.env.local` at each tick start, so no restart is needed.

4. **Smoke test against the real API without touching prod data.** Do this from a dev checkout of the merged `main` with the key in its own `.env.local`, not from prod:
   ```bash
   uv run python -m job_enricher.cli decider-run --split holdout --limit 5 --out /tmp/decider-smoke.jsonl
   ```
   It should print `"errors": 0`.

5. **Switch prod to Decider.**
   ```bash
   uv run python -m job_enricher.cli set-classify-engine decider
   uv run python -m job_enricher.cli health    # classify_engine must say decider
   ```
   `decider:model` defaults to `pplx-decider-v1.3`; leave it there. Decider runs in process like ollama, so `enrich:per_tick_limit` (40) caps each tick. A call takes about 0.4 s, so raising it to about 200 with `set-enrich-per-tick-limit 200` is safe if the backlog grows. **Ask first.**

6. **Subcategories.** If `writeback:send_subcategories` is off, Decider's subcategories stay local. Turning it on is runbook step 8 in `src/enricher/docs/RUNBOOK-subcategory-backfill.md` §6, which has its own checks. **Ask first.** While `classify:engine=decider`, `subcategory-backfill` refuses to run. That's expected.

## Verify (first 3 ticks, then daily for a week)

- **The log** (`~/Library/Logs/job-enricher.log`): each tick prints `classify-run: engine=decider ... abandoned=0`, closes `ok`, and pushes metrics.
- **The local store:** new enrichments carry `classify_model` like `pplx-decider-v1.3+r3.…` and `needs_human` 0. Use the CLI or a read-only query, and never write the DB by hand.
- **Prod Postgres** (read-only): for jobs enriched since the switch,
  - `enrichment_category` and `enrichment_level` are set;
  - `enrichment_status` is `done`;
  - `normalization_status` and `job_locations` rows are unchanged from before.
- **Spot-check 20 titles by hand.** Watch the known weak spots: second subcategories, `data_engineering`, and ML/applied scientists vs data scientists.

## Rollback triggers

Roll back to qwen if any of these happens:
- any 401 or 403 from Decider: a bad or revoked key;
- 429s or 5xx that make `abandoned` > 0 for more than 3 ticks in a row;
- a tick closes `status=error` or `drift_suspected` (the mass-nulling breaker);
- write-back failures that weren't there before the switch;
- jobs losing their locations;
- labels that are plainly wrong in the spot-check.

## Rollback to the Ollama (qwen) engine

1. **Switch the engine back.** This is instant: the next tick uses qwen.
   ```bash
   uv run python -m job_enricher.cli set-classify-engine ollama   # or: reset-knob classify:engine
   uv run python -m job_enricher.cli health                       # classify_engine: ollama
   ```
2. **Leave the code deployed** unless the deploy itself is the problem. With the knob back on ollama, the new code behaves like the old. To roll the code back too, run `scripts/deploy.sh <ref from step 1>`. If that crosses the first-`main` deploy, it needs the DB restore in ENVIRONMENTS.md "Rolling it back", with the worker parked, **ask first**.
3. **Jobs Decider already labelled** keep those labels in JVN. Find them locally from `classify_model LIKE 'pplx-decider%'` with a read-only query. **Ask first** before re-labelling any of them with `reenrich`.
4. Report what triggered the rollback, with the log lines and a few example jobs.

## Not in this handoff

- The new subcategory slugs in the backend, frontend and taxonomy: tracker row 5.
- Removing tags from the enricher: tracker row 6.
- Retiring qwen.
