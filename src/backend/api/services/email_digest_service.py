"""The daily email digest run, and the admin send-test (PLAN §3).

``services/email_digest_selection.py`` decides who and which jobs; this module
sends. It renders with ``email_digest_render`` and sends through an injected
:class:`~.email_sender.EmailSender`, so tests use a fake and nothing here
imports the Resend SDK.

THE RUN (:func:`run_daily_digest`)
----------------------------------
1. Guards: without ``RESEND_API_KEY`` or ``EMAIL_LINK_SECRET`` (or no sender),
   or with ``EMAIL_DIGEST_MAX_SENDS_PER_RUN=0`` (the kill switch), log and
   return before anything is written, so fixing the config and pressing admin
   run-now still works the same day.
2. Claim today's ``email_digest_runs`` row (the America/Chicago date):
   ``INSERT … ON CONFLICT (run_date) DO NOTHING RETURNING``. If the row exists,
   another trigger already ran (or is running) today's digest: return. This is
   the guard every path shares (the 22:00 and 23:00 UTC cron ticks, a
   Procrastinate retry, admin run-now), so two runs can never work on the same
   day at once, whatever started them. The Procrastinate task also carries a
   ``lock``, which keeps two cron jobs from even starting together.
3. Everyone eligible (``list_eligible_users``: every D1 rule plus the D7 flag
   gate), in a per-day rotation (a hash of the date and user id) so that, if
   the send cap ever bites, the same users are not always the ones left out.
4. Per user, in its own ``try`` so one failure never stops the run: their Recent
   Jobs search, their window, the candidates and the confidence bar; fewer than
   ``EMAIL_DIGEST_MIN_JOBS`` clearing it means no email (``skipped_below_min``);
   otherwise the newest ``EMAIL_DIGEST_MAX_JOBS`` are recorded, rendered and
   sent (:func:`deliver_digest`), then PostHog ``email_digest_sent``.
5. Stop once ``EMAIL_DIGEST_MAX_SENDS_PER_RUN`` emails have been handed to
   Resend. The cap counts every Resend call, failed ones too, because it is a
   cost cap: it must hold even when Resend is erroring.
6. Write the run's counts and ``done`` (or ``failed`` if the run itself broke).

A run that dies half way (a deploy at 5pm) leaves its row ``running`` and is
not resumed: the rest of that day's users get nothing rather than risk a second
email. That is the trade the README asks for ("at most one email a day").

ALL SQL (and the blocking Resend call) runs in ``asyncio.to_thread``: this code
shares the FastAPI event loop with the API and the Procrastinate workers.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from typing import Any, Literal

from psycopg2.extensions import connection as Connection

from ..config import Settings, settings
from .email_digest_render import (
    DIGEST_TZ,
    TaxonomyLabels,
    load_taxonomy_labels,
    render_digest,
)
from .email_digest_selection import (
    DEFAULT_WINDOW,
    EligibilityVerdict,
    build_user_search_filters,
    digest_window_start,
    list_eligible_users,
    select_digest_candidates,
)
from .email_sender import EmailSender
from .posthog_client import capture_user_event

logger = logging.getLogger(__name__)

# D4: the digest goes out at 5pm in Chicago. Procrastinate's cron is UTC-only,
# so the task is scheduled at 22:00 and 23:00 UTC and acts on whichever tick is
# 17:00 in Chicago that day (22:00 UTC under CDT, 23:00 UTC under CST).
DIGEST_HOUR = 17

# Resend's API allows 2 requests a second by default. One send at a time with
# this gap keeps a 90-email run well under it (about a minute in all).
SEND_INTERVAL_SECONDS = 0.6

# What a send row says between being recorded and Resend accepting the email.
# The row is written as 'failed' first (see deliver_digest), so if the process
# dies mid-send the record already tells the truth: not confirmed sent.
PENDING_ERROR = "pending: recorded before sending; Resend has not accepted it yet"
_MAX_ERROR_CHARS = 500

RunSkipReason = Literal["not_configured", "kill_switch", "already_ran"]
DeliveryStatus = Literal["sent", "failed", "skipped_below_min", "already_sent", "refused"]


def chicago_date(at: datetime) -> date:
    """The America/Chicago calendar date of ``at``: a run's ``run_date``."""
    return at.astimezone(DIGEST_TZ).date()


