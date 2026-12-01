"""The email digest's public links (routers/email.py, PLAN §6).

``GET|HEAD /api/email/c/{token}`` (the tracked job link) and
``GET|POST /api/email/u/{token}`` (unsubscribe), through the FastAPI test client
against real Postgres. The click is logged in a BackgroundTask on its OWN pooled
connection (the redirect must not wait on the database), so this module runs
the real connection pool, pinned to the module's test schema.
"""

from __future__ import annotations

import html
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urljoin

import pytest

from api.config import settings
from api.dependencies import close_pool, init_pool
from api.services import posthog_client
from api.services.email_tokens import mint_click_token, mint_unsubscribe_token
from api.services.rate_limit import email_click_rate_limiter, email_unsubscribe_rate_limiter

from .conftest import TEST_DB_URL, _insert_job, _insert_user, _make_job, _make_user

SECRET = "test-link-secret"
SITE = "https://site.example"
BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


# ---------------------------------------------------------------- fixtures


@pytest.fixture(scope="module", autouse=True)
def pool(db_conn):
    """The real FastAPI pool. ``db_conn`` has set PYTEST_SCHEMA, which get_db pins."""
    init_pool(TEST_DB_URL, minconn=1, maxconn=4, timeout=2.0)
    yield
    close_pool()


@pytest.fixture
def database_down():
    """No pool: every pooled checkout raises, as when the database is unreachable."""
    close_pool()
    yield
    init_pool(TEST_DB_URL, minconn=1, maxconn=4, timeout=2.0)


@pytest.fixture(autouse=True)
def email_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "email_link_secret", SECRET)
    monkeypatch.setattr(settings, "public_site_url", SITE)


@pytest.fixture(autouse=True)
def fresh_rate_limits():
    email_click_rate_limiter.reset()
    email_unsubscribe_rate_limiter.reset()
    yield
    email_click_rate_limiter.reset()
    email_unsubscribe_rate_limiter.reset()


class FakePostHog:
    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[dict[str, Any]] = []
        self.fail = fail

    def capture(self, event, *, distinct_id, properties):
        if self.fail:
            raise RuntimeError("simulated PostHog outage")
        self.calls.append({"event": event, "distinct_id": distinct_id, "properties": properties})


@pytest.fixture
def posthog(monkeypatch: pytest.MonkeyPatch) -> FakePostHog:
    fake = FakePostHog()
    monkeypatch.setattr(posthog_client, "get_posthog", lambda: fake)
    return fake


# ----------------------------------------------------------------- helpers


def _seed_reader(db_conn, **overrides: Any) -> dict:
    user = _make_user(
        {"email": "reader@example.com", "auth0_id": "google-oauth2|reader1", **overrides}
    )
    _insert_user(db_conn, user)
    return user


def _seed_send(db_conn, user_id: str, *, sent_ago: timedelta = timedelta(hours=1)) -> int:
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO email_digest_sends"
            " (user_id, run_date, sent_at, to_email, job_count, resend_message_id, status)"
            " VALUES (%s, current_date, now() - %s, 'reader@example.com', 2, %s, 'sent')"
            " RETURNING id",
            (user_id, sent_ago, f"msg-{user_id}"),
        )
        send_id = cur.fetchone()["id"]
    db_conn.commit()
    return send_id


def _seed_job(db_conn, *, status: str = "OPEN", hours_old: float = 5) -> dict:
    seen = (datetime.now(timezone.utc) - timedelta(hours=hours_old)).isoformat()
    job = _make_job(
        {
            "source_id": "greenhouse",
            "company": "acme",
            "url": "https://boards.example.com/acme/jobs/123?gh_src=email",
            "status": status,
            "first_seen_at": seen,
            "last_seen_at": seen,
        }
    )
    _insert_job(db_conn, job)
    return job


def _token_for(send_id: int, job: dict) -> str:
    return mint_click_token(
        send_id=send_id, source_id=job["source_id"], job_id=job["id"], job_url=job["url"]
    )


