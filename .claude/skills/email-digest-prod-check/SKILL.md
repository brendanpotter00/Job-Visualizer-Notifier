---
name: email-digest-prod-check
description: Check the daily email digest end to end in production, on the owner's own inbox, after a digest change is merged and deployed. Sends one [TEST] digest with the backend's simulate CLI (railway ssh), finds it in Gmail, checks its jobs and links against the CLI's output, follows one click link, does the RFC 8058 one-click unsubscribe, checks Postgres and PostHog, then resubscribes. Use when asked to "check the email digest in prod", "test the digest after deploy", "send me a test digest", or "verify unsubscribe in prod".
---

# Email digest prod check

Run this after the digest PR (or any later digest change) is merged and Railway has deployed it. The tool is `python -m api.cli.email_digest_simulate`, in the backend image. Its flags, JSON fields, exit codes and refusals are in `docs/implementations/emailDigest/PROD-CHECK.md`; read that first if anything below surprises you.

## Rules

1. **The owner's own inbox only.** The CLI works only on accounts whose address is in `EMAIL_DIGEST_TEST_RECIPIENTS`. Only step 1's first dry run leaves `--email` / `--user-id` out, so the CLI finds the owner's account itself. Every command after it passes `--user-id <the owner's user_id>`, so a list that also holds other addresses (a test account, a teammate) never gets an email or a change from this check. Never use `--email`, never try to reach anyone else, and never write the owner's address into a file, commit, PR, ClickUp task or message: the CLI finds it, and Gmail search doesn't need it.
2. **Never change Railway variables.** No `railway variables --set`, no Railway MCP variable writes, no redeploys. If the CLI refuses with `not_configured` or `no_test_recipients`, stop and tell the owner what's missing.
3. **Never print secrets.** Don't run `env`, `printenv` or `railway variables` against production, and don't echo `RESEND_API_KEY`, `EMAIL_LINK_SECRET` or `RESEND_WEBHOOK_SECRET`. Treat the `/c/` and `/u/` links as private too (an unsubscribe link turns the owner's email off): use them in the curl commands, never paste them into a PR, task or chat.
4. **The prod Postgres MCP is read-only.** `mcp__postgres-prod__query` runs `SELECT`s only. The only writes in this runbook are the CLI's (one test send, one resubscribe) and the two HTTP requests (one click, one unsubscribe). PostHog is read-only too.
5. **Leave the subscription as you found it.** Step 5 runs only if the owner's daily updates are on just before it (step 5 checks). Once step 5 has run, or might have, step 7 runs, even if a check failed or you are stopping early. If updates were already off, skip steps 5 to 7: resubscribing would undo the owner's own choice.
6. **One `--send` per check.** Each test email counts toward Resend's daily quota (100), which the real 5pm run also needs.
7. **Don't work around a refusal.** Report the CLI's `reason` and `message` and stop. Don't change the owner's saved filters to make jobs appear.

## Identifiers

- Railway: project `onesecondswe`, environment `production`, service `Job-Visualizer-Notifier`. Check `railway status` shows that project; otherwise add `--project <its id>` to the commands below.
- Site: `https://onesecondswe.dev`. Sender: `jobs@onesecondswe.dev`. PostHog project `483508`.
- Below, `SIM` stands for:

  ```bash
  railway ssh --service Job-Visualizer-Notifier --environment production -- python -m api.cli.email_digest_simulate
  ```

## Step 0: the deploy has the CLI

`railway ssh` needs an SSH key registered with the owner's Railway account. If `SIM --help` prints "No SSH keys found", stop and ask the owner to run `ssh-keygen -t ed25519` and `railway ssh keys add` themselves (or add one at https://railway.com/account/ssh-keys). Don't create or register a key yourself: it is an access credential.

The Railway deployment for the merge must be `SUCCESS` (the `smoke-test-deployed` skill covers waiting for it). Then:

```bash
SIM --help
```

It must exit 0 and list `simulate` and `resubscribe`.

## Step 1: dry run, then send

Pick the date: today's America/Chicago date if it's before 5pm there, else tomorrow's. That is the freshest window; an older date works too, but it lists only jobs still open and not yet sent in a real digest.

```bash
TZ=America/Chicago date '+%F %H:%M'
SIM simulate --date YYYY-MM-DD
```

This first dry run prints one JSON line per address in `EMAIL_DIGEST_TEST_RECIPIENTS`. Find the owner's line: the only line with a `user_id`, or, if several have one, ask the owner which `user_id` is theirs (don't guess). A `refused` line with `unknown_user` only means that listed address has no account. It makes the exit code 2, which is fine here as long as the owner's line is there. From now on, pass `--user-id <user_id>` to every `SIM` command; rerun the dry run that way to get a clean exit 0 if you like.

On the owner's line expect `"status": "would_send"`. Note `user_id`, `subject`, `cleared_count`, `jobs` and `eligibility_reasons`.

- `below_min` with `cleared_count` 1: add `--force` to the send.
- `no_jobs`: nothing new matches the owner's filters in that window. Stop and report it; nothing was sent, so there's nothing to restore.
- `refused`: stop and report `reason` and `message`.
- `eligibility_reasons` not empty: the real 5pm run would skip the owner today. That doesn't block the check, but report it. If it holds `daily_updates_off`, the owner has turned daily updates off: run steps 2 to 4, skip 5 to 7 (rule 5), and report that.

Then send, to the owner's account only:

```bash
SIM simulate --date YYYY-MM-DD --user-id <user_id> --send        # add --force only as above
```