def is_digest_hour(at: datetime) -> bool:
    """Whether ``at`` falls in the 5pm hour in Chicago (daylight saving included)."""
    return at.astimezone(DIGEST_TZ).hour == DIGEST_HOUR


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# One digest: record, render, send
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DeliveryOutcome:
    """What happened for one user."""

    status: DeliveryStatus
    # Whether Resend was called (what the run's send cap counts).
    attempted_send: bool = False
    send_id: int | None = None
    to_email: str | None = None
    # Jobs listed in the email / jobs that cleared the bar in the window.
    job_count: int = 0
    total_count: int = 0
    dropped_by_confidence: int = 0
    subject: str | None = None
    resend_message_id: str | None = None
    error: str | None = None


def _error_text(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {exc}"
    return text[:_MAX_ERROR_CHARS]


def _safe_rollback(conn: Connection) -> None:
    try:
        conn.rollback()
    except Exception:
        logger.warning("rollback failed on the email digest connection", exc_info=True)


def _record_send(
    conn: Connection,
    *,
    user_id: str,
    to_email: str,
    run_date: date,
    test_mode: bool,
    job_keys: list[tuple[str, str]],
    recorded_at: datetime,
) -> int | None:
    """Write the send row (as not-yet-sent) and its jobs in ONE transaction.

    Returns the new send id, or ``None`` when this user already has a real
    digest for ``run_date`` (the partial unique index; test sends never
    conflict). Commits.
    """
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO email_digest_sends"
            " (user_id, run_date, sent_at, to_email, job_count, status, error, test_mode)"
            " VALUES (%s, %s, %s, %s, %s, 'failed', %s, %s)"
            " ON CONFLICT (user_id, run_date) WHERE NOT test_mode DO NOTHING"
            " RETURNING id",
            (user_id, run_date, recorded_at, to_email, len(job_keys), PENDING_ERROR, test_mode),
        )
        row = cur.fetchone()
        if row is None:
            conn.rollback()
            return None
        send_id = int(row["id"])
        cur.executemany(
            "INSERT INTO email_digest_send_jobs (send_id, source_id, job_id, position)"
            " VALUES (%s, %s, %s, %s)",
            [
                (send_id, source_id, job_id, position)
                for position, (source_id, job_id) in enumerate(job_keys)
            ],
        )
    conn.commit()
    return send_id


def _mark_sent(conn: Connection, send_id: int, message_id: str, sent_at: datetime) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE email_digest_sends SET status = 'sent', resend_message_id = %s,"
            " sent_at = %s, error = NULL WHERE id = %s",
            (message_id, sent_at, send_id),
        )
    conn.commit()


def _mark_failed(conn: Connection, send_id: int, error: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE email_digest_sends SET error = %s WHERE id = %s", (error, send_id)
        )
    conn.commit()