def _click(client, token: str, *, user_agent: str = BROWSER_UA, ip: str | None = None):
    headers = {"User-Agent": user_agent}
    if ip:
        headers["X-Forwarded-For"] = ip
    return client.get(f"/api/email/c/{token}", headers=headers, follow_redirects=False)


def _clicks(db_conn) -> list[dict]:
    with db_conn.cursor() as cur:
        cur.execute("SELECT * FROM job_apply_clicks ORDER BY id")
        rows = [dict(r) for r in cur.fetchall()]
    db_conn.commit()
    return rows


def _daily_updates(db_conn, user_id: str) -> bool:
    with db_conn.cursor() as cur:
        cur.execute("SELECT daily_updates_enabled FROM users WHERE id = %s", (user_id,))
        value = cur.fetchone()["daily_updates_enabled"]
    db_conn.commit()
    return value


# ------------------------------------------------------------------- click


class TestClickRedirect:
    def test_a_valid_token_redirects_to_the_job_and_logs_the_click(
        self, client, db_conn, posthog
    ):
        user = _seed_reader(db_conn)
        send_id = _seed_send(db_conn, user["id"])
        job = _seed_job(db_conn, hours_old=5)

        resp = _click(client, _token_for(send_id, job))

        assert resp.status_code == 302
        assert resp.headers["location"] == job["url"]
        assert resp.headers["cache-control"] == "no-store"
        [row] = _clicks(db_conn)
        assert row["surface"] == "email"
        assert row["email_send_id"] == send_id
        assert row["user_id"] == user["id"]
        assert (row["source_id"], row["job_id"]) == (job["source_id"], job["id"])
        assert row["session_id"] is None
        assert row["suspected_bot"] is False
        # Computed by the server from first_seen_at, like an on-site Apply press.
        assert abs(row["job_age_seconds"] - 5 * 3600) < 120
        assert posthog.calls == [
            {
                "event": "job_apply_clicked",
                "distinct_id": "google-oauth2|reader1",
                "properties": {
                    "source_id": job["source_id"],
                    "job_id": job["id"],
                    "surface": "email",
                    "job_age_seconds": row["job_age_seconds"],
                    "email_send_id": send_id,
                    "suspected_bot": False,
                },
            }
        ]

    def test_a_closed_job_still_redirects_to_its_posting_and_is_logged(self, client, db_conn):
        user = _seed_reader(db_conn)
        send_id = _seed_send(db_conn, user["id"])
        job = _seed_job(db_conn, status="CLOSED")

        resp = _click(client, _token_for(send_id, job))

        assert resp.status_code == 302
        assert resp.headers["location"] == job["url"]
        assert len(_clicks(db_conn)) == 1

    def test_a_job_gone_from_the_db_still_redirects_and_is_logged_without_an_age(
        self, client, db_conn
    ):
        user = _seed_reader(db_conn)
        send_id = _seed_send(db_conn, user["id"])
        token = mint_click_token(
            send_id=send_id, source_id="lever", job_id="vanished",
            job_url="https://jobs.example.com/vanished",
        )

        resp = _click(client, token)

        assert resp.headers["location"] == "https://jobs.example.com/vanished"
        [row] = _clicks(db_conn)
        assert (row["source_id"], row["job_id"]) == ("lever", "vanished")
        assert row["job_age_seconds"] is None

    @pytest.mark.parametrize("bad", ["garbage", "abc.def", "x" * 300])
    def test_an_invalid_token_redirects_home_and_logs_nothing(
        self, client, db_conn, posthog, bad
    ):
        resp = _click(client, bad)
        assert resp.status_code == 302
        assert resp.headers["location"] == SITE
        assert _clicks(db_conn) == []
        assert posthog.calls == []

    def test_a_token_whose_target_was_changed_redirects_home_not_to_the_new_target(
        self, client, db_conn
    ):
        user = _seed_reader(db_conn)
        send_id = _seed_send(db_conn, user["id"])
        job = _seed_job(db_conn)
        _, signature = _token_for(send_id, job).split(".")
        forged_payload = mint_click_token(
            send_id=send_id, source_id="x", job_id="y", job_url="https://evil.example.com/"
        ).split(".")[0]

        resp = _click(client, f"{forged_payload}.{signature}")

        assert resp.headers["location"] == SITE
        assert _clicks(db_conn) == []

    def test_without_a_link_secret_every_token_redirects_home(
        self, client, db_conn, monkeypatch
    ):
        user = _seed_reader(db_conn)
        token = _token_for(_seed_send(db_conn, user["id"]), _seed_job(db_conn))
        monkeypatch.setattr(settings, "email_link_secret", None)

        resp = _click(client, token)

        assert resp.headers["location"] == SITE
        assert _clicks(db_conn) == []

    def test_head_redirects_but_logs_nothing(self, client, db_conn, posthog):
        user = _seed_reader(db_conn)
        job = _seed_job(db_conn)
        token = _token_for(_seed_send(db_conn, user["id"]), job)

        resp = client.head(f"/api/email/c/{token}", follow_redirects=False)

        assert resp.status_code == 302
        assert resp.headers["location"] == job["url"]
        assert _clicks(db_conn) == []
        assert posthog.calls == []

    def test_a_send_that_no_longer_exists_redirects_and_logs_nothing(
        self, client, db_conn, posthog, caplog
    ):
        user = _seed_reader(db_conn)
        send_id = _seed_send(db_conn, user["id"])
        job = _seed_job(db_conn)
        token = _token_for(send_id, job)
        # Deleting the user CASCADEs the send away; there is nobody to log against.
        with db_conn.cursor() as cur:
            cur.execute("DELETE FROM users WHERE id = %s", (user["id"],))
        db_conn.commit()

        with caplog.at_level(logging.WARNING, logger="api.services.email_links"):
            resp = _click(client, token)

        assert resp.status_code == 302
        assert resp.headers["location"] == job["url"]
        assert _clicks(db_conn) == []
        assert posthog.calls == []
        assert any("no such send" in r.getMessage() for r in caplog.records)

    def test_a_logging_failure_never_changes_the_redirect(
        self, client, db_conn, posthog, caplog, database_down
    ):
        token = mint_click_token(
            send_id=1, source_id="greenhouse", job_id="1", job_url="https://jobs.example.com/1"
        )

        with caplog.at_level(logging.ERROR, logger="api.routers.email"):
            resp = _click(client, token)

        assert resp.status_code == 302
        assert resp.headers["location"] == "https://jobs.example.com/1"
        assert posthog.calls == []
        assert any("Failed to log the email click" in r.getMessage() for r in caplog.records)

    def test_a_posthog_failure_never_changes_the_redirect_or_the_row(
        self, client, db_conn, monkeypatch
    ):
        monkeypatch.setattr(posthog_client, "get_posthog", lambda: FakePostHog(fail=True))
        user = _seed_reader(db_conn)
        job = _seed_job(db_conn)

        resp = _click(client, _token_for(_seed_send(db_conn, user["id"]), job))

        assert resp.headers["location"] == job["url"]
        assert len(_clicks(db_conn)) == 1

    def test_an_over_limit_click_still_redirects_but_is_not_logged(self, client, db_conn):
        user = _seed_reader(db_conn)
        job = _seed_job(db_conn)
        token = _token_for(_seed_send(db_conn, user["id"]), job)
        for _ in range(settings.email_link_rate_limit_max):
            email_click_rate_limiter.check("203.0.113.9")

        resp = _click(client, token, ip="203.0.113.9")

        assert resp.status_code == 302
        assert resp.headers["location"] == job["url"]
        assert _clicks(db_conn) == []
        # The limit is per IP: another reader is unaffected.
        _click(client, token, ip="198.51.100.7")
        assert len(_clicks(db_conn)) == 1


