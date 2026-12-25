"""``python -m api.cli.email_digest_simulate``: the owner's production digest check.

Driven through the CLI's ``main()`` (and once as a real ``python -m``
subprocess) against real Postgres: the CLI opens its own connection, which
``PYTEST_SCHEMA`` pins to this module's schema. Resend is faked at the SDK
boundary (``resend.Emails.send``), so the real ``ResendEmailSender`` the CLI
builds from settings is what runs; PostHog is faked at ``get_posthog``.

The oracles are the spec, not the code: the window is "the 24 hours before
that date's 5pm America/Chicago" (5pm CDT = 22:00 UTC, 5pm CST = 23:00 UTC,
hand-computed below), the run reaches 2 hours further back (README: the
``created_at`` overlap), ``EMAIL_DIGEST_MIN_JOBS`` is 2 and the admin
send-test's ``[TEST]`` subject.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
import resend

from api.cli import email_digest_simulate as cli
from api.config import settings
from api.services import posthog_client
from api.services.email_digest_service import run_daily_digest
from api.services.email_sender import resend_sender_from_settings
from api.services.saved_filters_service import upsert_saved_filters

from .conftest import TEST_DB_URL, _insert_job, _make_job

OWNER = "owner@example.com"
OWNER_SUB = "google-oauth2|owner"
READER = "reader@example.com"
SECRET = "simulate-cli-test-link-secret"

# A July run date, its window hand-computed: 5pm CDT (UTC-5) is 22:00 UTC.
RUN_DATE = date(2026, 7, 15)
WINDOW_END = datetime(2026, 7, 15, 22, 0, tzinfo=timezone.utc)
WINDOW_START = datetime(2026, 7, 14, 22, 0, tzinfo=timezone.utc)


# --- fakes ---------------------------------------------------------------------------


class FakeResend:
    """Stands in for ``resend.Emails.send``: records each email, returns an id."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def send(self, params: dict[str, Any], options: dict[str, Any] | None = None) -> dict:
        self.sent.append({"params": params, "options": options or {}})
        return {"id": f"re_sim_{len(self.sent)}"}

    @property
    def recipients(self) -> list[str]:
        return [to for message in self.sent for to in message["params"]["to"]]


class FakePostHog:
    """Records captures and the flush, in order."""

    def __init__(self) -> None:
        self.log: list[tuple[str, Any]] = []

    def capture(self, event, *, distinct_id, properties):
        self.log.append(("capture", {"event": event, "distinct_id": distinct_id, "properties": properties}))

    def shutdown(self) -> None:
        self.log.append(("shutdown", None))

    @property
    def captures(self) -> list[dict[str, Any]]:
        return [entry for kind, entry in self.log if kind == "capture"]


@pytest.fixture(autouse=True)
def owner_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """The production shape: the owner the only test recipient the CLI may act on."""
    monkeypatch.setattr(settings, "database_url", TEST_DB_URL)
    monkeypatch.setattr(settings, "email_digest_test_recipients", OWNER)
    monkeypatch.setattr(settings, "resend_api_key", "re_test_not_a_real_key")
    monkeypatch.setattr(settings, "email_link_secret", SECRET)
    monkeypatch.setattr(settings, "email_digest_min_jobs", 2)
    monkeypatch.setattr(settings, "email_digest_max_jobs", 10)
    monkeypatch.setattr(settings, "email_digest_min_confidence", 0.9)
    monkeypatch.setattr(settings, "email_digest_min_subcategory_confidence", 0.6)
    monkeypatch.setattr(settings, "posthog_project_token", None)


@pytest.fixture(autouse=True)
def resend_api(monkeypatch: pytest.MonkeyPatch) -> FakeResend:
    fake = FakeResend()
    monkeypatch.setattr(resend.Emails, "send", staticmethod(fake.send))
    # The sender sets these SDK globals on each call; restore them afterwards.
    monkeypatch.setattr(resend, "api_key", None)
    monkeypatch.setattr(resend, "default_http_client", None)
    return fake


@pytest.fixture(autouse=True)
def posthog(monkeypatch: pytest.MonkeyPatch) -> FakePostHog:
    fake = FakePostHog()
    monkeypatch.setattr(posthog_client, "get_posthog", lambda: fake)
    return fake