def deliver_digest(
    conn: Connection,
    *,
    user_id: str,
    to_email: str,
    sender: EmailSender,
    run_date: date,
    window_start: datetime,
    min_jobs: int,
    test_mode: bool,
    labels: TaxonomyLabels,
    config: Settings | None = None,
    clock: Callable[[], datetime] | None = None,
    window_end: datetime | None = None,
) -> DeliveryOutcome:
    """Select, record, render and send one user's digest. Blocking; sync.

    The address is the one passed in, which callers read from the user's own
    ``users`` row. It must also pass the D7 gate (flag on, or a test
    recipient), checked here as well as by the eligibility query, so no path
    can email anyone the flag does not allow.

    The window runs from ``window_start`` to now, or to ``window_end`` when
    given (``select_digest_candidates``): the daily run and the admin
    send-test select at the window's end and leave it out; the production
    check CLI replays a 5pm that may have passed and passes that 5pm.

    ORDER, AND WHY. The send row and its jobs are written in one transaction
    BEFORE the email goes out, with status ``failed`` and :data:`PENDING_ERROR`,
    and flipped to ``sent`` (with Resend's id) once Resend accepts it:

    * The row must exist first anyway: every click link carries its send id.
    * "Nobody gets two digests on one day": the row is the claim. The partial
      unique index on (user_id, run_date) refuses a second real row, so no
      second email can follow for that day, whatever happens next.
    * "A failed send is recorded as failed": it already is. If Resend refuses,
      the error is written over the placeholder. If the process dies after
      recording, the row still says failed, which is true as far as we know.
    * The one gap: Resend accepted the email but marking it ``sent`` failed
      (the DB blipped). The email went out and the row says failed. That is
      logged with Resend's id and costs at most a job repeated in a later
      digest (failed rows move neither the window nor the never-resend rule);
      it can never become a second email that day.

    Sending first and recording after would have the opposite gap: a sent
    email with no row, so nothing stops a resend and its clicks have no send to
    belong to. The Resend idempotency key (``email-digest-<send id>``) also
    makes any retry of the same send a no-op at Resend.

    Leaves no transaction open. Raises only for database errors before the
    row is recorded; the caller rolls back and counts the user as failed.
    """
    cfg = config if config is not None else settings
    now_fn = clock if clock is not None else _utcnow
    if not cfg.email_digest_may_send_to(to_email):
        logger.warning(
            "email digest: refusing user %s, address not allowed while the flag is off",
            user_id,
        )
        return DeliveryOutcome(status="refused", to_email=to_email)

    filters = build_user_search_filters(conn, user_id, config=cfg)
    candidates = select_digest_candidates(
        conn,
        user_id,
        filters,
        window_start=window_start,
        window_end=window_end,
        min_confidence=cfg.email_digest_min_confidence,
        limit=cfg.email_digest_max_jobs,
    )
    # select_digest_candidates ran SET LOCAL jit=off and left the read open.
    conn.rollback()
    dropped = candidates.dropped_by_confidence
    if candidates.cleared_count < min_jobs or not candidates.jobs:
        return DeliveryOutcome(
            status="skipped_below_min",
            to_email=to_email,
            total_count=candidates.cleared_count,
            dropped_by_confidence=dropped,
        )

    jobs = candidates.jobs
    send_id = _record_send(
        conn,
        user_id=user_id,
        to_email=to_email,
        run_date=run_date,
        test_mode=test_mode,
        job_keys=[(job.source_id, job.job_id) for job in jobs],
        recorded_at=now_fn(),
    )
    if send_id is None:
        logger.info("email digest: user %s already has a digest for %s", user_id, run_date)
        return DeliveryOutcome(
            status="already_sent", to_email=to_email, dropped_by_confidence=dropped
        )

    base = DeliveryOutcome(
        status="failed",
        send_id=send_id,
        to_email=to_email,
        job_count=len(jobs),
        total_count=candidates.cleared_count,
        dropped_by_confidence=dropped,
    )

    try:
        rendered = render_digest(
            send_id=send_id,
            user_id=user_id,
            jobs=jobs,
            total_count=candidates.cleared_count,
            filters=filters,
            labels=labels,
            window_start=window_start,
            now=now_fn(),
            config=cfg,
            test_mode=test_mode,
        )
    except Exception as exc:
        logger.exception("email digest: rendering failed for send %s", send_id)
        _record_failure(conn, send_id, exc)
        return replace(base, error=_error_text(exc))

    try:
        message_id = sender.send(
            to=to_email,
            subject=rendered.subject,
            html=rendered.html,
            text=rendered.text,
            headers=rendered.headers,
            tags={
                "category": "email_digest",
                "run_date": run_date.isoformat(),
                "test_mode": "true" if test_mode else "false",
            },
            idempotency_key=f"email-digest-{send_id}",
        )
    except Exception as exc:
        logger.exception("email digest: Resend refused send %s", send_id)
        _record_failure(conn, send_id, exc)
        return replace(
            base, attempted_send=True, subject=rendered.subject, error=_error_text(exc)
        )

    try:
        _mark_sent(conn, send_id, message_id, now_fn())
    except Exception:
        _safe_rollback(conn)
        logger.exception(
            "email digest: send %s WENT OUT (Resend id %s) but recording it as sent"
            " failed; the row still says failed",
            send_id,
            message_id,
        )
    return replace(
        base,
        status="sent",
        attempted_send=True,
        subject=rendered.subject,
        resend_message_id=message_id,
    )


def _record_failure(conn: Connection, send_id: int, exc: BaseException) -> None:
    try:
        _mark_failed(conn, send_id, _error_text(exc))
    except Exception:
        _safe_rollback(conn)
        logger.exception("email digest: could not write the error of send %s", send_id)