class TestBotHeuristics:
    @pytest.mark.parametrize(
        "user_agent",
        [
            "",
            "   ",
            "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
            "Barracuda Sentinel (EE)",
            "Mozilla/5.0 Proofpoint URL Defense",
            "Mimecast URL Protect",
            "Mozilla/5.0 (Windows NT 5.1) Firefox/11.0 (via ggpht.com GoogleImageProxy)",
            "python-requests/2.32.3",
            "curl/8.4.0",
        ],
    )
    def test_a_scanner_user_agent_is_a_suspected_bot(self, client, db_conn, user_agent):
        user = _seed_reader(db_conn)
        job = _seed_job(db_conn)
        token = _token_for(_seed_send(db_conn, user["id"]), job)

        resp = _click(client, token, user_agent=user_agent)

        assert resp.headers["location"] == job["url"]
        [row] = _clicks(db_conn)
        assert row["suspected_bot"] is True

    def test_a_browser_click_within_ten_seconds_of_the_send_is_a_suspected_bot(
        self, client, db_conn, posthog
    ):
        user = _seed_reader(db_conn)
        job = _seed_job(db_conn)
        token = _token_for(_seed_send(db_conn, user["id"], sent_ago=timedelta(0)), job)

        _click(client, token)

        [row] = _clicks(db_conn)
        assert row["suspected_bot"] is True
        assert posthog.calls[0]["properties"]["suspected_bot"] is True

    def test_a_browser_click_after_ten_seconds_is_a_person(self, client, db_conn):
        user = _seed_reader(db_conn)
        job = _seed_job(db_conn)
        token = _token_for(_seed_send(db_conn, user["id"], sent_ago=timedelta(seconds=11)), job)

        _click(client, token)

        [row] = _clicks(db_conn)
        assert row["suspected_bot"] is False


