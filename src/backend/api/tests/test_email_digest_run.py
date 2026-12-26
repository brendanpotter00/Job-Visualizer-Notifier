"""The daily digest run, the 5pm gate, and the admin helpers (PLAN §3, §5).

Real Postgres (the ``db_conn`` module schema) and a fake sender injected at the
Resend boundary: :class:`FakeSender` stands in for ``ResendEmailSender`` and
records what it was asked to send. The run is driven through its public entry
points (``run_daily_digest``, ``run_scheduled_digest``, ``send_test_digest``)
and the admin endpoints through the FastAPI test client.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from datetime import date, datetime, timedelta, timezone
from typing import Any

import psycopg2
import pytest
import pytest_asyncio
from procrastinate import PsycopgConnector
from procrastinate.periodic import PeriodicDeferrer, PeriodicTask
from psycopg2.extras import RealDictCursor

from api.config import Settings, settings
from api.main import _BULK_QUEUES, _INTERACTIVE_QUEUES
from api.services import posthog_client
from api.services.email_digest_service import (
    PENDING_ERROR,
    DigestRunResult,
    run_daily_digest,
    run_scheduled_digest,
    send_test_digest,
)
from api.services.email_sender import get_email_sender
from api.services.email_tokens import verify_click_token
from api.services.saved_filters_service import upsert_saved_filters
from api.tasks.procrastinate_app import EMAIL_DIGEST_QUEUE, procrastinate_app
from api.tasks.send_email_digest import send_email_digest

from .conftest import TEST_DB_URL, _insert_job, _make_job

# 17:00 CST on 2026-12-01: the run's clock.
NOW = datetime(2026, 12, 1, 23, 0, tzinfo=timezone.utc)
RUN_DATE = date(2026, 12, 1)
SECRET = "run-test-link-secret"
SITE = "https://onesecondswe.dev"


def _config(**overrides: Any) -> Settings:
    """Sending configured, unless overridden."""
    values: dict[str, Any] = {
        "_env_file": None,
        "resend_api_key": "re_test_not_a_real_key",
        "email_link_secret": SECRET,
    }
    values.update(overrides)
    return Settings(**values)


class FakeSender:
    """The Resend boundary, faked: records each email; fails for chosen addresses."""

    def __init__(self, *, fail_for: Callable[[str], bool] | None = None) -> None:
        self.sent: list[dict[str, Any]] = []
        self.attempts = 0
        self._fail_for = fail_for or (lambda _to: False)

    def send(
        self,
        *,
        to: str,
        subject: str,
        html: str,
        text: str,
        headers: Mapping[str, str],
        tags: Mapping[str, str],
        idempotency_key: str | None = None,
    ) -> str:
        self.attempts += 1
        if self._fail_for(to):
            raise RuntimeError(f"simulated Resend outage for {to}")
        self.sent.append(
            {
                "to": to,
                "subject": subject,
                "html": html,
                "text": text,
                "headers": dict(headers),
                "tags": dict(tags),
                "idempotency_key": idempotency_key,
            }
        )
        return f"re_msg_{len(self.sent)}"

    @property
    def recipients(self) -> list[str]:
        return [message["to"] for message in self.sent]


class FakePostHog:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def capture(self, event, *, distinct_id, properties):
        self.calls.append({"event": event, "distinct_id": distinct_id, "properties": properties})


@pytest.fixture(autouse=True)
def link_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tokens are minted with the global setting, so the run can sign links."""
    monkeypatch.setattr(settings, "email_link_secret", SECRET)


@pytest.fixture(autouse=True)
def clean_enrichment(db_conn, clean_tables):
    """``job_enrichment`` has no FK to anything ``_clear_tables`` truncates."""
    with db_conn.cursor() as cur:
        cur.execute("TRUNCATE job_enrichment")
    db_conn.commit()


@pytest.fixture
def posthog(monkeypatch: pytest.MonkeyPatch) -> FakePostHog:
    fake = FakePostHog()
    monkeypatch.setattr(posthog_client, "get_posthog", lambda: fake)
    return fake


# --- seeding ------------------------------------------------------------------


def _reader(
    conn,
    email: str,
    *,
    auth0_id: str | None = None,
    last_visit_at: datetime = NOW - timedelta(days=1),
    category: list[str] | None = None,
    subcategory: list[str] | None = None,
) -> str:
    """A user who meets every D1 rule, with saved filters (all SWE jobs by default)."""
    user_id = uuid.uuid4().hex
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO users (id, auth0_id, email, created_at, updated_at,"
            " email_verified, last_visit_at) VALUES (%s, %s, %s, %s, %s, true, %s)",
            (
                user_id,
                auth0_id or f"auth0|{user_id[:12]}",
                email,
                "2026-01-01T00:00:00Z",
                "2026-01-01T00:00:00Z",
                last_visit_at,
            ),
        )
    conn.commit()
    upsert_saved_filters(
        conn,
        user_id,
        recent_time_window="24h",
        trend_time_window="90d",
        locations=[],
        category=category if category is not None else ["software_engineering"],
        level=[],
        subcategory=subcategory or [],
        recent_active_keyword_list_id=None,
        trend_active_keyword_list_id=None,
        company_category=[],
    )
    return user_id


