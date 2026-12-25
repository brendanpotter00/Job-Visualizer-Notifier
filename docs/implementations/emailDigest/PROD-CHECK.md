# Email digest: checking it in production

After a deploy, the owner (or an agent) can send the owner's own digest in production and follow it all the way: the email arrives, a click is logged, one-click unsubscribe turns updates off, and resubscribe turns them back on. The tool is a CLI in the backend image. The step-by-step runbook is the `email-digest-prod-check` skill (`.claude/skills/email-digest-prod-check/SKILL.md`).

## Running it

In production, inside the backend container (project `onesecondswe`, environment `production`):

```bash
railway ssh --service Job-Visualizer-Notifier --environment production -- \
  python -m api.cli.email_digest_simulate simulate --date 2026-12-01
```

Locally, from `src/backend`, with the repo root on the path (the image has both under `/app`):

```bash
PYTHONPATH=../.. ../../.venv/bin/python -m api.cli.email_digest_simulate --help
```

It opens its own database connection, as the digest task does. It never imports the FastAPI app or starts a worker.

`railway ssh` needs an SSH key registered with the Railway account (`ssh-keygen -t ed25519`, then `railway ssh keys add`, or https://railway.com/account/ssh-keys). Without one it prints "No SSH keys found".

## `simulate`

```
simulate --date YYYY-MM-DD [--email ADDR | --user-id ID] [--send] [--force]
```

- **`--date`** (required): the America/Chicago date of the 5pm run to simulate. The window is the 24 hours before 5pm that day: it ends at 22:00 UTC in summer (CDT) and 23:00 UTC in winter (CST), and it is always exactly 24 hours, even on a daylight-saving day. Like the real run, the query reaches 2 hours before the window's start (the `created_at` overlap).
- **`--email` / `--user-id`**: whose digest. Leave both out for one line per address in `EMAIL_DIGEST_TEST_RECIPIENTS`; an address with no account gets a `refused` (`unknown_user`) line. With `--send`, that sends to every listed address that has an account, so pass `--user-id` to send to one inbox only.
- **`--send`**: send it. Without it, it's a dry run that writes nothing.
- **`--force`**: send even when fewer than `EMAIL_DIGEST_MIN_JOBS` jobs clear the bar. It never sends with zero jobs.

The jobs come from the real run's own code: the Recent Jobs search built from the saved filters, the same candidate query, both confidence bars, `EMAIL_DIGEST_MAX_JOBS` and the never-resend rule. The window is a fixed 24 hours, as for a first digest; it doesn't start at the account's last digest.

`--send` goes through `deliver_digest`, the same call the admin send-test makes, with the configured Resend sender. The subject starts with `[TEST]` and the row is `test_mode = true`. PostHog gets `email_digest_sent` with `test_mode: true`, as for a send-test. The email's "posted 3h ago" ages, in the subject and on each job, are worked out from the time it's sent, and the dry run's `subject` uses that same moment.

**Any date works.** The window has both ends: a job created after that day's 5pm is never listed, by the dry run or by `--send`, so a send is the jobs the dry run showed. The real run needs no end, because it selects at 5pm and "now" is its end. Whether a job is still open, and whether a real digest has already sent it, are read as of now, so an older date shows fewer jobs. The freshest check is today's date before 5pm CT, or tomorrow's after.

## `resubscribe`

```
resubscribe (--email ADDR | --user-id ID)
```

Turns daily updates back on through the same service call as the Recent Jobs switch (`user_service.change_daily_updates`). A real change stamps `daily_updates_changed_at` and sends PostHog `email_resubscribed` with `source: "cli"`. If updates are already on, it changes nothing and sends nothing.

## Output

One JSON object per line on stdout, one per recipient. Logs go to stderr.

`simulate` prints:

| Field | Meaning |
|---|---|
| `status` | `would_send`, `below_min` or `no_jobs` on a dry run; `sent`, `failed`, `below_min` or `no_jobs` with `--send`; `refused` |
| `reason`, `message` | Why, for a refusal or a skip |
| `dry_run` | `true` without `--send` |
| `run_date`, `window_start`, `window_end` | The simulated run's date and window (UTC) |
| `created_after` | Where the query starts: `window_start` minus the 2-hour overlap |
| `user_id`, `to` | The account, and the address the email goes to, as stored on it. A refusal prints at most the address that was typed: when the account's own address is the reason (`not_a_test_recipient`), `to` is that typed `--email`, or `null` with `--user-id` |
| `subject` | The email's subject, `[TEST]` included |
| `job_count`, `jobs` | The jobs listed: `title`, `company`, `location`, `url`, `confidence`, `subcategory_confidence`, `source_id`, `job_id`, `posted_at`, `created_at` |
| `cleared_count` | Every job in the window that clears the bar (the subject's number) |
| `min_jobs` | `EMAIL_DIGEST_MIN_JOBS`, or 1 with `--force` |
| `send_id`, `resend_message_id` | The `email_digest_sends` row and Resend's id, once sent |
| `eligibility_reasons` | Why the real 5pm run would skip this account today; `[]` means it wouldn't |
| `error` | The error, for a failed send |

`resubscribe` prints `status` (`resubscribed`, `already_subscribed` or `refused`), `user_id`, `to`, `daily_updates_enabled`, `daily_updates_changed_at`, `posthog_event` and `eligibility_reasons`.

**Exit codes:** 0 when everything asked for happened (a dry run counts), 1 when a send failed, 2 when refused, 3 when `--send` sent nothing because too few jobs cleared the bar. With several recipients, the worst one wins, in that order: 2, 1, 3. So with neither `--email` nor `--user-id`, one test recipient without an account makes the exit code 2 even when another line says `sent`: read the lines, not just the code.

## Refusals

A refused line sends nothing and writes nothing for that recipient. Other lines of the same run (no `--email` / `--user-id`) are separate.

- **`not_a_test_recipient`:** the address the email would go to isn't in `EMAIL_DIGEST_TEST_RECIPIENTS`. The daily run goes to everyone eligible, but the CLI never does. The check is on the account's stored address; `--email` is also checked as typed. The account is found with SQL `lower()`, which follows the database's locale and can match an address that differs from the typed one (`İ` lower-cases to a plain `i` in Postgres but not in Python), and that account is refused. The refusal prints the account's `user_id`, never its address.
- **`no_test_recipients`:** `EMAIL_DIGEST_TEST_RECIPIENTS` is empty.
- **`unknown_user`** / **`ambiguous_user`:** no account, or more than one, has that address or id.
- **`suppressed`:** the address bounced or complained before.
- **`not_configured`:** `--send` without `RESEND_API_KEY` or `EMAIL_LINK_SECRET`. A dry run needs neither.

## Why a test send leaves the real run alone

Every rule that protects the real digest skips `test_mode` rows:

- **One real digest a day:** the unique index on `(user_id, run_date)` is partial, `WHERE NOT test_mode`, and `already_sent_today` reads only real rows. A test row never takes the day's slot.
- **The window:** `digest_window_start` reads only real `sent` / `delivered` rows, so a test send doesn't move where tomorrow's window starts.
- **Never resend:** the rule only counts jobs from real digests that weren't `failed`, so the real run still lists the same jobs.
- **The run itself:** the CLI never touches `email_digest_runs`, the row each day's run claims.
- **Metrics:** `metrics.email_clicks_daily` and the admin stats leave out test sends and the clicks on them. `metrics.apply_clicks_weekly` (North Star) doesn't look at `test_mode`, but it leaves out `suspected_bot` clicks, and a `curl` click is one (its user agent is on the scanner list). A real click from the owner's mail app does count there, unless the account is `is_internal`.

A test proves it: after a simulated `--send`, that day's `run_daily_digest` still sends the owner their real digest with the same jobs (`api/tests/test_email_digest_simulate_cli.py`).

Each test send does count toward Resend's daily quota (100 on the free plan), which the real run's cap of 90 assumes it has. One test send per check is plenty.