# ------------------------------------------------------------- unsubscribe


def _unsubscribe_token(user: dict) -> str:
    return mint_unsubscribe_token(user_id=user["id"])


class TestUnsubscribePage:
    def test_get_shows_a_confirm_page_and_changes_nothing(self, client, db_conn):
        user = _seed_reader(db_conn)
        token = _unsubscribe_token(user)

        resp = client.get(f"/api/email/u/{token}")

        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/html")
        assert "Turn off daily job updates?" in resp.text
        assert '<form method="post"' in resp.text
        assert _daily_updates(db_conn, user["id"]) is True

    def test_the_page_cannot_be_framed_and_does_not_leak_its_url(self, client, db_conn):
        user = _seed_reader(db_conn)

        resp = client.get(f"/api/email/u/{_unsubscribe_token(user)}")

        assert "frame-ancestors 'none'" in resp.headers["content-security-policy"]
        assert resp.headers["referrer-policy"] == "no-referrer"
        assert resp.headers["cache-control"] == "no-store"

    def test_the_confirm_button_posts_back_to_the_same_path(self, client, db_conn):
        user = _seed_reader(db_conn)
        page_path = f"/api/email/u/{_unsubscribe_token(user)}"
        action = re.search(r'<form method="post" action="([^"]*)"', client.get(page_path).text)
        assert action is not None

        target = urljoin(page_path, action.group(1))
        assert target == page_path
        resp = client.post(target)

        assert resp.status_code == 200
        assert _daily_updates(db_conn, user["id"]) is False

    def test_get_with_an_invalid_token_is_a_400_page(self, client, db_conn):
        resp = client.get("/api/email/u/not-a-token")
        assert resp.status_code == 400
        assert resp.headers["content-type"].startswith("text/html")
        assert f'href="{SITE}/jobs"' in resp.text

    def test_a_click_token_is_not_an_unsubscribe_token(self, client, db_conn):
        user = _seed_reader(db_conn)
        token = _token_for(_seed_send(db_conn, user["id"]), _seed_job(db_conn))
        assert client.get(f"/api/email/u/{token}").status_code == 400
        assert client.post(f"/api/email/u/{token}").status_code == 400
        assert _daily_updates(db_conn, user["id"]) is True