@pytest.fixture(autouse=True)
def clean_enrichment(db_conn, clean_tables, seed_taxonomy):
    """``job_enrichment`` has no FK to anything ``_clear_tables`` truncates."""
    with db_conn.cursor() as cur:
        cur.execute("TRUNCATE job_enrichment")
    db_conn.commit()


# --- seeding and reading ---------------------------------------------------------------


def _account(
    conn,
    email: str,
    *,
    auth0_id: str | None = None,
    last_visit_at: datetime | None = None,
    daily_updates_enabled: bool = True,
    subcategory: list[str] | None = None,
) -> str:
    """An account meeting every D1 rule, saved filters = Software Engineering."""
    user_id = uuid.uuid4().hex
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO users (id, auth0_id, email, created_at, updated_at,"
            " email_verified, daily_updates_enabled, last_visit_at)"
            " VALUES (%s, %s, %s, %s, %s, true, %s, %s)",
            (
                user_id,
                auth0_id or f"auth0|{user_id[:12]}",
                email,
                "2026-01-01T00:00:00Z",
                "2026-01-01T00:00:00Z",
                daily_updates_enabled,
                last_visit_at or WINDOW_END - timedelta(days=1),
            ),
        )
    conn.commit()
    upsert_saved_filters(
        conn,
        user_id,
        recent_time_window="24h",
        trend_time_window="90d",
        locations=[],
        category=["software_engineering"],
        level=[],
        subcategory=subcategory or [],
        recent_active_keyword_list_id=None,
        trend_active_keyword_list_id=None,
        company_category=[],
    )
    return user_id


def _owner(conn, **kwargs: Any) -> str:
    return _account(conn, OWNER, auth0_id=OWNER_SUB, **kwargs)