def _capture_sent(auth0_id: str, outcome: DeliveryOutcome, run_date: date, test_mode: bool) -> None:
    """PostHog ``email_digest_sent`` (never raises; a no-op without PostHog)."""
    capture_user_event(
        "email_digest_sent",
        auth0_id,
        {
            "job_count": outcome.job_count,
            "run_date": run_date.isoformat(),
            "test_mode": test_mode,
            "email_send_id": outcome.send_id,
        },
    )


# ---------------------------------------------------------------------------
# The daily run
# ---------------------------------------------------------------------------


@dataclass
class DigestRunResult:
    """What one trigger of the daily run did. ``ran`` is false when it did nothing.

    For ``already_ran`` the counts are the existing run's, as recorded so far.
    """

    run_date: date
    ran: bool
    skip_reason: RunSkipReason | None = None
    status: str | None = None
    eligible: int = 0
    sent: int = 0
    skipped_below_min: int = 0
    failed: int = 0
    dropped_by_confidence: int = 0
    stopped_at_cap: bool = False
    send_ids: list[int] = field(default_factory=list)


def _claim_run(conn: Connection, run_date: date) -> bool:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO email_digest_runs (run_date) VALUES (%s)"
            " ON CONFLICT (run_date) DO NOTHING RETURNING run_date",
            (run_date,),
        )
        claimed = cur.fetchone() is not None
    conn.commit()
    return claimed


