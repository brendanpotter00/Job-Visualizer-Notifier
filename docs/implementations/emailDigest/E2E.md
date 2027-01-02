# Email digest: local end-to-end run

One command recreates a whole digest cycle on your laptop and says PASS or FAIL: seed users and jobs, run the real 5pm task, then click, unsubscribe, re-subscribe, bounce and run again over real HTTP.

```bash
e2e/run.sh email-digest
```

Run it from the repo root. It takes about 15 seconds; 10 of those are a deliberate wait (step 5a). It exits 0 when every check passes, 1 when any fails, and 2 when it could not run. `./local check` runs it when the digest's files change.

## Before you run it

Docker running. The rest is installed by `./local` ([LOCAL-SETUP.md](../../LOCAL-SETUP.md)).

No secrets are needed. Each run makes up its own `EMAIL_LINK_SECRET`, `RESEND_WEBHOOK_SECRET` and a dummy `RESEND_API_KEY`, and never prints or saves them. Nothing talks to Resend, PostHog, Auth0 or production.

## What it does and checks

1. **Database.** `dev/local/e2e.py` makes a new one for this run, from this branch's migrations. The tool refuses any other, checks that there is one Alembic head and that the database is at it, and runs the boot-time company seeds.
2. **Seed.** Five `@example.com` users, each with saved Recent Jobs filters written by the real `upsert_saved_filters`:
   - alice: should get 3 jobs.
   - bob: only 1 job clears the confidence bar, which is enough, so he gets it; the next day he has nothing new and is skipped.
   - carol: meets every rule, so she gets her digest too (there is no test-recipient gate on the run any more).
   - dave: an `auth0|` user who isn't verified.
   - erin: a `google-oauth2|` user, so verified.

   The jobs sit on both sides of every rule: category and level confidence above and below 0.9, subcategory confidence above and below 0.6 (which only counts when the user filters by subcategory), inside and outside the window, OPEN and CLOSED, and an http(s) or a relative URL. Each job and user in the runner has a short note saying why it should or shouldn't go out.
3. **The 5pm run.** Calls the real Procrastinate task in `tasks/send_email_digest.py` (the runner leaves `EMAIL_DIGEST_TEST_RECIPIENTS` unset, so a developer's env cannot leak in):
   - The other cron tick (16:00 or 18:00 in Chicago) does nothing.
   - The 17:00 tick sends exactly to alice, carol and erin, with the expected subjects (the next day: carol and erin; alice bounced).
   - Their job links are signed: the runner checks the HMAC itself, the way PLAN §6 describes it. The links point at the expected jobs, newest first.
   - The emails have both `List-Unsubscribe` headers (RFC 8058) and no email address in any link.
   - The rows in `email_digest_runs`, `email_digest_sends` and `email_digest_send_jobs` match.

   The expected values are worked out by hand from README.md's rules, not read from the code.
4. **Backend.** Starts the real FastAPI app with uvicorn on `127.0.0.1`, inside the runner's process, and checks `GET /health`.
5. Against that backend, over HTTP:
   - **a. Click.** The first job link returns a 302 to the job's URL and writes a `job_apply_clicks` row with `email_send_id`. A click within 10 s of the send is flagged `suspected_bot`, so the runner waits past 10 s for a second, human click. Also checked: HEAD logs nothing; a forged or badly signed token redirects home; a job closed since the send still redirects (D6).
   - **b. Unsubscribe.** GET on the footer link shows the confirm page and changes nothing. The RFC 8058 one-click POST (`List-Unsubscribe=One-Click`) to the `List-Unsubscribe` URL turns daily updates off and stamps `daily_updates_changed_at`. A forged token gets a 400.
   - **c. Re-subscribe.** `PUT /api/users/email-preferences` turns them back on and moves `changed_at` forward; without a token it's a 401. `GET` reports carol, dave and erin as expected.
   - **d. Bounce.** A Resend `email.bounced` webhook signed the way Svix documents it suppresses alice's address and marks her send `bounced`. A wrong signature gets a 400 and writes nothing; a replay changes nothing.
   - **e. Same-day rerun.** A second run on the same Chicago day is a no-op (`already_ran`): no new emails or rows, even though new jobs now match erin.
   - **f. Next day.** The next day's run emails only erin, with only the new jobs. Alice, whose address bounced, gets nothing although new jobs match her.
6. **Summary.** Prints the summary, stops the backend, and leaves the database so you can look around (its address: `./local env --section email-digest`).

The PostHog events (`email_digest_sent`, `job_apply_clicked`, `email_unsubscribed`, `email_resubscribed`) are checked too, through a fake PostHog client.

## Where the output goes

`e2e/email-digest/artifacts/<timestamp>/`, which Git ignores.

- `index.html`: the emails the fake Resend received.
- `emails/NN-<to>.html`, `.txt`, `.json`: each email. The `.json` holds the to, from, subject, headers, tags and idempotency key.
- `posthog-events.jsonl`, `backend.log`, `summary.json` (every check), and `runner-errors.log` if a step crashed.

To see a saved email:

```bash
open e2e/email-digest/artifacts/<timestamp>/index.html
```

Or open any `emails/*.html` file directly. Logos and links point at `PUBLIC_SITE_URL` (`https://onesecondswe.dev` by default). The links are signed with the run's throwaway secret, so clicking one lands on the site's home page.

The run turns on the `X-Internal-Key` gate as production has it, sends the key only where the Vercel proxy would, and checks that the email routes work without it.

## Known limits

- **Auth is overridden.** The backend has no local login bypass. Uvicorn runs inside the runner, and only JWT validation (`get_optional_user`) is replaced: a random per-run bearer token maps to a seeded user. `get_current_user` and the routes run unchanged, so a missing token is still a 401.
- **Resend is fake.** An `EmailSender` writes files instead of calling Resend, so `ResendEmailSender` itself isn't run here; `test_email_sender.py` covers it. The `from` in the saved `.json` is `EMAIL_FROM`, the address the real sender would use.
- **The backend's boot is cut down.** The app's lifespan is swapped for one that only opens the database pool. The real one would also start the Procrastinate workers (including the real 5pm cron, with a real Resend sender), the auto-scraper and the watchdogs. The runner calls the 5pm task directly instead, as the worker would.
- **Vercel isn't running.** `/c/` and `/u/` links are mapped to `/api/email/{c,u}/` using the rewrites in `vercel.json`, which the runner reads.
- **The clock is real.** Only the cron tick is chosen: today's 17:00 in Chicago, and tomorrow's for 5f. Windows, `sent_at` and the 10 s scanner rule use the real time.
