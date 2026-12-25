# Email digest

Goal: a daily email to active users with quality new jobs. [email-mockup.html](email-mockup.html) shows what one looks like.

STRATEGY.md sets the bar: an email goes out only when enough new jobs clear a high match-confidence bar, never just because a schedule says it's time.

## When to send (decided 2026-11-28)

- **Who gets it:** everyone who meets all of these:
  - visited in the last 60 days;
  - has a verified email;
  - has saved filters;
  - hasn't unsubscribed, bounced or complained.
- **Verified email:** Google sign-ins count as verified. Email/password sign-ups need Auth0's `email_verified` claim to be true.
- **Which jobs:** jobs that are open in our database, created in our database since that user's last digest (`created_at`, not `first_seen_at`), matching their saved filters (category, level, subcategory, location, keywords), with a web (`http(s)://`) link, and not sent to them before. Open in the database counts as open; there's no re-check.
- **Quality bar:** a job counts only if its category and level have confidence of at least 0.9. If the user filters by subcategory, its main (first) subcategory also needs at least 0.6 (changed from 0.9 on 2026-12-25; see D2 in [PLAN.md](PLAN.md)). A job can also match through its second subcategory, whose own confidence isn't stored or checked. We accepted that on 2026-12-25, so some weaker matches get through.
- **When to send:** when at least 1 job clears the bar (changed from 2 on 2026-12-04). Otherwise nothing goes out that day.
- **Cadence:** at most one email a day, at 5pm CT for everyone. We don't store anyone's timezone.
- **What's in it:** the 10 newest jobs, a "+N more" link to the site, and one-click unsubscribe.

## Done

- **Resend:** the account is set up, and onesecondswe.dev is verified (DKIM, SPF, DMARC). `RESEND_API_KEY` is in Railway.
- **Auth0 email:** Auth0 sends its verification emails through Resend from `no-reply@onesecondswe.dev`, and a test email arrived on 2026-11-28.
- **Login token:** the post-login Action "Add Profile Claims to Access Token" (version 2) puts `email_verified` on the access token.
- **Saving `email_verified`:** the backend stores the token's claim in `users.email_verified` each time the site loads a signed-in user's profile; a token without the claim leaves the stored value alone.

## Rollout

The steps after merge are in [PLAN.md §11](PLAN.md#11-rollout-after-merge): the owner sets `EMAIL_DIGEST_ENABLED=false`, `EMAIL_DIGEST_TEST_RECIPIENTS` (their own address) and `EMAIL_LINK_SECRET` in Railway, creates the Resend webhook and pastes its secret into `RESEND_WEBHOOK_SECRET`, runs admin send-test, lets one 5pm CT run go out with the flag off, then turns the flag on. Done on 2026-12-02; the flag was then removed from the code, so the digest goes to everyone eligible. Addresses and secrets go only in Railway, never in the repo.

## Testing it

- **Locally, end to end:** `src/backend/tools/email_digest_e2e.sh` from the repo root seeds users and jobs, runs the real 5pm task with a fake Resend that saves each email, then clicks, unsubscribes (link and one-click), re-subscribes, posts a signed bounce and runs again, all over real HTTP, and prints PASS or FAIL. See [E2E.md](E2E.md).
- **In CI:** `src/backend/api/tests/test_email_digest_e2e.py` covers the same journey against real Postgres and the real app, with only Resend and PostHog faked.
- **In production, after merge:** `python -m api.cli.email_digest_simulate` (run through `railway ssh`) sends the owner a `[TEST]` digest for any date's 5pm window and can turn daily updates back on. It refuses anyone not in `EMAIL_DIGEST_TEST_RECIPIENTS`, whatever the flag says. See [PROD-CHECK.md](PROD-CHECK.md); the step-by-step runbook is the `email-digest-prod-check` skill.
- **Screenshots** of the Recent Jobs daily email button, off ("Email me new matches") and on ("Emailing you daily"), are in [screenshots/](screenshots/).

## Numbers on 2026-11-28

- 52 people visited in the last 60 days, and 12 of them have saved filters.
- Sign-ups: 312 used Google, so they're verified already. 56 used email and password, and 9 of those are active.
- **qwen's confidence is often below 0.9.** A sample of open San Francisco backend and full-stack jobs scored between 0.5 and 0.9. So the 0.9 bar would drop most jobs until Decider's calibrated confidence is live (PR #407).

## Still open

- **Confidence until Decider is on in prod:** where it comes from.
- **The From address:** `jobs@onesecondswe.dev` (replies welcome) or `no-reply@`.
- **A postal address in the footer:** CAN-SPAM requires one in commercial email. Not checked whether a job digest counts as commercial.
- **Backing off** for people who never click, once click tracking exists.
- **Local send times,** if we start saving each visitor's browser timezone.