class TestUnsubscribePost:
    def test_post_turns_off_daily_updates_for_that_user_only(self, client, db_conn):
        user = _seed_reader(db_conn)
        other = _seed_reader(db_conn, email="other@example.com", auth0_id="auth0|other")

        resp = client.post(f"/api/email/u/{_unsubscribe_token(user)}")

        assert resp.status_code == 200
        assert "You're unsubscribed" in html.unescape(resp.text)
        assert "Turn it back on from" in resp.text
        assert f'href="{SITE}/jobs"' in resp.text
        assert _daily_updates(db_conn, user["id"]) is False
        assert _daily_updates(db_conn, other["id"]) is True

    def test_one_click_unsubscribe_returns_200(self, client, db_conn):
        """RFC 8058: the mailbox provider POSTs List-Unsubscribe=One-Click."""
        user = _seed_reader(db_conn)

        resp = client.post(
            f"/api/email/u/{_unsubscribe_token(user)}",
            content="List-Unsubscribe=One-Click",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )

        assert resp.status_code == 200
        assert _daily_updates(db_conn, user["id"]) is False

    def test_unsubscribing_twice_is_fine(self, client, db_conn):
        user = _seed_reader(db_conn)
        token = _unsubscribe_token(user)
        assert client.post(f"/api/email/u/{token}").status_code == 200
        assert client.post(f"/api/email/u/{token}").status_code == 200
        assert _daily_updates(db_conn, user["id"]) is False

    def test_a_deleted_user_still_gets_the_unsubscribed_page(self, client, db_conn):
        token = mint_unsubscribe_token(user_id="no-such-user")
        assert client.post(f"/api/email/u/{token}").status_code == 200

    def test_an_invalid_token_is_a_400_and_writes_nothing(self, client, db_conn):
        user = _seed_reader(db_conn)
        segment, _ = _unsubscribe_token(user).split(".")

        resp = client.post(f"/api/email/u/{segment}.forged")

        assert resp.status_code == 400
        assert _daily_updates(db_conn, user["id"]) is True

    def test_an_over_limit_post_is_a_429_and_writes_nothing(self, client, db_conn):
        user = _seed_reader(db_conn)
        for _ in range(settings.email_link_rate_limit_max):
            email_unsubscribe_rate_limiter.check("203.0.113.9")

        resp = client.post(
            f"/api/email/u/{_unsubscribe_token(user)}",
            headers={"X-Forwarded-For": "203.0.113.9"},
        )

        assert resp.status_code == 429
        assert _daily_updates(db_conn, user["id"]) is True

    def test_a_database_failure_is_a_500_page(self, client, db_conn, database_down):
        user = _seed_reader(db_conn)

        resp = client.post(f"/api/email/u/{_unsubscribe_token(user)}")

        assert resp.status_code == 500
        assert resp.headers["content-type"].startswith("text/html")
        assert _daily_updates(db_conn, user["id"]) is True


def _preference(db_conn, user_id: str) -> dict:
    with db_conn.cursor() as cur:
        cur.execute(
            "SELECT daily_updates_enabled, daily_updates_changed_at, updated_at"
            " FROM users WHERE id = %s",
            (user_id,),
        )
        row = dict(cur.fetchone())
    db_conn.commit()
    return row


def _press_confirm_button(client, token: str):
    """What a browser sends for the confirm page's field-less form."""
    return client.post(
        f"/api/email/u/{token}",
        content=b"",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )


def _one_click(client, token: str):
    """RFC 8058, as Gmail sends it."""
    return client.post(
        f"/api/email/u/{token}",
        content="List-Unsubscribe=One-Click",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )


class TestUnsubscribeChangeTracking:
    """``users.daily_updates_changed_at`` + the PostHog ``email_unsubscribed`` event."""

    def test_the_confirm_button_stamps_the_change_and_captures_source_link(
        self, client, db_conn, posthog
    ):
        user = _seed_reader(db_conn)
        assert _preference(db_conn, user["id"])["daily_updates_changed_at"] is None
        before = datetime.now(timezone.utc)

        resp = _press_confirm_button(client, _unsubscribe_token(user))

        assert resp.status_code == 200
        row = _preference(db_conn, user["id"])
        assert row["daily_updates_enabled"] is False
        changed_at = row["daily_updates_changed_at"]
        assert changed_at is not None and before <= changed_at <= datetime.now(timezone.utc)
        assert datetime.fromisoformat(row["updated_at"]) == changed_at
        assert posthog.calls == [
            {
                "event": "email_unsubscribed",
                "distinct_id": "google-oauth2|reader1",
                "properties": {"source": "link"},
            }
        ]

    def test_one_click_stamps_the_change_and_captures_source_one_click(
        self, client, db_conn, posthog
    ):
        user = _seed_reader(db_conn)

        resp = _one_click(client, _unsubscribe_token(user))

        assert resp.status_code == 200
        assert _preference(db_conn, user["id"])["daily_updates_changed_at"] is not None
        assert posthog.calls == [
            {
                "event": "email_unsubscribed",
                "distinct_id": "google-oauth2|reader1",
                "properties": {"source": "one_click"},
            }
        ]

    def test_a_multipart_one_click_is_one_click_too(self, client, db_conn, posthog):
        """RFC 8058 lets the provider send the pair as multipart/form-data."""
        user = _seed_reader(db_conn)

        resp = client.post(
            f"/api/email/u/{_unsubscribe_token(user)}",
            files={"List-Unsubscribe": (None, "One-Click")},
        )

        assert resp.status_code == 200
        assert posthog.calls[0]["properties"] == {"source": "one_click"}

    def test_a_repeat_unsubscribe_moves_nothing_and_captures_nothing(
        self, client, db_conn, posthog
    ):
        user = _seed_reader(db_conn)
        token = _unsubscribe_token(user)
        _press_confirm_button(client, token)
        first = _preference(db_conn, user["id"])
        posthog.calls.clear()

        assert _one_click(client, token).status_code == 200
        assert _press_confirm_button(client, token).status_code == 200

        assert _preference(db_conn, user["id"]) == first
        assert posthog.calls == []

    def test_the_confirm_page_writes_nothing_and_captures_nothing(
        self, client, db_conn, posthog
    ):
        user = _seed_reader(db_conn)
        before = _preference(db_conn, user["id"])

        assert client.get(f"/api/email/u/{_unsubscribe_token(user)}").status_code == 200

        assert _preference(db_conn, user["id"]) == before
        assert before["daily_updates_changed_at"] is None
        assert posthog.calls == []

    def test_no_capture_for_a_deleted_user_a_bad_token_or_an_over_limit_post(
        self, client, db_conn, posthog
    ):
        assert _one_click(client, mint_unsubscribe_token(user_id="no-such-user")).status_code == 200
        user = _seed_reader(db_conn)
        segment, _ = _unsubscribe_token(user).split(".")
        assert _one_click(client, f"{segment}.forged").status_code == 400
        for _ in range(settings.email_link_rate_limit_max):
            email_unsubscribe_rate_limiter.check("203.0.113.7")
        resp = client.post(
            f"/api/email/u/{_unsubscribe_token(user)}",
            headers={"X-Forwarded-For": "203.0.113.7"},
        )
        assert resp.status_code == 429

        assert posthog.calls == []
        assert _preference(db_conn, user["id"])["daily_updates_changed_at"] is None

    def test_a_posthog_failure_changes_neither_the_page_nor_the_write(
        self, client, db_conn, monkeypatch
    ):
        monkeypatch.setattr(posthog_client, "get_posthog", lambda: FakePostHog(fail=True))
        user = _seed_reader(db_conn)

        resp = _one_click(client, _unsubscribe_token(user))

        assert resp.status_code == 200
        assert "You're unsubscribed" in html.unescape(resp.text)
        row = _preference(db_conn, user["id"])
        assert row["daily_updates_enabled"] is False
        assert row["daily_updates_changed_at"] is not None

    def test_a_database_failure_captures_nothing(
        self, client, db_conn, posthog, database_down
    ):
        user = _seed_reader(db_conn)

        assert _one_click(client, _unsubscribe_token(user)).status_code == 500

        assert posthog.calls == []