def _job(
    conn,
    job_id: str,
    *,
    created_at: datetime = NOW - timedelta(hours=1),
    first_seen_at: datetime | None = None,
    confidence: float = 0.95,
    subcategories: list[str] | None = None,
    subcategory_confidence: float | None = None,
    company: str = "acme",
    title: str | None = None,
    url: str | None = None,
) -> str:
    seen = first_seen_at or created_at
    _insert_job(
        conn,
        _make_job(
            {
                "id": job_id,
                "company": company,
                "source_id": "greenhouse_api",
                "title": title or f"Backend Engineer {job_id}",
                "url": f"https://jobs.example.com/{job_id}" if url is None else url,
                "status": "OPEN",
                "created_at": created_at.isoformat(),
                "first_seen_at": seen.isoformat(),
                "last_seen_at": seen.isoformat(),
                "enrichment_category": "software_engineering",
                "enrichment_level": "mid",
                "enrichment_subcategories": subcategories,
            }
        ),
    )
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO job_enrichment (source_id, job_listing_id,"
            " classify_confidence, subcategory_confidence) VALUES (%s, %s, %s, %s)",
            ("greenhouse_api", job_id, confidence, subcategory_confidence),
        )
    conn.commit()
    return job_id


def _suppress(conn, email: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO email_suppressions (email, reason) VALUES (%s, 'bounce')", (email,)
        )
    conn.commit()


def _sends(conn) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT s.*, u.email AS user_email FROM email_digest_sends s"
            " JOIN users u ON u.id = s.user_id ORDER BY s.id"
        )
        rows = [dict(row) for row in cur.fetchall()]
    conn.commit()
    return rows


def _send_jobs(conn, send_id: int) -> list[str]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT job_id FROM email_digest_send_jobs WHERE send_id = %s ORDER BY position",
            (send_id,),
        )
        rows = [row["job_id"] for row in cur.fetchall()]
    conn.commit()
    return rows


def _runs(conn) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM email_digest_runs ORDER BY run_date")
        rows = [dict(row) for row in cur.fetchall()]
    conn.commit()
    return rows


def _count(conn, table: str) -> int:
    with conn.cursor() as cur:
        cur.execute(f"SELECT count(*) AS n FROM {table}")  # noqa: S608 - fixed names
        n = int(cur.fetchone()["n"])
    conn.commit()
    return n


def _run(
    conn,
    sender: FakeSender | None,
    *,
    config: Settings | None = None,
    at: datetime = NOW,
) -> DigestRunResult:
    return asyncio.run(
        run_daily_digest(
            conn,
            sender=sender,
            config=config or _config(),
            clock=lambda: at,
            send_interval=0,
        )
    )


# --- the run, end to end --------------------------------------------------------


