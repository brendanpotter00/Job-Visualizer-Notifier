"""The work behind ``python -m api.cli.email_digest_simulate`` (PROD-CHECK.md).

The argument parsing lives in ``email_digest_simulate``; this module is imported
only once the arguments have parsed, because the services below import the
scraper package (``scripts``). The image has it on the path (``/app``), a bare
local shell may not, and ``--help`` should work anywhere.

SIMULATE
--------
Builds one owner's digest as if the 5pm America/Chicago run happened on
``run_date``: the window is the 24 hours before that day's 17:00 Chicago time
(computed in UTC, so a daylight-saving day is still exactly 24 hours, as the
real run's ``now - 24h`` is). It uses the run's own code: the search built
from the saved filters (``build_user_search_filters``), the candidate query and
confidence bar (``select_digest_candidates``), ``EMAIL_DIGEST_MAX_JOBS`` and
``EMAIL_DIGEST_MIN_JOBS``. The real run selects at 5pm, so "now" is its end;
a simulated 5pm may have passed, so the query is also bounded at that 5pm
(``window_end``) and a job created after it is never listed.

``--send`` hands the user to ``deliver_digest`` exactly as the admin send-test
does (``test_mode = true``, a ``[TEST]`` subject, the configured Resend
sender), so the row is exempt from the one-real-digest-a-day index, and
neither ``digest_window_start`` nor the never-resend rule counts it: the real
5pm run still sends the same jobs. ``deliver_digest`` selects again, with the
same code and the same window, both ends, so it sends what the dry run showed
(unless a job closed, or arrived inside a window still open, in between).

THE RECIPIENT GATE
------------------
Every command works only on accounts whose stored address, the one the email
goes to, is in ``EMAIL_DIGEST_TEST_RECIPIENTS``, though the daily run itself goes to
everyone eligible. ``--email`` is checked as typed and then as
stored on the account it finds: SQL ``lower()`` follows the database's locale
and can match an address that Python's lower-casing keeps apart. A refusal
about a stored address prints the ``user_id``, never that address. A
suppressed address is refused too, and ``--send`` needs ``RESEND_API_KEY`` and
``EMAIL_LINK_SECRET``. A refused line only reads: nothing is written or sent
for it. Without ``--email`` / ``--user-id`` every test recipient gets a line of
its own, so one can be refused while another sent.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from typing import Any, Literal

from psycopg2.extensions import connection as Connection

from scripts.shared import database as db

from ..config import Settings
from ..services import posthog_client
from ..services.email_digest_render import DIGEST_TZ, digest_subject, load_taxonomy_labels
from ..services.email_digest_selection import (
    DEFAULT_WINDOW,
    WINDOW_OVERLAP,
    DigestCandidates,
    DigestJob,
    UserSearchFilters,
    build_user_search_filters,
    get_eligibility,
    select_digest_candidates,
)
from ..services.email_digest_service import DIGEST_HOUR, deliver_digest
from ..services.email_sender import EmailSender, resend_sender_from_settings
from ..services.user_service import change_daily_updates

logger = logging.getLogger(__name__)

# Exit codes, worst first when several recipients disagree (see ``exit_code``).
EXIT_OK = 0
EXIT_FAILED = 1  # a send was attempted and failed, or something broke
EXIT_REFUSED = 2  # a safety rule, the configuration or the input said no
EXIT_NOT_SENT = 3  # --send, but too few jobs cleared the bar
_EXIT_PRIORITY = (EXIT_REFUSED, EXIT_FAILED, EXIT_NOT_SENT)

_STATEMENT_TIMEOUT_MS = 60_000

Status = Literal[
    "would_send",
    "below_min",
    "no_jobs",
    "sent",
    "failed",
    "refused",
    "resubscribed",
    "already_subscribed",
]


@dataclass(frozen=True)
class CliResult:
    """One line of output (``payload``, printed as JSON) and its exit code."""

    payload: dict[str, Any]
    exit_code: int


class Refusal(Exception):
    """The command will not act for this recipient. ``reason`` is a stable code."""

    def __init__(
        self,
        reason: str,
        message: str,
        *,
        to: str | None = None,
        user_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message
        self.to = to
        self.user_id = user_id


def exit_code(results: Sequence[CliResult]) -> int:
    """The process exit code: refused, then failed, then not sent, else 0."""
    codes = {result.exit_code for result in results}
    for code in _EXIT_PRIORITY:
        if code in codes:
            return code
    return EXIT_OK


def connect(config: Settings) -> Connection:
    """A connection of its own, the way the digest task opens one."""
    return db.get_connection(
        config.database_url,
        application_name="cli_email_digest_simulate",
        statement_timeout_ms=_STATEMENT_TIMEOUT_MS,
    )


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# The window
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SimulatedWindow:
    """The window the 5pm run on ``run_date`` would use for a first digest.

    ``end`` is that day's 17:00 America/Chicago, the last ``created_at`` the
    query takes; ``start`` is 24 hours earlier. The query reaches
    ``WINDOW_OVERLAP`` before ``start``, exactly as the real run's does. All
    three are UTC.
    """

    run_date: date
    start: datetime
    end: datetime

    @property
    def created_after(self) -> datetime:
        return self.start - WINDOW_OVERLAP


def simulated_window(run_date: date) -> SimulatedWindow:
    """The window for ``run_date``. Subtracts in UTC: a DST day is still 24 hours."""
    end = datetime.combine(run_date, time(DIGEST_HOUR), tzinfo=DIGEST_TZ).astimezone(
        timezone.utc
    )
    return SimulatedWindow(run_date=run_date, start=end - DEFAULT_WINDOW, end=end)


# ---------------------------------------------------------------------------
# Who: only EMAIL_DIGEST_TEST_RECIPIENTS
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Recipient:
    user_id: str
    email: str
    auth0_id: str


def _is_test_recipient(config: Settings, address: str) -> bool:
    return address.strip().lower() in config.email_digest_test_recipient_set


_NOT_A_TEST_RECIPIENT = (
    "only addresses in EMAIL_DIGEST_TEST_RECIPIENTS (the daily run reaches everyone eligible;"
    " this CLI never does)"
)


def _not_a_test_recipient(address: str) -> Refusal:
    """The address the operator typed is not a test recipient."""
    return Refusal("not_a_test_recipient", _NOT_A_TEST_RECIPIENT, to=address)


def _stored_address_not_a_test_recipient(
    user_id: str, *, typed: str | None = None
) -> Refusal:
    """The account's own stored address is not a test recipient.

    That address is someone else's, so the refusal never prints it: ``to`` is
    at most what the operator typed.
    """
    return Refusal(
        "not_a_test_recipient",
        f"{_NOT_A_TEST_RECIPIENT}; this account's stored address is not one",
        to=typed,
        user_id=user_id,
    )


_USERS_BY_EMAIL = "SELECT id, email, auth0_id FROM users WHERE lower(email) = lower(%s)"
_USERS_BY_ID = "SELECT id, email, auth0_id FROM users WHERE id = %s"


def _find_users(conn: Connection, query: str, value: str) -> list[Recipient]:
    with conn.cursor() as cur:
        cur.execute(query, (value,))
        rows = cur.fetchall()
    conn.rollback()
    return [Recipient(user_id=r["id"], email=r["email"], auth0_id=r["auth0_id"]) for r in rows]


def _by_email(conn: Connection, config: Settings, address: str) -> Recipient:
    if not _is_test_recipient(config, address):
        raise _not_a_test_recipient(address)
    matches = _find_users(conn, _USERS_BY_EMAIL, address.strip())
    if not matches:
        raise Refusal("unknown_user", "no account has this address", to=address)
    if len(matches) > 1:
        raise Refusal("ambiguous_user", "several accounts share this address", to=address)
    # The gate is on the address the email would go to, the account's own, not
    # on what was typed: SQL lower() follows the database's locale and can match
    # an address that Python's lower-casing (the test-recipient set's) keeps apart.
    if not _is_test_recipient(config, matches[0].email):
        raise _stored_address_not_a_test_recipient(matches[0].user_id, typed=address)
    return matches[0]


def _by_user_id(conn: Connection, config: Settings, user_id: str) -> Recipient:
    matches = _find_users(conn, _USERS_BY_ID, user_id)
    if not matches:
        raise Refusal("unknown_user", "no account has this id", user_id=user_id)
    # The gate is on the address the email would go to: the account's own.
    if not _is_test_recipient(config, matches[0].email):
        raise _stored_address_not_a_test_recipient(user_id)
    return matches[0]


def _recipients(
    conn: Connection, config: Settings, *, email: str | None, user_id: str | None
) -> list[Recipient | Refusal]:
    """The accounts to act on: the one named, or every test recipient's account."""
    if not config.email_digest_test_recipient_set:
        return [Refusal("no_test_recipients", "EMAIL_DIGEST_TEST_RECIPIENTS is empty")]
    lookups: list[tuple[Callable[[Connection, Settings, str], Recipient], str]]
    if email is not None:
        lookups = [(_by_email, email)]
    elif user_id is not None:
        lookups = [(_by_user_id, user_id)]
    else:
        lookups = [(_by_email, address) for address in sorted(config.email_digest_test_recipient_set)]
    found: list[Recipient | Refusal] = []
    for lookup, value in lookups:
        try:
            found.append(lookup(conn, config, value))
        except Refusal as refusal:
            found.append(refusal)
    return found