def _job(
    conn,
    job_id: str,
    created_at: datetime,
    *,
    confidence: float = 0.95,
    subcategories: list[str] | None = None,
    subcategory_confidence: float | None = None,
) -> str:
    _insert_job(
        conn,
        _make_job(
            {
                "id": job_id,
                "company": "acme",
                "source_id": "greenhouse_api",
                "title": f"Backend Engineer {job_id}",
                "url": f"https://jobs.example.com/{job_id}",
                "status": "OPEN",
                "created_at": created_at.isoformat(),
                "first_seen_at": created_at.isoformat(),
                "last_seen_at": created_at.isoformat(),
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
        cur.execute("INSERT INTO email_suppressions (email, reason) VALUES (%s, 'bounce')", (email,))
    conn.commit()


def _rows(conn, query: str, *params: Any) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(query, params)
        rows = [dict(row) for row in cur.fetchall()]
    conn.commit()
    return rows


def _sends(conn) -> list[dict[str, Any]]:
    return _rows(conn, "SELECT * FROM email_digest_sends ORDER BY id")


def _send_jobs(conn, send_id: int) -> list[str]:
    rows = _rows(
        conn,
        "SELECT job_id FROM email_digest_send_jobs WHERE send_id = %s ORDER BY position",
        send_id,
    )
    return [row["job_id"] for row in rows]


def _nothing_written(conn) -> bool:
    counts = _rows(
        conn,
        "SELECT (SELECT count(*) FROM email_digest_sends) AS sends,"
        " (SELECT count(*) FROM email_digest_send_jobs) AS send_jobs,"
        " (SELECT count(*) FROM email_digest_runs) AS runs",
    )[0]
    return counts == {"sends": 0, "send_jobs": 0, "runs": 0}


def _user(conn, user_id: str) -> dict[str, Any]:
    return _rows(
        conn,
        "SELECT daily_updates_enabled, daily_updates_changed_at, updated_at"
        " FROM users WHERE id = %s",
        user_id,
    )[0]


def _cli(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, list[dict[str, Any]]]:
    code = cli.main(list(argv))
    out = capsys.readouterr().out
    return code, [json.loads(line) for line in out.splitlines() if line.strip()]


def _simulate(capsys, *extra: str, run_date: date = RUN_DATE) -> tuple[int, list[dict[str, Any]]]:
    return _cli(capsys, "simulate", "--date", run_date.isoformat(), *extra)


# --- dry run ---------------------------------------------------------------------------


def test_the_dry_run_prints_the_digest_and_writes_nothing(db_conn, capsys, resend_api, posthog):
    owner = _owner(db_conn)
    _job(db_conn, "older", WINDOW_END - timedelta(hours=5))
    _job(db_conn, "newer", WINDOW_END - timedelta(hours=1))
    _job(db_conn, "unsure", WINDOW_END - timedelta(hours=2), confidence=0.5)
    before = _user(db_conn, owner)

    code, [line] = _simulate(capsys)

    assert code == 0
    assert line["command"] == "simulate"
    assert line["status"] == "would_send"
    assert line["dry_run"] is True
    assert (line["user_id"], line["to"]) == (owner, OWNER)
    assert line["run_date"] == "2026-07-15"
    # The send would carry the admin send-test's subject.
    assert line["subject"].startswith("[TEST] 2 new jobs · posted ")
    assert (line["job_count"], line["cleared_count"], line["min_jobs"]) == (2, 2, 2)
    # Newest first, the confidence bar applied.
    assert [(j["title"], j["company"], j["confidence"], j["url"]) for j in line["jobs"]] == [
        ("Backend Engineer newer", "acme", 0.95, "https://jobs.example.com/newer"),
        ("Backend Engineer older", "acme", 0.95, "https://jobs.example.com/older"),
    ]
    assert (line["send_id"], line["resend_message_id"]) == (None, None)

    assert _nothing_written(db_conn)
    assert _user(db_conn, owner) == before
    assert resend_api.sent == []
    assert posthog.captures == []


@pytest.mark.parametrize(("subcategory_bar", "listed"), [(0.6, ["sc-70"]), (0.9, [])])
def test_the_dry_run_applies_the_configured_subcategory_bar(
    db_conn, capsys, monkeypatch, subcategory_bar, listed
):
    monkeypatch.setattr(settings, "email_digest_min_subcategory_confidence", subcategory_bar)
    _owner(db_conn, subcategory=["backend"])
    _job(db_conn, "sc-70", WINDOW_END - timedelta(hours=1),
         subcategories=["backend"], subcategory_confidence=0.7)

    _, [line] = _simulate(capsys)

    assert [job["job_id"] for job in line["jobs"]] == listed


# --- the window ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("run_date", "window_start", "window_end"),
    [
        # 5pm CDT (UTC-5) = 22:00 UTC.
        (date(2026, 7, 15), "2026-07-14T22:00:00+00:00", "2026-07-15T22:00:00+00:00"),
        # 5pm CST (UTC-6) = 23:00 UTC.
        (date(2026, 1, 15), "2026-01-14T23:00:00+00:00", "2026-01-15T23:00:00+00:00"),
        # Clocks went back at 2am on Sunday 2026-11-01: still exactly 24 hours,
        # so the window opens at 6pm CDT the day before.
        (date(2026, 11, 1), "2026-10-31T23:00:00+00:00", "2026-11-01T23:00:00+00:00"),
        # Clocks went forward at 2am on Sunday 2026-03-08: opens at 4pm CST.
        (date(2026, 3, 8), "2026-03-07T22:00:00+00:00", "2026-03-08T22:00:00+00:00"),
    ],
)
def test_the_window_is_the_24_hours_before_5pm_chicago(
    db_conn, capsys, run_date, window_start, window_end
):
    _owner(db_conn)

    code, [line] = _simulate(capsys, run_date=run_date)

    assert code == 0
    assert (line["window_start"], line["window_end"]) == (window_start, window_end)


def test_a_closed_window_lists_and_sends_only_jobs_created_inside_it(
    db_conn, capsys, resend_api
):
    _owner(db_conn)
    _job(db_conn, "just-inside", WINDOW_END - timedelta(minutes=1))
    # The newest job, and it clears the bar, but it came after that day's 5pm.
    _job(db_conn, "after-5pm", WINDOW_END + timedelta(minutes=1))
    # The run reaches 2 hours before the window's start (the created_at overlap).
    _job(db_conn, "in-the-overlap", WINDOW_START - timedelta(hours=1))
    _job(db_conn, "before-the-overlap", WINDOW_START - timedelta(hours=2, minutes=1))

    code, [line] = _simulate(capsys)

    assert code == 0
    assert line["status"] == "would_send"
    assert [j["job_id"] for j in line["jobs"]] == ["just-inside", "in-the-overlap"]
    assert line["cleared_count"] == 2
    assert line["subject"].startswith("[TEST] 2 new jobs · posted ")

    # The send is what the dry run showed: that 5pm has passed, and the job
    # created after it stays out of the email as it does out of the dry run.
    code, [line] = _simulate(capsys, "--send")

    assert code == 0
    assert line["status"] == "sent"
    assert [j["job_id"] for j in line["jobs"]] == ["just-inside", "in-the-overlap"]
    [message] = resend_api.sent
    assert message["params"]["to"] == [OWNER]
    assert message["params"]["subject"].startswith("[TEST] 2 new jobs · posted ")
    assert "Backend Engineer just-inside" in message["params"]["text"]
    assert "Backend Engineer in-the-overlap" in message["params"]["text"]
    assert "after-5pm" not in message["params"]["text"]
    assert "after-5pm" not in message["params"]["html"]
    [row] = _sends(db_conn)
    assert (row["test_mode"], row["status"], row["job_count"]) == (True, "sent", 2)
    assert _send_jobs(db_conn, row["id"]) == ["just-inside", "in-the-overlap"]


# --- --send ----------------------------------------------------------------------------------


def test_send_records_a_test_send_and_the_real_run_still_sends_the_same_jobs(
    db_conn, capsys, resend_api, posthog
):
    owner = _owner(db_conn)
    _job(db_conn, "older", WINDOW_END - timedelta(hours=5))
    _job(db_conn, "newer", WINDOW_END - timedelta(hours=1))

    code, [line] = _simulate(capsys, "--send")

    assert code == 0
    assert (line["status"], line["dry_run"]) == ("sent", False)
    [message] = resend_api.sent
    assert message["params"]["to"] == [OWNER]
    assert message["params"]["subject"].startswith("[TEST] 2 new jobs · posted ")
    # The dry-run line names the subject the send actually used.
    assert line["subject"] == message["params"]["subject"]
    assert line["resend_message_id"] == "re_sim_1"
    assert [j["job_id"] for j in line["jobs"]] == ["newer", "older"]
    [simulated] = _sends(db_conn)
    assert line["send_id"] == simulated["id"]
    assert (simulated["user_id"], simulated["test_mode"], simulated["status"]) == (
        owner,
        True,
        "sent",
    )
    assert simulated["run_date"] == RUN_DATE
    assert simulated["resend_message_id"] == "re_sim_1"
    assert _send_jobs(db_conn, simulated["id"]) == ["newer", "older"]
    # The admin send-test's event, flushed before the process ends.
    assert posthog.log == [
        (
            "capture",
            {
                "event": "email_digest_sent",
                "distinct_id": OWNER_SUB,
                "properties": {
                    "job_count": 2,
                    "run_date": "2026-07-15",
                    "test_mode": True,
                    "email_send_id": simulated["id"],
                },
            },
        ),
        ("shutdown", None),
    ]

    # That day's real 5pm run: the simulated send moved neither the window nor
    # the never-resend rule, and did not take the day's one real digest.
    result = asyncio.run(
        run_daily_digest(
            db_conn,
            sender=resend_sender_from_settings(settings),
            run_date=RUN_DATE,
            config=settings,
            clock=lambda: WINDOW_END,
            send_interval=0,
        )
    )

    assert (result.ran, result.sent, result.failed) == (True, 1, 0)
    assert resend_api.recipients == [OWNER, OWNER]
    assert resend_api.sent[1]["params"]["subject"] == "2 new jobs · posted 1h ago"
    _, real = _sends(db_conn)
    assert (real["user_id"], real["test_mode"], real["status"]) == (owner, False, "sent")
    assert _send_jobs(db_conn, real["id"]) == ["newer", "older"]


def test_one_job_sends_only_with_force(db_conn, capsys, resend_api):
    _owner(db_conn)
    _job(db_conn, "lonely", WINDOW_END - timedelta(hours=1))

    code, [line] = _simulate(capsys, "--send")

    assert code == 3
    assert (line["status"], line["cleared_count"], line["min_jobs"]) == ("below_min", 1, 2)
    assert resend_api.sent == []
    assert _nothing_written(db_conn)

    code, [line] = _simulate(capsys, "--send", "--force")

    assert code == 0
    assert line["status"] == "sent"
    assert [j["job_id"] for j in line["jobs"]] == ["lonely"]
    [only] = [m["params"]["subject"] for m in resend_api.sent]
    assert only.startswith("[TEST] 1 new job · posted ")
    [row] = _sends(db_conn)
    assert (row["test_mode"], row["job_count"]) == (True, 1)


def test_zero_jobs_never_sends_even_with_force(db_conn, capsys, resend_api, posthog):
    _owner(db_conn)
    _job(db_conn, "too-unsure", WINDOW_END - timedelta(hours=1), confidence=0.5)

    code, [line] = _simulate(capsys, "--send", "--force")

    assert code == 3
    assert (line["status"], line["job_count"], line["jobs"]) == ("no_jobs", 0, [])
    assert resend_api.sent == []
    assert posthog.captures == []
    assert _nothing_written(db_conn)


# --- refusals --------------------------------------------------------------------------------


@pytest.mark.parametrize("by", ["--email", "--user-id"])
def test_a_reader_who_is_not_a_test_recipient_is_refused(
    db_conn, capsys, resend_api, by
):
    _owner(db_conn)
    reader = _account(db_conn, READER)
    _job(db_conn, "a", WINDOW_END - timedelta(hours=2))
    _job(db_conn, "b", WINDOW_END - timedelta(hours=1))

    for extra in ([], ["--send"]):
        code, [line] = _simulate(capsys, by, READER if by == "--email" else reader, *extra)

        assert code == 2
        assert (line["status"], line["reason"]) == ("refused", "not_a_test_recipient")
        assert line["jobs"] == []
        if by == "--user-id":
            # A wrong id must not put someone else's address in the transcript.
            assert (line["user_id"], line["to"]) == (reader, None)
            assert READER not in json.dumps(line)
    assert resend_api.sent == []
    assert _nothing_written(db_conn)


def test_the_cli_simulates_only_the_test_recipients_though_the_run_mails_everyone(
    db_conn, capsys, resend_api
):
    # READER meets every rule, so the daily run would mail them; the CLI must not.
    owner = _owner(db_conn)
    _account(db_conn, READER)
    _job(db_conn, "a", WINDOW_END - timedelta(hours=2))
    _job(db_conn, "b", WINDOW_END - timedelta(hours=1))

    code, lines = _simulate(capsys, "--send")

    assert code == 0
    assert [(line["user_id"], line["status"]) for line in lines] == [(owner, "sent")]
    assert resend_api.recipients == [OWNER]


def test_no_test_recipients_refuses_everyone(db_conn, capsys, resend_api, monkeypatch):
    monkeypatch.setattr(settings, "email_digest_test_recipients", "")
    _owner(db_conn)
    _job(db_conn, "a", WINDOW_END - timedelta(hours=2))
    _job(db_conn, "b", WINDOW_END - timedelta(hours=1))

    code, [line] = _simulate(capsys, "--send", "--email", OWNER)

    assert code == 2
    assert (line["status"], line["reason"]) == ("refused", "no_test_recipients")
    assert resend_api.sent == []
    assert _nothing_written(db_conn)


def test_a_suppressed_address_is_refused(db_conn, capsys, resend_api):
    _owner(db_conn)
    _suppress(db_conn, OWNER)
    _job(db_conn, "a", WINDOW_END - timedelta(hours=2))
    _job(db_conn, "b", WINDOW_END - timedelta(hours=1))

    code, [line] = _simulate(capsys, "--send")

    assert code == 2
    assert (line["status"], line["reason"]) == ("refused", "suppressed")
    assert resend_api.sent == []
    assert _nothing_written(db_conn)


@pytest.mark.parametrize("missing", ["resend_api_key", "email_link_secret"])
def test_send_needs_the_resend_key_and_the_link_secret(
    db_conn, capsys, resend_api, monkeypatch, missing
):
    monkeypatch.setattr(settings, missing, None)
    _owner(db_conn)
    _job(db_conn, "a", WINDOW_END - timedelta(hours=2))
    _job(db_conn, "b", WINDOW_END - timedelta(hours=1))

    code, [line] = _simulate(capsys, "--send")

    assert code == 2
    assert (line["status"], line["reason"]) == ("refused", "not_configured")
    assert resend_api.sent == []
    assert _nothing_written(db_conn)

    # A dry run needs neither.
    code, [line] = _simulate(capsys)
    assert (code, line["status"]) == (0, "would_send")


# U+0130, LATIN CAPITAL LETTER I WITH DOT ABOVE. Unicode lower-cases it to "i"
# plus a combining dot above (U+0069 U+0307), which is what Python's
# str.lower() does, so this is NOT the test recipient's address. glibc's
# en_US.utf8 (the local and CI Postgres) lower-cases it to a plain "i", so SQL
# ``lower(email) = lower('admin@example.com')`` finds this account.
TYPED = "admin@example.com"
LOOKALIKE = "admİn@example.com"


def _sql_lower_folds_the_lookalike(conn) -> bool:
    [row] = _rows(conn, "SELECT lower(%s) = lower(%s) AS same", LOOKALIKE, TYPED)
    return bool(row["same"])


@pytest.fixture
def lookalike_only(db_conn, monkeypatch: pytest.MonkeyPatch) -> None:
    """The test recipient has no account; one account's address only SQL-lowers to it."""
    assert LOOKALIKE.lower() != TYPED  # the oracle: these are different addresses
    if not _sql_lower_folds_the_lookalike(db_conn):
        pytest.skip("this database's lower() keeps U+0130 apart; the mix-up cannot happen")
    monkeypatch.setattr(settings, "email_digest_test_recipients", TYPED)


@pytest.mark.parametrize("who", [["--email", TYPED], []], ids=["--email", "no-flag"])
def test_send_refuses_an_account_whose_stored_address_is_not_a_test_recipient(
    db_conn, capsys, resend_api, posthog, lookalike_only, who
):
    # deliver_digest sends to any address, so the CLI's test-recipient rule is
    # the only thing between this account and an email.
    _account(db_conn, LOOKALIKE)
    _job(db_conn, "a", WINDOW_END - timedelta(hours=2))
    _job(db_conn, "b", WINDOW_END - timedelta(hours=1))

    code, [line] = _simulate(capsys, *who, "--send")

    assert code == 2
    assert (line["status"], line["reason"]) == ("refused", "not_a_test_recipient")
    assert resend_api.sent == []
    assert posthog.captures == []
    assert _nothing_written(db_conn)
    # Nor does the refusal print that other account's address.
    assert LOOKALIKE not in json.dumps(line, ensure_ascii=False)


def test_resubscribe_refuses_an_account_whose_stored_address_is_not_a_test_recipient(
    db_conn, capsys, posthog, lookalike_only
):
    other = _account(db_conn, LOOKALIKE, daily_updates_enabled=False)

    code, [line] = _cli(capsys, "resubscribe", "--email", TYPED)

    assert code == 2
    assert (line["status"], line["reason"]) == ("refused", "not_a_test_recipient")
    row = _user(db_conn, other)
    assert (row["daily_updates_enabled"], row["daily_updates_changed_at"]) == (False, None)
    assert posthog.captures == []
    assert LOOKALIKE not in json.dumps(line, ensure_ascii=False)


def test_an_unknown_address_is_refused(db_conn, capsys, monkeypatch):
    monkeypatch.setattr(settings, "email_digest_test_recipients", f"{OWNER},nobody@example.com")
    owner = _owner(db_conn)

    code, lines = _simulate(capsys)

    assert code == 2
    by_to = {line["to"]: line for line in lines}
    assert (by_to["nobody@example.com"]["status"], by_to["nobody@example.com"]["reason"]) == (
        "refused",
        "unknown_user",
    )
    assert (by_to[OWNER]["user_id"], by_to[OWNER]["status"]) == (owner, "no_jobs")


# --- resubscribe ---------------------------------------------------------------------------


def test_resubscribe_restores_daily_updates_like_the_toggle(db_conn, capsys, posthog):
    owner = _owner(db_conn, daily_updates_enabled=False)
    before = datetime.now(timezone.utc)

    code, [line] = _cli(capsys, "resubscribe", "--email", OWNER)

    after = datetime.now(timezone.utc)
    assert code == 0
    assert (line["command"], line["status"], line["user_id"]) == (
        "resubscribe",
        "resubscribed",
        owner,
    )
    row = _user(db_conn, owner)
    assert row["daily_updates_enabled"] is True
    assert before <= row["daily_updates_changed_at"] <= after
    assert datetime.fromisoformat(row["updated_at"]) == row["daily_updates_changed_at"]
    assert line["daily_updates_changed_at"] == row["daily_updates_changed_at"].isoformat()
    assert posthog.log == [
        (
            "capture",
            {
                "event": "email_resubscribed",
                "distinct_id": OWNER_SUB,
                "properties": {"source": "cli"},
            },
        ),
        ("shutdown", None),
    ]

    # A second run changes nothing and captures nothing.
    code, [line] = _cli(capsys, "resubscribe", "--user-id", owner)

    assert (code, line["status"], line["posthog_event"]) == (0, "already_subscribed", None)
    assert _user(db_conn, owner) == row
    assert len(posthog.captures) == 1


def test_resubscribe_refuses_anyone_but_a_test_recipient(db_conn, capsys, posthog):
    reader = _account(db_conn, READER, daily_updates_enabled=False)

    code, [line] = _cli(capsys, "resubscribe", "--user-id", reader)

    assert code == 2
    assert (line["status"], line["reason"]) == ("refused", "not_a_test_recipient")
    assert (line["user_id"], line["to"]) == (reader, None)
    assert READER not in json.dumps(line)
    assert _user(db_conn, reader)["daily_updates_enabled"] is False
    assert _user(db_conn, reader)["daily_updates_changed_at"] is None
    assert posthog.captures == []


def test_the_toggle_and_the_cli_share_one_path(client, db_conn, capsys, posthog, monkeypatch):
    # conftest's test_app signs requests in as test@example.com (auth0|test_user_123).
    monkeypatch.setattr(settings, "email_digest_test_recipients", "test@example.com")
    caller = _account(db_conn, "test@example.com", auth0_id="auth0|test_user_123")

    response = client.put(
        "/api/users/email-preferences", json={"dailyUpdatesEnabled": False}
    )
    assert response.status_code == 200, response.text
    off_at = _user(db_conn, caller)["daily_updates_changed_at"]

    code, [line] = _cli(capsys, "resubscribe", "--email", "test@example.com")

    assert (code, line["status"]) == (0, "resubscribed")
    assert _user(db_conn, caller)["daily_updates_changed_at"] > off_at
    assert client.get("/api/users/email-preferences").json()["dailyUpdatesEnabled"] is True
    assert [(c["event"], c["distinct_id"], c["properties"]) for c in posthog.captures] == [
        ("email_unsubscribed", "auth0|test_user_123", {"source": "toggle"}),
        ("email_resubscribed", "auth0|test_user_123", {"source": "cli"}),
    ]


# --- as production runs it ----------------------------------------------------------------


def _subprocess_env() -> dict[str, str]:
    """Only what the container would set; nothing from this shell's own config."""
    backend = Path(__file__).resolve().parents[2]
    return {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        # /app in the image holds api/ and scripts/; here they are two roots.
        "PYTHONPATH": os.pathsep.join([str(backend), str(backend.parents[1])]),
        "DATABASE_URL": TEST_DB_URL,
        "PYTEST_SCHEMA": os.environ["PYTEST_SCHEMA"],
        "EMAIL_DIGEST_TEST_RECIPIENTS": OWNER,
    }


def test_it_runs_as_a_module_with_json_on_stdout_and_logs_on_stderr(db_conn, tmp_path):
    owner = _owner(db_conn)
    _job(db_conn, "a", WINDOW_END - timedelta(hours=2))
    _job(db_conn, "b", WINDOW_END - timedelta(hours=1))

    done = subprocess.run(
        [sys.executable, "-m", "api.cli.email_digest_simulate", "simulate",
         "--date", "2026-07-15", "--user-id", owner],
        cwd=tmp_path,  # no .env file to pick up
        env=_subprocess_env(),
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert done.returncode == 0, done.stderr
    [line] = [json.loads(text) for text in done.stdout.splitlines()]
    assert (line["status"], line["to"], line["job_count"]) == ("would_send", OWNER, 2)
    assert "Connecting to PostgreSQL" in done.stderr


def test_it_loads_neither_the_app_nor_the_worker(db_conn, tmp_path):
    owner = _owner(db_conn)
    probe = (
        "import json, sys\n"
        "from api.cli import email_digest_simulate as cli\n"
        f"code = cli.main(['simulate', '--date', '2026-07-15', '--user-id', {owner!r}])\n"
        "loaded = sorted(m for m in sys.modules if m == 'api.main' or m.startswith('api.tasks')"
        " or m.split('.')[0] in ('procrastinate', 'uvicorn'))\n"
        "print('LOADED ' + json.dumps(loaded))\n"
        "sys.exit(code)\n"
    )

    done = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=tmp_path,
        env=_subprocess_env(),
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert done.returncode == 0, done.stderr
    [loaded] = [text for text in done.stdout.splitlines() if text.startswith("LOADED ")]
    assert json.loads(loaded.removeprefix("LOADED ")) == []