def test_the_run_emails_each_eligible_user_their_new_jobs(db_conn, seed_taxonomy, posthog):
    alice = _reader(db_conn, "alice@example.com", auth0_id="google-oauth2|alice")
    bob = _reader(db_conn, "bob@example.com", auth0_id="google-oauth2|bob")
    _job(db_conn, "j-old", created_at=NOW - timedelta(hours=3))
    _job(db_conn, "j-new", created_at=NOW - timedelta(hours=1))
    sender = FakeSender()

    result = _run(db_conn, sender)

    assert (result.ran, result.status, result.run_date) == (True, "done", RUN_DATE)
    assert (result.eligible, result.sent, result.skipped_below_min, result.failed) == (2, 2, 0, 0)
    assert sorted(sender.recipients) == ["alice@example.com", "bob@example.com"]

    rows = {row["user_email"]: row for row in _sends(db_conn)}
    for email, user_id in (("alice@example.com", alice), ("bob@example.com", bob)):
        row = rows[email]
        assert row["user_id"] == user_id
        assert row["status"] == "sent"
        assert row["error"] is None
        assert row["test_mode"] is False
        assert row["run_date"] == RUN_DATE
        assert row["to_email"] == email
        assert row["job_count"] == 2
        assert row["sent_at"] == NOW
        # Newest first, as the Recent page orders them.
        assert _send_jobs(db_conn, row["id"]) == ["j-new", "j-old"]

    message = next(m for m in sender.sent if m["to"] == "alice@example.com")
    alice_row = rows["alice@example.com"]
    assert alice_row["resend_message_id"] == "re_msg_" + str(sender.sent.index(message) + 1)
    assert message["subject"] == "2 new jobs · posted 1h ago"
    assert message["idempotency_key"] == f"email-digest-{alice_row['id']}"
    assert message["tags"] == {
        "category": "email_digest",
        "run_date": "2026-12-01",
        "test_mode": "false",
    }
    assert message["headers"]["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert message["headers"]["List-Unsubscribe"].startswith(f"<{SITE}/u/")
    # The click links carry the id of the row recorded BEFORE the email went out.
    click_tokens = [
        verify_click_token(line.removeprefix(f"{SITE}/c/"))
        for line in message["text"].splitlines()
        if line.startswith(f"{SITE}/c/")
    ]
    assert [(t.send_id, t.job_id) for t in click_tokens if t] == [
        (alice_row["id"], "j-new"),
        (alice_row["id"], "j-old"),
    ]

    [run] = _runs(db_conn)
    assert run["status"] == "done"
    assert run["finished_at"] is not None
    assert (run["eligible"], run["sent"], run["skipped_below_min"], run["failed"]) == (2, 2, 0, 0)

    sent_events = [c for c in posthog.calls if c["event"] == "email_digest_sent"]
    assert sorted(c["distinct_id"] for c in sent_events) == [
        "google-oauth2|alice",
        "google-oauth2|bob",
    ]
    alice_event = next(c for c in sent_events if c["distinct_id"] == "google-oauth2|alice")
    assert alice_event["properties"] == {
        "job_count": 2,
        "run_date": "2026-12-01",
        "test_mode": False,
        "email_send_id": alice_row["id"],
    }


def test_fewer_than_min_jobs_sends_nothing(db_conn, seed_taxonomy):
    _reader(db_conn, "solo@example.com")
    # Matched, but under the confidence bar: dropped, so no job is left.
    _job(db_conn, "unsure", confidence=0.5)
    sender = FakeSender()

    result = _run(db_conn, sender)

    assert (result.sent, result.skipped_below_min, result.dropped_by_confidence) == (0, 1, 1)
    assert sender.sent == []
    assert _sends(db_conn) == []
    [run] = _runs(db_conn)
    assert (run["skipped_below_min"], run["dropped_by_confidence"], run["sent"]) == (1, 1, 0)


def test_one_job_clearing_the_bar_is_enough(db_conn, seed_taxonomy):
    # D3 since 2026-12-04: one job is enough (EMAIL_DIGEST_MIN_JOBS defaults to 1).
    _reader(db_conn, "solo@example.com")
    _job(db_conn, "only-one")
    _job(db_conn, "unsure", confidence=0.5)
    sender = FakeSender()

    result = _run(db_conn, sender)

    assert (result.sent, result.skipped_below_min, result.dropped_by_confidence) == (1, 0, 1)
    assert len(sender.sent) == 1


@pytest.mark.parametrize(("subcategory_bar", "sent"), [(0.6, 1), (0.9, 0)])
def test_the_run_applies_the_configured_subcategory_bar(
    db_conn, seed_taxonomy, subcategory_bar, sent
):
    _reader(db_conn, "solo@example.com", subcategory=["backend"])
    _job(db_conn, "sc-70", subcategories=["backend"], subcategory_confidence=0.7)
    config = _config(email_digest_min_subcategory_confidence=subcategory_bar)

    result = _run(db_conn, FakeSender(), config=config)

    assert (result.sent, result.dropped_by_confidence) == (sent, 1 - sent)


def test_min_jobs_is_configurable(db_conn, seed_taxonomy):
    _reader(db_conn, "solo@example.com")
    _job(db_conn, "a")
    _job(db_conn, "b")
    result = _run(db_conn, FakeSender(), config=_config(email_digest_min_jobs=3))
    assert (result.sent, result.skipped_below_min) == (0, 1)


def test_max_jobs_lists_the_newest_and_the_subject_counts_them_all(db_conn, seed_taxonomy):
    _reader(db_conn, "many@example.com")
    for hours in range(1, 6):
        _job(db_conn, f"job-{hours}h", created_at=NOW - timedelta(hours=hours))
    sender = FakeSender()

    result = _run(db_conn, sender, config=_config(email_digest_max_jobs=3))

    assert result.sent == 1
    [message] = sender.sent
    assert message["subject"] == "5 new jobs · posted 1h ago"
    assert "+2 more" in message["html"]
    [row] = _sends(db_conn)
    assert row["job_count"] == 3
    assert _send_jobs(db_conn, row["id"]) == ["job-1h", "job-2h", "job-3h"]
    for absent in ("job-4h", "job-5h"):
        assert f"Backend Engineer {absent}" not in message["html"]


def test_the_send_cap_stops_the_run(db_conn, seed_taxonomy):
    for name in ("a", "b", "c"):
        _reader(db_conn, f"{name}@example.com")
    _job(db_conn, "x")
    _job(db_conn, "y")
    sender = FakeSender()

    result = _run(db_conn, sender, config=_config(email_digest_max_sends_per_run=2))

    assert (result.eligible, result.sent, result.stopped_at_cap) == (3, 2, True)
    assert len(sender.sent) == 2
    assert len(_sends(db_conn)) == 2
    assert _runs(db_conn)[0]["sent"] == 2


def test_the_send_cap_counts_failed_resend_calls_too(db_conn, seed_taxonomy):
    for name in ("a", "b", "c"):
        _reader(db_conn, f"{name}@example.com")
    _job(db_conn, "x")
    _job(db_conn, "y")
    sender = FakeSender(fail_for=lambda _to: True)

    result = _run(db_conn, sender, config=_config(email_digest_max_sends_per_run=2))

    assert (result.sent, result.failed, result.stopped_at_cap) == (0, 2, True)
    assert sender.attempts == 2
    assert len(_sends(db_conn)) == 2


def test_the_kill_switch_does_nothing_and_claims_nothing(db_conn, seed_taxonomy):
    _reader(db_conn, "a@example.com")
    _job(db_conn, "x")
    _job(db_conn, "y")
    sender = FakeSender()

    result = _run(db_conn, sender, config=_config(email_digest_max_sends_per_run=0))

    assert (result.ran, result.skip_reason) == (False, "kill_switch")
    assert sender.attempts == 0
    assert _runs(db_conn) == []


@pytest.mark.parametrize(
    "overrides",
    [{"resend_api_key": None}, {"email_link_secret": None}],
    ids=["no-resend-key", "no-link-secret"],
)
def test_without_resend_or_the_link_secret_the_run_does_nothing(
    db_conn, seed_taxonomy, overrides
):
    _reader(db_conn, "a@example.com")
    _job(db_conn, "x")
    _job(db_conn, "y")
    sender = FakeSender()

    result = _run(db_conn, sender, config=_config(**overrides))

    assert (result.ran, result.skip_reason) == (False, "not_configured")
    assert sender.attempts == 0
    assert _runs(db_conn) == []


def test_without_a_sender_the_run_does_nothing(db_conn, seed_taxonomy):
    _reader(db_conn, "a@example.com")
    result = _run(db_conn, None)
    assert result.skip_reason == "not_configured"
    assert _runs(db_conn) == []


def test_a_second_run_the_same_day_sends_nothing(db_conn, seed_taxonomy):
    _reader(db_conn, "a@example.com")
    _job(db_conn, "x")
    _job(db_conn, "y")
    sender = FakeSender()

    first = _run(db_conn, sender)
    # More jobs arrive; a second trigger the same Chicago day must still do nothing.
    _job(db_conn, "z", created_at=NOW + timedelta(minutes=30))
    second = _run(db_conn, sender, at=NOW + timedelta(hours=1))

    assert (first.ran, first.sent) == (True, 1)
    assert (second.ran, second.skip_reason, second.status, second.sent) == (
        False,
        "already_ran",
        "done",
        1,
    )
    assert len(sender.sent) == 1
    assert len(_sends(db_conn)) == 1
    assert len(_runs(db_conn)) == 1


def test_two_runs_started_together_send_each_reader_one_email(db_conn, seed_taxonomy):
    for name in ("a", "b", "c"):
        _reader(db_conn, f"{name}@example.com")
    _job(db_conn, "x")
    sender = FakeSender()
    conns = [_connect(), _connect()]

    async def both() -> list[DigestRunResult]:
        return await asyncio.gather(
            *(
                run_daily_digest(
                    conn, sender=sender, config=_config(), clock=lambda: NOW, send_interval=0
                )
                for conn in conns
            )
        )

    try:
        results = asyncio.run(both())
    finally:
        for conn in conns:
            conn.close()

    assert sorted(result.ran for result in results) == [False, True]
    assert sorted(sender.recipients) == ["a@example.com", "b@example.com", "c@example.com"]


def test_a_run_started_while_another_is_sending_sends_nothing(db_conn, seed_taxonomy):
    for name in ("a", "b"):
        _reader(db_conn, f"{name}@example.com")
    _job(db_conn, "x")
    late_sender = FakeSender()
    late_runs: list[DigestRunResult] = []

    class StartsAnotherRun(FakeSender):
        def send(self, **email: Any) -> str:
            conn = _connect()
            try:
                late_runs.append(_run(conn, late_sender))
            finally:
                conn.close()
            return super().send(**email)

    sender = StartsAnotherRun()
    result = _run(db_conn, sender)

    assert [(late.skip_reason, late.status) for late in late_runs] == [
        ("already_ran", "running")
    ] * 2
    assert late_sender.attempts == 0
    assert result.sent == 2
    assert sorted(sender.recipients) == ["a@example.com", "b@example.com"]


def test_a_retry_after_a_crash_before_the_first_send_sends_nothing(db_conn, seed_taxonomy):
    """At most one email a day beats completeness: the day is lost, not doubled."""
    _reader(db_conn, "a@example.com")
    _job(db_conn, "x")
    sender = FakeSender()

    class WorkerKilled(BaseException):
        """Not an Exception, so the run cannot tidy up after itself."""

    def killed() -> datetime:
        # The run's first look at the clock is after it has claimed the day.
        raise WorkerKilled

    def scheduled(clock: Callable[[], datetime]) -> DigestRunResult | None:
        return asyncio.run(
            run_scheduled_digest(
                _tick(RUN_DATE, 23),
                connect=_connect,
                sender=sender,
                config=_config(),
                clock=clock,
                send_interval=0,
            )
        )

    with pytest.raises(WorkerKilled):
        scheduled(killed)
    retry = scheduled(lambda: NOW)

    assert retry is not None
    assert (retry.ran, retry.skip_reason, retry.status) == (False, "already_ran", "running")
    assert sender.attempts == 0


def test_the_next_day_sends_only_jobs_new_since_the_last_digest(db_conn, seed_taxonomy):
    _reader(db_conn, "a@example.com")
    _job(db_conn, "day1-a")
    _job(db_conn, "day1-b")
    sender = FakeSender()
    _run(db_conn, sender)

    tomorrow = NOW + timedelta(days=1)
    _job(db_conn, "day2-a", created_at=tomorrow - timedelta(hours=2))
    _job(db_conn, "day2-b", created_at=tomorrow - timedelta(hours=1))
    result = _run(db_conn, sender, at=tomorrow)

    assert (result.run_date, result.sent) == (RUN_DATE + timedelta(days=1), 1)
    second = _sends(db_conn)[-1]
    assert _send_jobs(db_conn, second["id"]) == ["day2-b", "day2-a"]


def test_the_day_after_a_run_was_killed_half_way_catches_up(db_conn, seed_taxonomy):
    """Killed after Resend accepted the second of three emails, before the row said sent."""
    for name in ("a", "b", "c"):
        _reader(db_conn, f"{name}@example.com")

    class WorkerKilled(BaseException):
        """Not an Exception, so the run cannot tidy up after itself."""

    class KilledOnTheSecondOfDay1(FakeSender):
        def send(self, **email: Any) -> str:
            message_id = super().send(**email)
            if len(self.sent) == 5:  # after the three of day 0
                raise WorkerKilled
            return message_id

    sender = KilledOnTheSecondOfDay1()
    yesterday, tomorrow = NOW - timedelta(days=1), NOW + timedelta(days=1)

    _job(db_conn, "day0", created_at=yesterday - timedelta(hours=1))
    assert _run(db_conn, sender, at=yesterday).sent == 3

    # Older than tomorrow's 24 h window plus its overlap: only a window that starts
    # at the last delivered digest still finds it.
    _job(db_conn, "day1", created_at=NOW - timedelta(hours=5))
    with pytest.raises(WorkerKilled):
        _run(db_conn, sender)
    reached, in_flight = sender.recipients[3:]
    [missed] = set(sender.recipients[:3]) - {reached, in_flight}

    assert _run(db_conn, sender).skip_reason == "already_ran"
    assert sender.attempts == 5

    _job(db_conn, "day2", created_at=tomorrow - timedelta(hours=1))
    assert _run(db_conn, sender, at=tomorrow).sent == 3

    listed = {
        row["user_email"]: _send_jobs(db_conn, row["id"])
        for row in _sends(db_conn)
        if row["run_date"] == RUN_DATE + timedelta(days=1)
    }
    assert listed == {
        reached: ["day2"],
        # Nothing says this email went out, so its job is listed once more.
        in_flight: ["day2", "day1"],
        missed: ["day2", "day1"],
    }


def test_one_users_failure_never_stops_the_run(db_conn, seed_taxonomy):
    _reader(db_conn, "broken@example.com")
    _reader(db_conn, "fine@example.com")
    _job(db_conn, "x")
    _job(db_conn, "y")
    sender = FakeSender(fail_for=lambda to: to == "broken@example.com")

    result = _run(db_conn, sender)

    assert (result.status, result.sent, result.failed) == ("done", 1, 1)
    assert sender.recipients == ["fine@example.com"]
    rows = {row["user_email"]: row for row in _sends(db_conn)}
    assert rows["fine@example.com"]["status"] == "sent"
    broken = rows["broken@example.com"]
    # Recorded as failed, with Resend's error in place of the placeholder.
    assert broken["status"] == "failed"
    assert broken["resend_message_id"] is None
    assert "simulated Resend outage" in broken["error"]
    assert PENDING_ERROR not in broken["error"]
    [run] = _runs(db_conn)
    assert (run["status"], run["sent"], run["failed"]) == ("done", 1, 1)


def test_a_job_with_no_web_url_is_left_out_and_never_fails_the_send(
    db_conn, seed_taxonomy
):
    """A custom-board row can store url ''. The click redirect signs only
    http(s) URLs, so such a job must not be listed, or it would fail the whole
    digest every day it stays OPEN."""
    _reader(db_conn, "a@example.com")
    _job(db_conn, "x", created_at=NOW - timedelta(hours=3))
    _job(db_conn, "no-url", created_at=NOW - timedelta(hours=2), url="")
    _job(db_conn, "y", created_at=NOW - timedelta(hours=1))
    sender = FakeSender()

    result = _run(db_conn, sender)

    assert (result.sent, result.failed) == (1, 0)
    [send] = _sends(db_conn)
    assert send["status"] == "sent"
    assert _send_jobs(db_conn, send["id"]) == ["y", "x"]


# --- who the run reaches ---------------------------------------------------------


def test_the_run_emails_everyone_eligible_and_no_one_else(db_conn, seed_taxonomy):
    _reader(db_conn, "a@example.com")
    _reader(db_conn, "b@example.com")
    _reader(db_conn, "gone@example.com", last_visit_at=NOW - timedelta(days=61))
    _reader(db_conn, "bounced@example.com")
    _suppress(db_conn, "bounced@example.com")
    _job(db_conn, "x")
    _job(db_conn, "y")
    sender = FakeSender()

    result = _run(db_conn, sender)

    assert result.eligible == 2
    assert sorted(sender.recipients) == ["a@example.com", "b@example.com"]


# --- the 5pm America/Chicago gate --------------------------------------------------


def _connect() -> psycopg2.extensions.connection:
    conn = psycopg2.connect(TEST_DB_URL, cursor_factory=RealDictCursor)
    with conn.cursor() as cur:
        cur.execute(f'SET search_path TO "{os.environ["PYTEST_SCHEMA"]}", public')
    conn.commit()
    return conn


def _tick(day: date, hour: int) -> int:
    return int(datetime(day.year, day.month, day.day, hour, tzinfo=timezone.utc).timestamp())


@pytest.mark.parametrize(
    ("day", "acting_hour"),
    [
        (date(2027, 1, 15), 23),  # CST: 17:00 is 23:00 UTC
        (date(2026, 7, 15), 22),  # CDT: 17:00 is 22:00 UTC
        (date(2026, 3, 8), 22),  # the day daylight saving starts
        (date(2026, 11, 1), 23),  # the day it ends
    ],
    ids=["january", "july", "dst-starts", "dst-ends"],
)
def test_exactly_one_of_the_two_utc_ticks_runs_each_day(db_conn, day, acting_hour):
    connects: list[int] = []

    def connect():
        connects.append(1)
        return _connect()

    results = {}
    for hour in (22, 23):
        results[hour] = asyncio.run(
            run_scheduled_digest(
                _tick(day, hour),
                connect=connect,
                sender=FakeSender(),
                config=_config(),
                clock=lambda: datetime.fromtimestamp(_tick(day, acting_hour), tz=timezone.utc),
                send_interval=0,
            )
        )

    other_hour = 45 - acting_hour
    assert results[other_hour] is None
    acting = results[acting_hour]
    assert acting is not None and acting.ran and acting.run_date == day
    assert len(connects) == 1
    assert [run["run_date"] for run in _runs(db_conn)] == [day]


def _digest_cron() -> PeriodicTask:
    [periodic] = [
        p
        for p in procrastinate_app.periodic_registry.periodic_tasks.values()
        if p.task.name == "send_email_digest"
    ]
    return periodic


def test_the_task_is_a_bulk_lane_cron_at_both_utc_hours():
    task = procrastinate_app.tasks["send_email_digest"]
    assert task is send_email_digest
    assert task.queue == EMAIL_DIGEST_QUEUE
    # Never two digest jobs waiting.
    assert task.queueing_lock
    assert _digest_cron().cron == "0 22,23 * * *"
    assert EMAIL_DIGEST_QUEUE in _BULK_QUEUES
    assert EMAIL_DIGEST_QUEUE not in _INTERACTIVE_QUEUES


@pytest_asyncio.fixture
async def queue_open(procrastinate_schema) -> AsyncIterator[None]:
    """The real app on this module's own queue tables, never on the shared ones."""
    connector = PsycopgConnector(
        conninfo=TEST_DB_URL,
        kwargs={"options": f"-c search_path={os.environ['PYTEST_SCHEMA']}"},
    )
    with procrastinate_app.replace_connector(connector):
        await connector.open_async()
        try:
            yield
        finally:
            await connector.close_async()


@pytest.mark.asyncio
async def test_a_killed_digest_job_does_not_stop_the_next_days(queue_open):
    """A worker killed mid-run leaves its job 'doing' forever. A Procrastinate
    ``lock`` on the task would then block every later digest."""
    deferrer = PeriodicDeferrer(registry=procrastinate_app.periodic_registry)
    jobs = procrastinate_app.job_manager
    today, tomorrow = _tick(RUN_DATE, 23), _tick(RUN_DATE + timedelta(days=1), 23)

    await deferrer.defer_jobs([(_digest_cron(), today)])
    killed = await jobs.fetch_job([EMAIL_DIGEST_QUEUE])
    assert killed is not None and killed.task_kwargs == {"timestamp": today}

    await deferrer.defer_jobs([(_digest_cron(), tomorrow)])
    picked_up = await jobs.fetch_job([EMAIL_DIGEST_QUEUE])

    assert picked_up is not None, "tomorrow's digest waits behind the killed job"
    assert picked_up.task_kwargs == {"timestamp": tomorrow}
    assert (await jobs.get_job_status_async(killed.id)).value == "doing"


# --- admin send-test ------------------------------------------------------------------


def test_send_test_goes_only_to_the_callers_own_address(db_conn, seed_taxonomy):
    caller = _reader(db_conn, "admin@example.com", auth0_id="google-oauth2|admin")
    _reader(db_conn, "someone@example.com")
    _job(db_conn, "only-one")
    sender = FakeSender()

    outcome = send_test_digest(
        db_conn, user_id=caller, sender=sender, config=_config(), clock=lambda: NOW
    )

    assert outcome.status == "sent"
    assert sender.recipients == ["admin@example.com"]
    assert sender.sent[0]["subject"] == "[TEST] 1 new job · posted 1h ago"
    assert sender.sent[0]["tags"]["test_mode"] == "true"
    [row] = _sends(db_conn)
    assert (row["user_id"], row["test_mode"], row["status"]) == (caller, True, "sent")


def test_send_test_never_blocks_or_empties_the_real_digest(db_conn, seed_taxonomy):
    caller = _reader(db_conn, "admin@example.com")
    _job(db_conn, "x", created_at=NOW - timedelta(hours=2))
    _job(db_conn, "y", created_at=NOW - timedelta(hours=1))
    sender = FakeSender()
    config = _config()

    send_test_digest(db_conn, user_id=caller, sender=sender, config=config, clock=lambda: NOW)
    send_test_digest(db_conn, user_id=caller, sender=sender, config=config, clock=lambda: NOW)
    result = _run(db_conn, sender, config=config)

    # Two tests the same day are fine, and the real digest still goes out with
    # the same jobs: test rows are exempt from the one-a-day index and from
    # the never-resend rule.
    assert result.sent == 1
    rows = _sends(db_conn)
    assert [row["test_mode"] for row in rows] == [True, True, False]
    assert _send_jobs(db_conn, rows[-1]["id"]) == ["y", "x"]


# --- admin endpoints (HTTP) --------------------------------------------------------


# conftest's test_app signs every request in as this admin.
CALLER_EMAIL = "test@example.com"


@pytest.fixture
def http_sender(test_app, monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeSender]:
    """Configure sending on the global settings and inject the fake sender."""
    monkeypatch.setattr(settings, "resend_api_key", "re_test_not_a_real_key")
    fake = FakeSender()
    test_app.dependency_overrides[get_email_sender] = lambda: fake
    yield fake
    test_app.dependency_overrides.pop(get_email_sender, None)


def _real_now() -> datetime:
    return datetime.now(timezone.utc)


def test_http_send_test_ignores_any_recipient_in_the_request(
    client, db_conn, seed_taxonomy, http_sender
):
    _reader(db_conn, CALLER_EMAIL, last_visit_at=_real_now())
    other = _reader(db_conn, "other@example.com", last_visit_at=_real_now())
    _job(db_conn, "fresh", created_at=_real_now() - timedelta(hours=1))

    response = client.post(
        "/api/admin/email-digest/send-test",
        json={"to": "other@example.com", "userId": other},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["sent"] is True
    assert body["status"] == "sent"
    assert body["toEmail"] == CALLER_EMAIL
    assert body["jobCount"] == 1
    assert body["subject"].startswith("[TEST] 1 new")
    assert http_sender.recipients == [CALLER_EMAIL]
    [row] = _sends(db_conn)
    assert row["test_mode"] is True
    assert row["to_email"] == CALLER_EMAIL


def test_http_send_test_with_no_new_jobs_sends_nothing(client, db_conn, seed_taxonomy, http_sender):
    _reader(db_conn, CALLER_EMAIL, last_visit_at=_real_now())
    _job(db_conn, "stale", created_at=_real_now() - timedelta(days=2))

    response = client.post("/api/admin/email-digest/send-test")

    assert response.status_code == 200
    assert response.json()["sent"] is False
    assert response.json()["status"] == "skipped_below_min"
    assert http_sender.attempts == 0
    assert _sends(db_conn) == []


def test_http_send_test_refuses_a_suppressed_caller(client, db_conn, seed_taxonomy, http_sender):
    _reader(db_conn, CALLER_EMAIL, last_visit_at=_real_now())
    _job(db_conn, "fresh", created_at=_real_now() - timedelta(hours=1))
    _suppress(db_conn, CALLER_EMAIL)

    response = client.post("/api/admin/email-digest/send-test")

    assert response.status_code == 409
    assert http_sender.attempts == 0


@pytest.mark.parametrize(
    "path", ["/api/admin/email-digest/send-test", "/api/admin/email-digest/run-now"]
)
def test_http_sending_endpoints_are_503_when_not_configured(
    client, db_conn, http_sender, monkeypatch, path
):
    monkeypatch.setattr(settings, "resend_api_key", None)
    response = client.post(path)
    assert response.status_code == 503
    assert http_sender.attempts == 0
    assert _runs(db_conn) == []


def test_http_preview_shows_the_dry_run_and_writes_nothing(
    client, db_conn, seed_taxonomy, http_sender
):
    reader = _reader(db_conn, "reader@example.com", last_visit_at=_real_now())
    _job(db_conn, "sure-1", created_at=_real_now() - timedelta(hours=2))
    _job(db_conn, "sure-2", created_at=_real_now() - timedelta(hours=1))
    _job(db_conn, "unsure", created_at=_real_now() - timedelta(minutes=30), confidence=0.4)
    before = {t: _count(db_conn, t) for t in ("email_digest_sends", "email_digest_runs")}

    response = client.get("/api/admin/email-digest/preview", params={"user_id": reader})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["userId"] == reader
    assert body["eligible"] is True
    assert body["reasons"] == []
    assert body["eligibleReason"] is None
    assert body["wouldSend"] is True
    assert body["alreadySentToday"] is False
    assert (body["matchedCount"], body["clearedCount"], body["droppedByConfidence"]) == (3, 2, 1)
    assert [job["jobId"] for job in body["matched"]] == ["unsure", "sure-2", "sure-1"]
    assert [job["jobId"] for job in body["cleared"]] == ["sure-2", "sure-1"]
    assert body["matched"][0]["clearsBar"] is False
    # Both bars, the old field unchanged.
    assert (body["minConfidence"], body["minSubcategoryConfidence"]) == (
        settings.email_digest_min_confidence,
        settings.email_digest_min_subcategory_confidence,
    )
    assert body["subject"].startswith("2 new jobs · posted ")
    assert body["filters"]["categories"] == ["software_engineering"]
    assert {t: _count(db_conn, t) for t in before} == before
    assert http_sender.attempts == 0


def test_http_preview_explains_an_ineligible_user(client, db_conn, seed_taxonomy, http_sender):
    reader = _reader(
        db_conn, "away@example.com", last_visit_at=_real_now() - timedelta(days=90)
    )
    _job(db_conn, "a", created_at=_real_now() - timedelta(hours=1))
    _job(db_conn, "b", created_at=_real_now() - timedelta(hours=1))

    body = client.get(
        "/api/admin/email-digest/preview", params={"user_id": reader}
    ).json()

    assert body["eligible"] is False
    assert body["reasons"] == ["inactive"]
    assert body["eligibleReason"] == "inactive"
    assert body["wouldSend"] is False
    # Candidates are still shown, so the admin can see what they would get.
    assert body["clearedCount"] == 2


def test_http_preview_of_an_unknown_user_is_404(client, db_conn, http_sender):
    response = client.get("/api/admin/email-digest/preview", params={"user_id": "nobody"})
    assert response.status_code == 404


def test_http_run_now_runs_today_once(client, db_conn, seed_taxonomy, http_sender):
    reader = _reader(db_conn, "reader@example.com", last_visit_at=_real_now())
    _job(db_conn, "a", created_at=_real_now() - timedelta(hours=2))
    _job(db_conn, "b", created_at=_real_now() - timedelta(hours=1))

    first = client.post("/api/admin/email-digest/run-now")
    second = client.post("/api/admin/email-digest/run-now")
    preview = client.get("/api/admin/email-digest/preview", params={"user_id": reader})

    assert first.status_code == 200, first.text
    assert first.json()["ran"] is True
    assert first.json()["status"] == "done"
    assert (first.json()["eligible"], first.json()["sent"]) == (1, 1)
    assert second.status_code == 200
    assert second.json()["ran"] is False
    assert second.json()["skipReason"] == "already_ran"
    assert second.json()["sent"] == 1
    assert second.json()["runDate"] == first.json()["runDate"]
    assert http_sender.recipients == ["reader@example.com"]
    assert len(_runs(db_conn)) == 1
    # Today's digest is done, so the preview no longer says it would send.
    assert preview.json()["alreadySentToday"] is True
    assert preview.json()["wouldSend"] is False