# ---------------------------------------------------------------------------
# Which jobs
# ---------------------------------------------------------------------------


def _select_in_window(
    conn: Connection,
    user_id: str,
    filters: UserSearchFilters,
    window: SimulatedWindow,
    *,
    config: Settings,
) -> DigestCandidates:
    """The run's own selection for ``window``, both ends. Read-only; ends its transaction."""
    candidates = select_digest_candidates(
        conn,
        user_id,
        filters,
        window_start=window.start,
        window_end=window.end,
        min_confidence=config.email_digest_min_confidence,
        min_subcategory_confidence=config.email_digest_min_subcategory_confidence,
        limit=config.email_digest_max_jobs,
    )
    conn.rollback()
    return candidates


def _job_payload(job: DigestJob) -> dict[str, Any]:
    return {
        "title": job.title,
        "company": job.company_name,
        "company_id": job.company_id,
        "location": job.location,
        "url": job.url,
        "confidence": job.classify_confidence,
        "subcategory_confidence": job.subcategory_confidence,
        "source_id": job.source_id,
        "job_id": job.job_id,
        "posted_at": job.posted_at,
        "created_at": job.created_at,
    }


def _recorded_jobs(
    conn: Connection, send_id: int, known: Sequence[DigestJob]
) -> list[dict[str, Any]]:
    """The jobs the send recorded, in the email's order. Read-only."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT source_id, job_id FROM email_digest_send_jobs"
            " WHERE send_id = %s ORDER BY position",
            (send_id,),
        )
        keys = [(row["source_id"], row["job_id"]) for row in cur.fetchall()]
    conn.rollback()
    by_key = {(job.source_id, job.job_id): job for job in known}
    if keys != [(job.source_id, job.job_id) for job in known]:
        logger.warning(
            "send %s recorded different jobs than the simulation selected"
            " (a job arrived in between); the output lists what was sent",
            send_id,
        )
    return [
        _job_payload(by_key[key]) if key in by_key else {"source_id": key[0], "job_id": key[1]}
        for key in keys
    ]


# ---------------------------------------------------------------------------
# simulate
# ---------------------------------------------------------------------------


def _blank(command: str, **fields: Any) -> dict[str, Any]:
    """Every key the command prints, so each line has the same shape."""
    payload: dict[str, Any] = {"command": command, "status": None, "reason": None, "message": None}
    if command == "simulate":
        payload.update(
            dry_run=None,
            run_date=None,
            window_start=None,
            window_end=None,
            created_after=None,
            user_id=None,
            to=None,
            subject=None,
            job_count=0,
            cleared_count=0,
            min_jobs=None,
            jobs=[],
            send_id=None,
            resend_message_id=None,
            eligibility_reasons=None,
            error=None,
        )
    else:
        payload.update(
            user_id=None,
            to=None,
            daily_updates_enabled=None,
            daily_updates_changed_at=None,
            posthog_event=None,
            eligibility_reasons=None,
        )
    payload.update(fields)
    return payload


def _refused(base: dict[str, Any], refusal: Refusal) -> CliResult:
    payload = dict(base)
    payload.update(status="refused", reason=refusal.reason, message=refusal.message)
    if refusal.to is not None:
        payload["to"] = refusal.to
    if refusal.user_id is not None:
        payload["user_id"] = refusal.user_id
    logger.warning("refused (%s): %s", refusal.reason, refusal.message)
    return CliResult(payload, EXIT_REFUSED)


def _simulate_one(
    conn: Connection,
    recipient: Recipient,
    window: SimulatedWindow,
    base: dict[str, Any],
    *,
    send: bool,
    force: bool,
    config: Settings,
    sender: EmailSender | None,
    now: datetime,
) -> CliResult:
    payload = dict(base, user_id=recipient.user_id, to=recipient.email)
    verdict = get_eligibility(conn, recipient.user_id, now=now)
    conn.rollback()
    if verdict is None:
        return _refused(payload, Refusal("unknown_user", "the account no longer exists"))
    if "suppressed" in verdict.reasons:
        return _refused(
            payload,
            Refusal("suppressed", "this address is suppressed (an earlier bounce or complaint)"),
        )
    # Why the real 5pm run would skip this account today ([] = it would not).
    payload["eligibility_reasons"] = list(verdict.reasons)

    labels = load_taxonomy_labels(conn)
    filters = build_user_search_filters(conn, recipient.user_id, config=config)
    conn.rollback()
    selection = _select_in_window(conn, recipient.user_id, filters, window, config=config)
    min_jobs = 1 if force else config.email_digest_min_jobs
    count = selection.cleared_count
    payload.update(
        min_jobs=min_jobs,
        cleared_count=count,
        job_count=len(selection.jobs),
        jobs=[_job_payload(job) for job in selection.jobs],
        # What --send would use: the admin send-test's [TEST] subject.
        subject=(
            digest_subject(
                count,
                max(job.posted_at for job in selection.jobs),
                # The send renders at this same moment, so the two agree.
                now,
                test_mode=True,
            )
            if selection.jobs
            else None
        ),
    )
    # None when enough jobs clear the bar, else why not.
    enough: Status | None = (
        None if count >= min_jobs else ("no_jobs" if count == 0 else "below_min")
    )

    if not send:
        payload["status"] = enough or "would_send"
        return CliResult(payload, EXIT_OK)
    if enough is not None:
        payload.update(
            status=enough,
            message=f"{count} job(s) cleared the bar; sending needs {min_jobs}"
            + ("" if force or count == 0 else " (--force sends one)"),
        )
        return CliResult(payload, EXIT_NOT_SENT)
    if sender is None:  # the caller checked the configuration; belt and braces
        return _refused(payload, Refusal("not_configured", "RESEND_API_KEY is not set"))

    outcome = deliver_digest(
        conn,
        user_id=recipient.user_id,
        to_email=recipient.email,
        sender=sender,
        run_date=window.run_date,
        window_start=window.start,
        window_end=window.end,
        min_jobs=min_jobs,
        test_mode=True,
        labels=labels,
        config=config,
        clock=lambda: now,
    )
    payload.update(
        send_id=outcome.send_id,
        resend_message_id=outcome.resend_message_id,
        error=outcome.error,
    )
    if outcome.subject is not None:
        payload["subject"] = outcome.subject
    if outcome.status == "sent" and outcome.send_id is not None:
        # The admin send-test's event, the same properties.
        posthog_client.capture_user_event(
            "email_digest_sent",
            recipient.auth0_id,
            {
                "job_count": outcome.job_count,
                "run_date": window.run_date.isoformat(),
                "test_mode": True,
                "email_send_id": outcome.send_id,
            },
        )
        jobs = _recorded_jobs(conn, outcome.send_id, selection.jobs)
        payload.update(status="sent", job_count=len(jobs), jobs=jobs)
        logger.info("sent test digest %s (Resend id %s)", outcome.send_id, outcome.resend_message_id)
        return CliResult(payload, EXIT_OK)
    if outcome.status == "skipped_below_min":
        # Jobs went away between the two selections.
        payload.update(status="below_min", job_count=0, jobs=[])
        return CliResult(payload, EXIT_NOT_SENT)
    payload.update(status="failed", message=f"deliver_digest said {outcome.status}")
    return CliResult(payload, EXIT_FAILED)


def simulate(
    conn: Connection,
    *,
    run_date: date,
    email: str | None,
    user_id: str | None,
    send: bool,
    force: bool,
    config: Settings,
    now: datetime | None = None,
) -> list[CliResult]:
    """``simulate``: one result per recipient. See the module docstring."""
    at = now if now is not None else _utcnow()
    window = simulated_window(run_date)
    base = _blank(
        "simulate",
        dry_run=not send,
        run_date=run_date,
        window_start=window.start,
        window_end=window.end,
        created_after=window.created_after,
    )
    if send and not config.email_sending_configured:
        return [
            _refused(
                base,
                Refusal(
                    "not_configured",
                    "--send needs RESEND_API_KEY and EMAIL_LINK_SECRET",
                ),
            )
        ]
    sender = resend_sender_from_settings(config) if send else None

    results: list[CliResult] = []
    for target in _recipients(conn, config, email=email, user_id=user_id):
        if isinstance(target, Refusal):
            results.append(_refused(base, target))
            continue
        try:
            results.append(
                _simulate_one(
                    conn,
                    target,
                    window,
                    base,
                    send=send,
                    force=force,
                    config=config,
                    sender=sender,
                    now=at,
                )
            )
        except Refusal as refusal:
            conn.rollback()
            results.append(
                _refused(dict(base, user_id=target.user_id, to=target.email), refusal)
            )
        except Exception as exc:
            conn.rollback()
            logger.exception("simulate failed for user %s", target.user_id)
            payload = dict(base, user_id=target.user_id, to=target.email)
            payload.update(status="failed", error=f"{type(exc).__name__}: {exc}"[:500])
            results.append(CliResult(payload, EXIT_FAILED))
    return results


# ---------------------------------------------------------------------------
# resubscribe
# ---------------------------------------------------------------------------


def resubscribe(
    conn: Connection,
    *,
    email: str | None,
    user_id: str | None,
    config: Settings,
    now: datetime | None = None,
) -> list[CliResult]:
    """``resubscribe``: turn daily updates back on, as the Recent Jobs toggle does.

    Goes through ``user_service.change_daily_updates`` (the toggle's own
    path), so a real change stamps ``daily_updates_changed_at`` and captures
    ``email_resubscribed`` with ``source: "cli"``; an account already on is
    left alone and captures nothing. Test recipients only.
    """
    base = _blank("resubscribe")
    [target] = _recipients(conn, config, email=email, user_id=user_id)
    if isinstance(target, Refusal):
        return [_refused(base, target)]
    outcome = change_daily_updates(
        conn, target.user_id, True, distinct_id=target.auth0_id, source="cli"
    )
    payload = dict(base, user_id=target.user_id, to=target.email)
    if outcome == "no_user":
        return [_refused(payload, Refusal("unknown_user", "the account no longer exists"))]
    with conn.cursor() as cur:
        cur.execute(
            "SELECT daily_updates_enabled, daily_updates_changed_at FROM users WHERE id = %s",
            (target.user_id,),
        )
        row = cur.fetchone()
    verdict = get_eligibility(conn, target.user_id, now=now if now is not None else _utcnow())
    conn.rollback()
    payload.update(
        status="resubscribed" if outcome == "changed" else "already_subscribed",
        daily_updates_enabled=bool(row["daily_updates_enabled"]) if row else None,
        daily_updates_changed_at=row["daily_updates_changed_at"] if row else None,
        posthog_event="email_resubscribed" if outcome == "changed" else None,
        eligibility_reasons=list(verdict.reasons) if verdict else None,
    )
    return [CliResult(payload, EXIT_OK)]


# ---------------------------------------------------------------------------
# PostHog: started here (the app's lifespan does not run), flushed before exit
# ---------------------------------------------------------------------------


def start_posthog(config: Settings) -> None:
    """Start the PostHog client the app would, unless one is already there."""
    if posthog_client.get_posthog() is None and config.posthog_project_token:
        posthog_client.init_posthog(config.posthog_project_token, config.posthog_host)


def flush_posthog() -> None:
    """Send every queued event and stop the client's thread. Never raises.

    The SDK sends from a background thread; a process that exits without this
    can drop the events it captured.
    """
    client = posthog_client.get_posthog()
    if client is None:
        return
    try:
        client.shutdown()
    except Exception:
        logger.warning("PostHog flush failed; events may be lost", exc_info=True)