Expect one line, `"status": "sent"`, and exit 0. Keep `send_id`, `resend_message_id`, `subject`, `user_id` and `jobs` for the next steps. Exit 1 (`failed`) means Resend refused it: report `error` and stop.

## Step 2: find it in Gmail

With the Gmail MCP (`search_threads`, then `get_thread` / `get_message`), search:

```
from:jobs@onesecondswe.dev subject:"<subject from the CLI>" newer_than:1d
```

Take the newest match. Delivery can take a minute: retry every 20 seconds for about 2 minutes. Then try `in:anywhere` (spam). Not there after that is a FAIL: report the `resend_message_id`.

## Step 3: the email matches the CLI

- The subject equals the CLI's `subject`, `[TEST]` included.
- The jobs, in order, have the CLI's `jobs` titles and companies, and the headline counts `cleared_count` new jobs.
- Each job's View link and title link is `https://onesecondswe.dev/c/<token>`. "See all your matches" goes to `/jobs?utm_source=email&utm_medium=digest`, and "Edit your filters" to `/saved-filters?…`.
- The headers include `List-Unsubscribe: <https://onesecondswe.dev/u/<token>>` and `List-Unsubscribe-Post: List-Unsubscribe=One-Click`. Read them from `get_message`; if the MCP hides headers, use the footer's Unsubscribe link, which is the same URL.

## Step 4: one click

Take the first job's `/c/` link. Use a GET (a HEAD logs nothing):

```bash
curl -s -o /dev/null -w '%{http_code} %{redirect_url}\n' '<the /c/ link>'
```

Expect `302` and the first job's `url` from the CLI output. After about 5 seconds (the click is logged after the redirect):

```sql
SELECT surface, email_send_id, source_id, job_id, suspected_bot,
       EXTRACT(EPOCH FROM now() - clicked_at)::int AS seconds_ago
FROM job_apply_clicks
WHERE email_send_id = <send_id>;
```

Expect one row: `surface = 'email'`, the first job's `source_id` / `job_id`, and `suspected_bot = true`. That last part is expected: curl's user agent is on the scanner list, which keeps this check out of the North Star numbers.

## Step 5: one-click unsubscribe (RFC 8058)

First run step 6's SQL. It must show `daily_updates_enabled = true`. If it shows `false`, the owner has turned daily updates off: skip steps 5 to 7 (rule 5), and report `unsubscribe` and `resubscribe` as skipped because updates were already off.

Then POST to the `List-Unsubscribe` URL, the way Gmail's own button does:

```bash
curl -s -o /dev/null -w '%{http_code}\n' -X POST -d 'List-Unsubscribe=One-Click' '<the /u/ link>'
```

Expect `200`. From here on, step 7 must run.

## Step 6: unsubscribed, in Postgres and PostHog

```sql
SELECT daily_updates_enabled, auth0_id,
       EXTRACT(EPOCH FROM now() - daily_updates_changed_at)::int AS changed_seconds_ago
FROM users
WHERE id = '<user_id>';
```

Expect `daily_updates_enabled = false` and `changed_seconds_ago` of a few minutes at most. Use `EXTRACT(EPOCH …)` as here, never `AT TIME ZONE` (root `AGENTS.md`, gotcha 8).

Then, with the PostHog MCP, a HogQL query on project 483508 (`distinct_id` is the `auth0_id` above):

```sql
SELECT event, properties.source, properties.surface, properties.test_mode,
       properties.email_send_id, properties.suspected_bot, timestamp
FROM events
WHERE distinct_id = '<auth0_id>'
  AND timestamp > now() - INTERVAL 2 HOUR
  AND event IN ('email_digest_sent', 'job_apply_clicked', 'email_unsubscribed', 'email_resubscribed')
ORDER BY timestamp
```

Expect `email_digest_sent` (`test_mode` true, this `send_id`), `job_apply_clicked` (`surface` email, `suspected_bot` true) and `email_unsubscribed` (`source` `one_click`). Events can take a minute or two to show up: retry before calling it missing.

## Step 7: resubscribe (whenever step 5 ran)

Run this whenever step 5's POST was sent, or might have been. Never run it when step 5 was skipped because updates were already off.

```bash
SIM resubscribe --user-id <user_id>
```

Expect `"status": "resubscribed"` and exit 0. (`already_subscribed` means step 5 never turned updates off; report that as a step 5 failure.) Re-run the step 6 SQL: `daily_updates_enabled = true`, and `changed_seconds_ago` reset to a few seconds. Re-run the HogQL: a new `email_resubscribed` with `source` `cli`.

If `railway ssh` itself fails here, tell the owner right away to turn daily emails back on from the Recent Jobs page (the button reads "Email me new matches" while off and "Emailing you daily" while on).

## Step 8: report

```
EMAIL DIGEST PROD CHECK: PASS | FAIL
send:        send_id=<id> resend=<resend_message_id> jobs=<job_count>/<cleared_count> forced=<yes|no>
gmail:       found | missing (searched <n> times)
contents:    subject, jobs and links match | <what differs>
click:       302 to the job url, row logged (suspected_bot=true) | <what failed>
unsubscribe: 200, daily_updates_enabled=false, email_unsubscribed(one_click) | skipped (updates were already off) | <what failed>
resubscribe: resubscribed, daily_updates_enabled=true, email_resubscribed(cli) | skipped (updates were already off) | <what failed>
```

Leave out the owner's address, the tokens and the links. Nothing needs cleaning up: the check leaves one `test_mode` send, one `suspected_bot` click and two `daily_updates_changed_at` stamps, all of which the real run and the metrics already ignore or expect.