def get_run(conn: Connection, run_date: date) -> dict[str, Any] | None:
    """The ``email_digest_runs`` row for ``run_date``, or ``None``. Read-only."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT run_date, started_at, finished_at, status, eligible, sent,"
            " skipped_below_min, failed, dropped_by_confidence"
            " FROM email_digest_runs WHERE run_date = %s",
            (run_date,),
        )
        row = cur.fetchone()
    conn.rollback()
    return dict(row) if row else None


def _finish_run(conn: Connection, result: DigestRunResult) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE email_digest_runs SET finished_at = now(), status = %s,"
            " eligible = %s, sent = %s, skipped_below_min = %s, failed = %s,"
            " dropped_by_confidence = %s WHERE run_date = %s",
            (
                result.status,
                result.eligible,
                result.sent,
                result.skipped_below_min,
                result.failed,
                result.dropped_by_confidence,
                result.run_date,
            ),
        )
    conn.commit()


def _read_and_release(conn: Connection, fn: Callable[[], Any]) -> Any:
    """Run a read-only helper, then end its transaction (no idle snapshot held)."""
    try:
        return fn()
    finally:
        conn.rollback()


def _rotation(verdicts: list[EligibilityVerdict], run_date: date) -> list[EligibilityVerdict]:
    """A different, deterministic order each day (see the module docstring)."""
    def key(verdict: EligibilityVerdict) -> bytes:
        return hashlib.sha256(f"{run_date.isoformat()}:{verdict.user_id}".encode()).digest()

    return sorted(verdicts, key=key)


def _deliver_for_run(
    conn: Connection,
    verdict: EligibilityVerdict,
    *,
    sender: EmailSender,
    run_date: date,
    labels: TaxonomyLabels,
    config: Settings,
    clock: Callable[[], datetime],
) -> DeliveryOutcome:
    window_start = _read_and_release(
        conn, lambda: digest_window_start(conn, verdict.user_id, now=clock())
    )
    return deliver_digest(
        conn,
        user_id=verdict.user_id,
        to_email=verdict.email,
        sender=sender,
        run_date=run_date,
        window_start=window_start,
        min_jobs=config.email_digest_min_jobs,
        test_mode=False,
        labels=labels,
        config=config,
        clock=clock,
    )


async def run_daily_digest(
    conn: Connection,
    *,
    sender: EmailSender | None,
    run_date: date | None = None,
    config: Settings | None = None,
    clock: Callable[[], datetime] | None = None,
    send_interval: float = SEND_INTERVAL_SECONDS,
) -> DigestRunResult:
    """Run the digest for ``run_date`` (default: today in Chicago). Idempotent per day.

    ``conn`` is used for the whole run, one statement at a time, each in
    ``asyncio.to_thread``. Respects the D7 flag through ``list_eligible_users``
    (and again per send). See the module docstring for the steps.
    """
    cfg = config if config is not None else settings
    now_fn = clock if clock is not None else _utcnow
    day = run_date if run_date is not None else chicago_date(now_fn())

    if sender is None or not cfg.email_sending_configured:
        logger.warning(
            "email digest %s: not sent, RESEND_API_KEY or EMAIL_LINK_SECRET is unset", day
        )
        return DigestRunResult(run_date=day, ran=False, skip_reason="not_configured")
    cap = cfg.email_digest_max_sends_per_run
    if cap == 0:
        logger.warning("email digest %s: not sent, EMAIL_DIGEST_MAX_SENDS_PER_RUN is 0", day)
        return DigestRunResult(run_date=day, ran=False, skip_reason="kill_switch")

    if not await asyncio.to_thread(_claim_run, conn, day):
        existing = await asyncio.to_thread(get_run, conn, day) or {}
        logger.info("email digest %s: already ran (status %s)", day, existing.get("status"))
        return DigestRunResult(
            run_date=day,
            ran=False,
            skip_reason="already_ran",
            status=existing.get("status"),
            eligible=existing.get("eligible", 0),
            sent=existing.get("sent", 0),
            skipped_below_min=existing.get("skipped_below_min", 0),
            failed=existing.get("failed", 0),
            dropped_by_confidence=existing.get("dropped_by_confidence", 0),
        )

    result = DigestRunResult(run_date=day, ran=True, status="running")
    resend_calls = 0
    try:
        labels = await asyncio.to_thread(
            _read_and_release, conn, lambda: load_taxonomy_labels(conn)
        )
        verdicts = await asyncio.to_thread(
            _read_and_release,
            conn,
            lambda: list_eligible_users(conn, now=now_fn(), config=cfg),
        )
        result.eligible = len(verdicts)
        for verdict in _rotation(verdicts, day):
            if resend_calls >= cap:
                result.stopped_at_cap = True
                logger.warning(
                    "email digest %s: stopped at EMAIL_DIGEST_MAX_SENDS_PER_RUN=%d;"
                    " %d eligible users were not processed",
                    day,
                    cap,
                    result.eligible
                    - (result.sent + result.failed + result.skipped_below_min),
                )
                break
            try:
                outcome = await asyncio.to_thread(
                    _deliver_for_run,
                    conn,
                    verdict,
                    sender=sender,
                    run_date=day,
                    labels=labels,
                    config=cfg,
                    clock=now_fn,
                )
            except Exception:
                await asyncio.to_thread(_safe_rollback, conn)
                logger.exception("email digest %s: user %s failed", day, verdict.user_id)
                result.failed += 1
                continue

            result.dropped_by_confidence += outcome.dropped_by_confidence
            if outcome.status == "sent":
                result.sent += 1
                if outcome.send_id is not None:
                    result.send_ids.append(outcome.send_id)
                _capture_sent(verdict.auth0_id, outcome, day, test_mode=False)
            elif outcome.status == "skipped_below_min":
                result.skipped_below_min += 1
            elif outcome.status in ("failed", "refused"):
                result.failed += 1
            if outcome.attempted_send:
                resend_calls += 1
                if send_interval > 0:
                    await asyncio.sleep(send_interval)
        result.status = "done"
    except Exception:
        await asyncio.to_thread(_safe_rollback, conn)
        logger.exception("email digest %s: the run stopped early", day)
        result.status = "failed"

    await asyncio.to_thread(_finish_run, conn, result)
    logger.info(
        "email digest %s %s: eligible=%d sent=%d skipped_below_min=%d failed=%d"
        " dropped_by_confidence=%d",
        day,
        result.status,
        result.eligible,
        result.sent,
        result.skipped_below_min,
        result.failed,
        result.dropped_by_confidence,
    )
    return result


async def run_scheduled_digest(
    timestamp: int,
    *,
    connect: Callable[[], Connection],
    sender: EmailSender | None,
    config: Settings | None = None,
    clock: Callable[[], datetime] | None = None,
    send_interval: float = SEND_INTERVAL_SECONDS,
) -> DigestRunResult | None:
    """The cron entry point: act only on the tick that is 5pm in Chicago.

    ``timestamp`` is the scheduled tick (Unix seconds, UTC) that Procrastinate's
    periodic deferrer passes, so the gate follows the schedule rather than
    when the worker got round to it. ``None`` for the other tick of the day.
    The run is dated by the tick's Chicago date.
    """
    tick = datetime.fromtimestamp(timestamp, tz=timezone.utc)
    if not is_digest_hour(tick):
        logger.info(
            "email digest: tick %s is %s in Chicago, not the %d:00 send",
            tick.isoformat(),
            tick.astimezone(DIGEST_TZ).strftime("%H:%M"),
            DIGEST_HOUR,
        )
        return None
    conn = await asyncio.to_thread(connect)
    try:
        return await run_daily_digest(
            conn,
            sender=sender,
            run_date=chicago_date(tick),
            config=config,
            clock=clock,
            send_interval=send_interval,
        )
    finally:
        try:
            await asyncio.to_thread(conn.close)
        except Exception:
            logger.error("Error closing the email digest connection", exc_info=True)


# ---------------------------------------------------------------------------
# Admin send-test
# ---------------------------------------------------------------------------


class SendTestRefused(Exception):
    """The admin send-test cannot go out. ``code`` says why."""

    def __init__(self, code: Literal["unknown_user", "suppressed", "not_allowed"], message: str):
        super().__init__(message)
        self.code = code


def send_test_digest(
    conn: Connection,
    *,
    user_id: str,
    sender: EmailSender,
    config: Settings | None = None,
    clock: Callable[[], datetime] | None = None,
) -> DeliveryOutcome:
    """Send ``user_id`` their digest now, as a test. Blocking; sync.

    For the admin send-test, which passes the CALLING admin's own user id; the
    address is read from that user's ``users`` row and nothing else, so it can
    never reach anyone else. The search is their saved filters, the window is
    the last 24 hours and a single job is enough. The subject starts
    ``[TEST]`` and the row has ``test_mode = true``, so it is exempt from the
    one-real-digest-a-day index, and neither the window nor the never-resend
    rule counts it: a test never moves or empties the real 5pm digest. The D7
    gate still applies (with the flag off, only test recipients), and a
    suppressed address is refused (it bounced or complained before).
    """
    cfg = config if config is not None else settings
    now_fn = clock if clock is not None else _utcnow
    now = now_fn()
    with conn.cursor() as cur:
        cur.execute(
            "SELECT u.email, u.auth0_id,"
            " EXISTS (SELECT 1 FROM email_suppressions es WHERE es.email = lower(u.email))"
            "   AS suppressed"
            " FROM users u WHERE u.id = %s",
            (user_id,),
        )
        row = cur.fetchone()
        labels = load_taxonomy_labels(conn)
    conn.rollback()
    if row is None:
        raise SendTestRefused("unknown_user", "no users row for the caller")
    email: str = row["email"]
    if row["suppressed"]:
        raise SendTestRefused(
            "suppressed", "your address is suppressed (an earlier bounce or complaint)"
        )
    if not cfg.email_digest_may_send_to(email):
        raise SendTestRefused(
            "not_allowed",
            "EMAIL_DIGEST_ENABLED is off and your address is not in"
            " EMAIL_DIGEST_TEST_RECIPIENTS",
        )
    outcome = deliver_digest(
        conn,
        user_id=user_id,
        to_email=email,
        sender=sender,
        run_date=chicago_date(now),
        window_start=now - DEFAULT_WINDOW,
        min_jobs=1,
        test_mode=True,
        labels=labels,
        config=cfg,
        clock=now_fn,
    )
    if outcome.status == "sent":
        _capture_sent(row["auth0_id"], outcome, chicago_date(now), test_mode=True)
    return outcome


def already_sent_today(conn: Connection, user_id: str, run_date: date) -> bool:
    """Whether ``user_id`` already has a real (non-test) digest row for ``run_date``.

    Any status counts, failed included: the row is the day's claim either way.
    Read-only.
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT EXISTS (SELECT 1 FROM email_digest_sends"
            " WHERE user_id = %s AND run_date = %s AND NOT test_mode) AS sent",
            (user_id, run_date),
        )
        row = cur.fetchone()
    conn.rollback()
    return bool(row and row["sent"])
