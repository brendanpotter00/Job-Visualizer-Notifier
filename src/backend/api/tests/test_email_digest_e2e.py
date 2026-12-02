"""The daily email digest end to end: the 5pm run, the inbox, and back.

Everything that is ours runs for real: the cron entry point and the
Procrastinate task, selection, rendering, ``ResendEmailSender`` and the Resend
SDK's own request code, the FastAPI routes (click redirect, unsubscribe page and
one-click POST, the Resend webhook, the Daily job updates toggle, admin run-now),
the background click logger on the real connection pool, and real Postgres.

Two outer boundaries are faked:

* **Resend's HTTP API.** ``resend.RequestsClient.request`` (the SDK's HTTP
  transport) is replaced by :class:`FakeResendAPI`, which records the exact
  request the SDK would put on the wire and answers like Resend does
  (``{"id": ...}``). Nothing reaches the network.
* **PostHog.** ``posthog_client.get_posthog`` returns a recorder whose
  ``capture`` accepts only the keyword arguments the real
  ``posthog.Posthog.capture`` takes, so our ``capture_user_event`` (contexts
  and all) runs unchanged.

The HTTP requests go through conftest's ``client`` (``test_app``), which differs
from production in three ways:

* **Auth is overridden.** ``get_current_user`` returns fixed claims for
  ``test@example.com`` (``auth0|test_user_123``) whatever token is sent, or
  none, and ``require_admin`` passes that caller through. Section 9 removes the
  overrides for one request each, so a missing token is still checked here.
* **``get_db`` is the test's own connection** (``db_conn``), pinned to this
  module's schema. The click logger and the unsubscribe POST check out of the
  real pool instead (``pooled_connection``, the ``pool`` fixture).
* **No middleware.** The routers are mounted without ``main.py``'s middleware,
  so the ``X-Internal-Key`` exemption for ``/api/email`` is not checked here.
  The local runner (``tools/email_digest_e2e.py --with-internal-key``, E2E.md)
  checks it against the real app.

The expected values come from the spec, not the code: the send rules in
``docs/implementations/emailDigest/README.md`` and ``PLAN.md`` (D1-D7, §2-§7),
RFC 2369 / RFC 8058 for the unsubscribe headers, and Svix's documented signing
scheme (``base64(HMAC-SHA256(base64decode(secret minus "whsec_"),
"{id}.{timestamp}.{body}"))``) for the webhook. A reader's journey is followed
the way their mail client would: links are taken out of the HTML handed to
Resend and requested through the site's ``/c/`` and ``/u/`` rewrites
(``vercel.json``: ``/c/:token`` -> ``/api/email/c/:token``, ``/u/:token`` ->
``/api/email/u/:token``).

Every secret here is a throwaway generated per test; every address is
``@example.com``.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import re
import secrets
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlencode, urljoin, urlsplit
from zoneinfo import ZoneInfo

import pytest
import resend
from posthog.args import OptionalCaptureArgs

from api.config import settings
from api.dependencies import close_pool, init_pool
from api.services import posthog_client
from api.services.email_digest_service import DigestRunResult, run_scheduled_digest
from api.services.email_sender import resend_sender_from_settings
from api.services.rate_limit import email_click_rate_limiter, email_unsubscribe_rate_limiter
from api.services.saved_filters_service import upsert_saved_filters
from api.tasks.send_email_digest import send_email_digest
from scripts.shared.database import get_connection

from .conftest import TEST_DB_URL, _insert_job, _make_job

# PLAN §2: the base URL of every link in the email (the default).
SITE = "https://onesecondswe.dev"
# PLAN §2: the default sender.
FROM = "onesecondswe <jobs@onesecondswe.dev>"
# D4: one send time for everyone, 5pm in Chicago.
CHICAGO = ZoneInfo("America/Chicago")
# A fixed day in the PAST, so every click below lands long after its send
# (PLAN §6 flags a click under 10 seconds after sent_at as a bot).
DAY1 = date(2026, 11, 17)
DAY2 = DAY1 + timedelta(days=1)
DAY3 = DAY1 + timedelta(days=2)
SOURCE = "greenhouse"
BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
# conftest's test_app signs every /api/users request in as this account.
CALLER_EMAIL = "test@example.com"
CALLER_SUB = "auth0|test_user_123"

# The site's edge (vercel.json): the email's short links are external rewrites
# to the backend's /api/email routes.
_SITE_REWRITES = {"/c/": "/api/email/c/", "/u/": "/api/email/u/"}


def _five_pm(day: date) -> datetime:
    """5pm America/Chicago on ``day``, in UTC (D4)."""
    return datetime(day.year, day.month, day.day, 17, tzinfo=CHICAGO).astimezone(timezone.utc)


# ---------------------------------------------------------------- the fakes


@dataclass(frozen=True)
class ResendRequest:
    """One HTTP request the Resend SDK sent, and the id Resend answered with."""

    method: str
    url: str
    headers: dict[str, str]
    body: dict[str, Any]
    message_id: str

    @property
    def to(self) -> list[str]:
        return list(self.body["to"])


class FakeResendAPI:
    """Resend's HTTP API as the SDK sees it: records each request, answers 200."""

    def __init__(self) -> None:
        self.requests: list[ResendRequest] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = self

        def request(
            client: Any,
            method: str,
            url: str,
            headers: Any,
            json: Any = None,  # noqa: A002 - the SDK's own keyword
            files: Any = None,
            data: Any = None,
        ) -> tuple[bytes, int, dict[str, str]]:
            message_id = str(uuid.uuid4())
            api.requests.append(
                ResendRequest(
                    method=method,
                    url=url,
                    headers=dict(headers),
                    body=dict(json or {}),
                    message_id=message_id,
                )
            )
            return (
                _json_dumps({"id": message_id}).encode(),
                200,
                {"Content-Type": "application/json"},
            )

        monkeypatch.setattr(resend.RequestsClient, "request", request)
        # ResendEmailSender sets these SDK globals per call; put them back after.
        monkeypatch.setattr(resend, "api_key", None)
        monkeypatch.setattr(resend, "default_http_client", resend.RequestsClient())

    @property
    def recipients(self) -> list[str]:
        return [address for request in self.requests for address in request.to]

    def to(self, address: str) -> ResendRequest:
        [request] = [r for r in self.requests if r.to == [address]]
        return request


def _json_dumps(value: Any) -> str:
    # The fake transport's ``json`` keyword (the SDK's own name) shadows the module.
    return json.dumps(value)


class PostHogRecorder:
    """Stands in for the ``posthog.Posthog`` client ``get_posthog()`` returns."""

    _ACCEPTED = frozenset(OptionalCaptureArgs.__annotations__)

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        # capture_user_event swallows exceptions, so a call the real SDK would
        # refuse is recorded here and failed at teardown instead.
        self.problems: list[str] = []

    def capture(self, event: str, **kwargs: Any) -> str:
        unknown = set(kwargs) - self._ACCEPTED
        if unknown:
            self.problems.append(f"posthog.Posthog.capture takes no {sorted(unknown)}")
        self.events.append(
            {
                "event": event,
                "distinct_id": kwargs.get("distinct_id"),
                "properties": dict(kwargs.get("properties") or {}),
            }
        )
        return str(uuid.uuid4())

    def named(self, event: str) -> list[dict[str, Any]]:
        return [e for e in self.events if e["event"] == event]


# ---------------------------------------------------------------- fixtures


@pytest.fixture(scope="module", autouse=True)
def pool(db_conn) -> Iterator[None]:
    """The real FastAPI pool: the click logger and unsubscribe check out of it.

    ``db_conn`` has set PYTEST_SCHEMA, which every pooled checkout pins.
    """
    init_pool(TEST_DB_URL, minconn=1, maxconn=4, timeout=2.0)
    yield
    close_pool()


@pytest.fixture
def webhook_secret() -> str:
    """A throwaway Svix signing secret, in Resend's ``whsec_<base64>`` form."""
    return "whsec_" + base64.b64encode(secrets.token_bytes(32)).decode()


@pytest.fixture(autouse=True)
def digest_env(
    monkeypatch: pytest.MonkeyPatch, db_conn, clean_tables, webhook_secret: str
) -> Iterator[None]:
    """Sending configured with throwaway secrets; flag ON unless a test turns it off."""
    monkeypatch.setattr(settings, "database_url", TEST_DB_URL)
    monkeypatch.setattr(settings, "public_site_url", SITE)
    monkeypatch.setattr(settings, "email_from", FROM)
    monkeypatch.setattr(settings, "email_link_secret", secrets.token_urlsafe(32))
    monkeypatch.setattr(settings, "resend_api_key", "re_e2e_" + secrets.token_hex(12))
    monkeypatch.setattr(settings, "resend_webhook_secret", webhook_secret)
    monkeypatch.setattr(settings, "email_digest_enabled", True)
    monkeypatch.setattr(settings, "email_digest_test_recipients", "")
    # PLAN §2's numbers, pinned so a developer's .env cannot move the oracle.
    monkeypatch.setattr(settings, "email_digest_min_confidence", 0.9)
    monkeypatch.setattr(settings, "email_digest_min_jobs", 2)
    monkeypatch.setattr(settings, "email_digest_max_jobs", 10)
    monkeypatch.setattr(settings, "email_digest_max_sends_per_run", 90)
    monkeypatch.setattr(settings, "custom_company_sources_enabled", False)
    email_click_rate_limiter.reset()
    email_unsubscribe_rate_limiter.reset()
    # job_enrichment has no FK to anything conftest truncates.
    with db_conn.cursor() as cur:
        cur.execute("TRUNCATE job_enrichment")
    db_conn.commit()
    yield
    email_click_rate_limiter.reset()
    email_unsubscribe_rate_limiter.reset()


@pytest.fixture
def resend_api(monkeypatch: pytest.MonkeyPatch) -> FakeResendAPI:
    fake = FakeResendAPI()
    fake.install(monkeypatch)
    return fake


@pytest.fixture(autouse=True)
def posthog(monkeypatch: pytest.MonkeyPatch) -> Iterator[PostHogRecorder]:
    recorder = PostHogRecorder()
    monkeypatch.setattr(posthog_client, "get_posthog", lambda: recorder)
    yield recorder
    assert recorder.problems == []


# ----------------------------------------------------------------- seeding


def _user(
    conn,
    email: str,
    *,
    last_visit_at: datetime,
    auth0_id: str | None = None,
    email_verified: bool | None = None,
    daily_updates_enabled: bool = True,
    categories: list[str] | None = None,
    saved_filters: bool = True,
) -> str:
    """A ``users`` row, with saved filters (all Software Engineering by default)."""
    user_id = uuid.uuid4().hex
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO users (id, auth0_id, email, created_at, updated_at,"
            " email_verified, last_visit_at, daily_updates_enabled)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (
                user_id,
                auth0_id or f"google-oauth2|{user_id[:12]}",
                email,
                "2026-01-01T00:00:00+00:00",
                "2026-01-01T00:00:00+00:00",
                email_verified,
                last_visit_at,
                daily_updates_enabled,
            ),
        )
    conn.commit()
    if saved_filters:
        upsert_saved_filters(
            conn,
            user_id,
            recent_time_window="24h",
            trend_time_window="90d",
            locations=[],
            category=categories if categories is not None else ["software_engineering"],
            level=[],
            subcategory=[],
            recent_active_keyword_list_id=None,
            trend_active_keyword_list_id=None,
            company_category=[],
        )
        conn.commit()
    return user_id


def _job(
    conn,
    job_id: str,
    *,
    created_at: datetime,
    first_seen_at: datetime | None = None,
    confidence: float | None = 0.95,
    category: str = "software_engineering",
    status: str = "OPEN",
    url: str | None = None,
) -> str:
    """One job (and its label confidence, unless ``None``). Returns its URL."""
    seen = first_seen_at or created_at
    job_url = f"https://jobs.example.com/acme/{job_id}" if url is None else url
    _insert_job(
        conn,
        _make_job(
            {
                "id": job_id,
                "company": "acme",
                "source_id": SOURCE,
                "title": f"Engineer {job_id}",
                "url": job_url,
                "status": status,
                "created_at": created_at.isoformat(),
                "first_seen_at": seen.isoformat(),
                "last_seen_at": seen.isoformat(),
                "enrichment_category": category,
                "enrichment_level": "mid",
            }
        ),
    )
    if confidence is not None:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO job_enrichment (source_id, job_listing_id, classify_confidence)"
                " VALUES (%s, %s, %s)",
                (SOURCE, job_id, confidence),
            )
        conn.commit()
    return job_url


def _fetch(conn, query: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(query, params)
        rows = [dict(row) for row in cur.fetchall()]
    conn.commit()
    return rows


def _user_row(conn, user_id: str) -> dict[str, Any]:
    [row] = _fetch(
        conn,
        "SELECT daily_updates_enabled, daily_updates_changed_at FROM users WHERE id = %s",
        (user_id,),
    )
    return row


def _sends(conn) -> list[dict[str, Any]]:
    return _fetch(conn, "SELECT * FROM email_digest_sends ORDER BY id")


def _clicks(conn) -> list[dict[str, Any]]:
    return _fetch(conn, "SELECT * FROM job_apply_clicks ORDER BY id")


# ------------------------------------------------------------- running it


def _run_5pm(day: date) -> DigestRunResult | None:
    """The cron entry point on ``day``'s 5pm tick, with the clock stopped there.

    The same call the Procrastinate task makes, with the production sender
    built from settings (``ResendEmailSender``) and a connection of its own.
    """
    tick = _five_pm(day)
    return asyncio.run(
        run_scheduled_digest(
            int(tick.timestamp()),
            connect=lambda: get_connection(settings.database_url, application_name="e2e_digest"),
            sender=resend_sender_from_settings(),
            clock=lambda: tick,
            send_interval=0,
        )
    )


# --------------------------------------------------------- reading the email


class _PageParser(HTMLParser):
    """Anchors and forms, as a mail client or browser reads them."""

    def __init__(self) -> None:
        super().__init__()
        self.hrefs: list[str] = []
        self.forms: list[dict[str, Any]] = []
        self._form: dict[str, Any] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value or "" for name, value in attrs}
        if tag == "a" and values.get("href"):
            self.hrefs.append(values["href"])
        elif tag == "form":
            self._form = {
                "method": values.get("method", "get").lower(),
                "action": values.get("action", ""),
                "fields": [],
            }
            self.forms.append(self._form)
        elif tag in ("input", "button", "textarea", "select") and self._form is not None:
            kind = values.get("type", "").lower()
            if values.get("name") and kind not in ("reset", "button", "file"):
                self._form["fields"].append((values["name"], values.get("value", "")))

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self._form = None


def _parse(page: str) -> _PageParser:
    parser = _PageParser()
    parser.feed(page)
    parser.close()
    return parser


def _site_links(page: str, prefix: str) -> list[str]:
    """Distinct ``<a href>`` targets under ``SITE + prefix``, in document order."""
    return list(dict.fromkeys(h for h in _parse(page).hrefs if h.startswith(SITE + prefix)))


def _text_links(text: str, prefix: str) -> list[str]:
    pattern = re.escape(SITE + prefix) + r"[^\s<>\"']+"
    return list(dict.fromkeys(re.findall(pattern, text)))


def _job_links(request: ResendRequest) -> list[str]:
    return _site_links(request.body["html"], "/c/")


def _backend_path(site_url: str) -> str:
    """Where the site's edge sends a link from the email (the vercel.json rewrite)."""
    parts = urlsplit(site_url)
    assert f"{parts.scheme}://{parts.netloc}" == SITE, site_url
    for site_prefix, api_prefix in _SITE_REWRITES.items():
        if parts.path.startswith(site_prefix):
            query = f"?{parts.query}" if parts.query else ""
            return api_prefix + parts.path[len(site_prefix) :] + query
    raise AssertionError(f"no rewrite on the site for {site_url}")


def _where_link_goes(client, link: str) -> str:
    """Follow one job link with HEAD (which logs nothing) and return the target."""
    response = client.head(_backend_path(link), follow_redirects=False)
    assert response.status_code == 302, response.text
    return response.headers["location"]


def _b64url_decode(segment: str) -> bytes:
    return base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _one_click_https_uri(request: ResendRequest) -> str:
    uris = re.findall(r"<([^<>]*)>", request.body["headers"]["List-Unsubscribe"])
    [https_uri] = [uri for uri in uris if uri.lower().startswith("https://")]
    return https_uri


def _svix_headers(secret: str, svix_id: str, body: bytes, timestamp: int) -> dict[str, str]:
    """Sign as Svix documents it: v1,base64(HMAC-SHA256(key, "{id}.{ts}.{body}"))."""
    key = base64.b64decode(secret.removeprefix("whsec_"))
    signed_content = f"{svix_id}.{timestamp}.".encode() + body
    signature = base64.b64encode(hmac.new(key, signed_content, hashlib.sha256).digest()).decode()
    return {
        "svix-id": svix_id,
        "svix-timestamp": str(timestamp),
        "svix-signature": f"v1,{signature}",
        "Content-Type": "application/json",
    }


def _bounce_event(request: ResendRequest, *, bounce_type: str = "Permanent") -> bytes:
    """Resend's ``email.bounced`` payload for the email ``request`` sent."""
    return json.dumps(
        {
            "type": "email.bounced",
            "created_at": "2026-11-17T23:00:05.000Z",
            "data": {
                "created_at": "2026-11-17T23:00:01.000000+00:00",
                "email_id": request.message_id,
                "from": request.body["from"],
                "to": request.to,
                "subject": request.body["subject"],
                "bounce": {
                    "message": "The recipient's mailbox does not exist.",
                    "subType": "General",
                    "type": bounce_type,
                },
            },
        }
    ).encode()


# ======================================================================
# 1. Who gets which jobs
# ======================================================================


def test_an_eligible_reader_gets_exactly_the_jobs_the_send_rules_allow(
    db_conn, seed_taxonomy, resend_api, posthog, client
):
    t = _five_pm(DAY1)
    yesterday = t - timedelta(days=1)
    # Eligible: visited yesterday, Google sign-in (verified by Google: PLAN §4,
    # even with email_verified still NULL), saved filters, updates on.
    reader = _user(
        db_conn, "reader@example.com", auth0_id="google-oauth2|reader", last_visit_at=yesterday
    )
    # Each of these would match every Software Engineering job below, but
    # fails one D1 rule, so none may get anything.
    _user(db_conn, "unverified@example.com", auth0_id="auth0|unverified", last_visit_at=yesterday)
    _user(
        db_conn,
        "inactive@example.com",
        email_verified=True,
        last_visit_at=t - timedelta(days=61),
    )
    _user(db_conn, "paused@example.com", last_visit_at=yesterday, daily_updates_enabled=False)
    _user(db_conn, "nofilters@example.com", last_visit_at=yesterday, saved_filters=False)
    _user(db_conn, "complained@example.com", last_visit_at=yesterday)
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO email_suppressions (email, reason) VALUES ('complained@example.com',"
            " 'complaint')"
        )
    db_conn.commit()
    # Eligible, but only ONE Product Manager job clears the bar: D3 needs two.
    _user(db_conn, "pm@example.com", last_visit_at=yesterday, categories=["product_manager"])
    _job(db_conn, "pm-clears", created_at=t - timedelta(hours=2), category="product_manager")
    _job(
        db_conn,
        "pm-below-bar",
        created_at=t - timedelta(hours=3),
        category="product_manager",
        confidence=0.5,
    )

    # Twelve new Software Engineering jobs clear the bar, 1h..12h old. One sits
    # exactly on it: "at least 0.9" (README).
    clearing = [
        _job(
            db_conn,
            f"swe-{hours:02d}",
            created_at=t - timedelta(hours=hours),
            confidence=0.9 if hours == 5 else 0.95,
        )
        for hours in range(1, 13)
    ]
    # Each of these is newer than all twelve, so it would top the list, but
    # breaks one rule.
    _job(db_conn, "below-bar", created_at=t - timedelta(minutes=10), confidence=0.89)
    _job(db_conn, "unlabelled", created_at=t - timedelta(minutes=20), confidence=None)
    _job(db_conn, "closed", created_at=t - timedelta(minutes=30), confidence=0.99, status="CLOSED")
    _job(db_conn, "no-web-link", created_at=t - timedelta(minutes=40), url="")
    # The board says it was posted minutes ago, but WE stored it 30 hours ago:
    # the window is on created_at, not first_seen_at (README).
    _job(
        db_conn,
        "stored-long-ago",
        created_at=t - timedelta(hours=30),
        first_seen_at=t - timedelta(minutes=5),
    )

    result = _run_5pm(DAY1)

    # Exactly one email, to the reader, through Resend's send-email endpoint.
    [request] = resend_api.requests
    assert request.method.lower() == "post"
    assert request.url.endswith("/emails")
    assert request.to == ["reader@example.com"]
    assert request.body["from"] == FROM
    # The 10 newest of the 12 (README "the 10 newest jobs"), newest first,
    # each link going to its own posting.
    assert [_where_link_goes(client, link) for link in _job_links(request)] == clearing[:10]
    # The plain-text part lists the same tracked links.
    assert _text_links(request.body["text"], "/c/") == _job_links(request)
    # Twelve cleared, ten listed: the subject counts all twelve and the email
    # says how many more there are ("+N more").
    assert request.body["subject"] == "12 new software engineering jobs"
    assert "+2 more" in request.body["text"]
    # Following links with HEAD logged nothing (PLAN §6).
    assert _clicks(db_conn) == []

    [send] = _sends(db_conn)
    assert (send["user_id"], send["to_email"], send["status"]) == (
        reader,
        "reader@example.com",
        "sent",
    )
    assert send["resend_message_id"] == request.message_id
    assert (send["job_count"], send["run_date"], send["test_mode"]) == (10, DAY1, False)

    # The run's own record: two eligible (reader, pm), one sent, one below
    # the minimum; the bar dropped below-bar and unlabelled (reader) and
    # pm-below-bar (pm).
    [run] = _fetch(db_conn, "SELECT * FROM email_digest_runs")
    assert run["run_date"] == DAY1
    assert (run["status"], run["eligible"], run["sent"], run["skipped_below_min"]) == (
        "done",
        2,
        1,
        1,
    )
    assert (run["failed"], run["dropped_by_confidence"]) == (0, 3)
    assert result is not None and result.sent == 1

    # PLAN §3 3.5: email_digest_sent, keyed by the reader's subject.
    [sent_event] = posthog.named("email_digest_sent")
    assert sent_event["distinct_id"] == "google-oauth2|reader"
    assert sent_event["properties"]["job_count"] == 10
    assert sent_event["properties"]["run_date"] == DAY1.isoformat()
    assert sent_event["properties"]["test_mode"] is False


# ======================================================================
# 2. The EMAIL_DIGEST_ENABLED flag (D7)
# ======================================================================


def _two_new_jobs(conn, day: date, prefix: str = "job") -> list[str]:
    t = _five_pm(day)
    return [
        _job(conn, f"{prefix}-{day.isoformat()}-a", created_at=t - timedelta(hours=1)),
        _job(conn, f"{prefix}-{day.isoformat()}-b", created_at=t - timedelta(hours=2)),
    ]


def test_flag_off_mails_only_the_test_recipients(
    db_conn, seed_taxonomy, resend_api, monkeypatch
):
    monkeypatch.setattr(settings, "email_digest_enabled", False)
    # Comma-separated, compared lower-cased (PLAN §2).
    monkeypatch.setattr(
        settings, "email_digest_test_recipients", " Owner@Example.com , qa@example.com"
    )
    yesterday = _five_pm(DAY1) - timedelta(days=1)
    _user(db_conn, "owner@example.com", last_visit_at=yesterday)
    _user(db_conn, "reader@example.com", last_visit_at=yesterday)
    # A test recipient who fails D1 (inactive): the flag narrows, never widens.
    _user(db_conn, "qa@example.com", last_visit_at=_five_pm(DAY1) - timedelta(days=90))
    _two_new_jobs(db_conn, DAY1)

    _run_5pm(DAY1)

    assert resend_api.recipients == ["owner@example.com"]
    assert [send["to_email"] for send in _sends(db_conn)] == ["owner@example.com"]


def test_flag_off_with_no_test_recipients_mails_nobody(
    db_conn, seed_taxonomy, resend_api, monkeypatch
):
    monkeypatch.setattr(settings, "email_digest_enabled", False)
    monkeypatch.setattr(settings, "email_digest_test_recipients", "")
    yesterday = _five_pm(DAY1) - timedelta(days=1)
    _user(db_conn, "owner@example.com", last_visit_at=yesterday)
    _user(db_conn, "reader@example.com", last_visit_at=yesterday)
    _two_new_jobs(db_conn, DAY1)

    _run_5pm(DAY1)

    assert resend_api.requests == []
    assert _sends(db_conn) == []


def test_flag_on_mails_every_eligible_reader(db_conn, seed_taxonomy, resend_api, monkeypatch):
    monkeypatch.setattr(settings, "email_digest_enabled", True)
    # Ignored while the flag is on.
    monkeypatch.setattr(settings, "email_digest_test_recipients", "owner@example.com")
    yesterday = _five_pm(DAY1) - timedelta(days=1)
    _user(db_conn, "owner@example.com", auth0_id="google|1001", last_visit_at=yesterday)
    _user(db_conn, "gmail@example.com", auth0_id="google-oauth2|1002", last_visit_at=yesterday)
    _user(
        db_conn,
        "password@example.com",
        auth0_id="auth0|1003",
        email_verified=True,
        last_visit_at=yesterday,
    )
    # Not verified (an auth0| sign-up whose claim is still unknown): left out.
    _user(db_conn, "unknown@example.com", auth0_id="auth0|1004", last_visit_at=yesterday)
    _two_new_jobs(db_conn, DAY1)

    _run_5pm(DAY1)

    assert sorted(resend_api.recipients) == [
        "gmail@example.com",
        "owner@example.com",
        "password@example.com",
    ]
    assert len(resend_api.requests) == 3


# ======================================================================
# 3. The tracked job link (D6, PLAN §6)
# ======================================================================


@pytest.fixture
def one_digest(db_conn, seed_taxonomy, resend_api):
    """Day 1's digest to one reader listing two jobs; returns what the test needs."""
    t = _five_pm(DAY1)
    reader = _user(
        db_conn,
        "clicker@example.com",
        auth0_id="google-oauth2|clicker",
        last_visit_at=t - timedelta(days=1),
    )
    # A real posting URL carries a query string; the redirect must keep it exact.
    newest = _job(
        db_conn,
        "click-new",
        created_at=t - timedelta(hours=1),
        url="https://jobs.example.com/acme/click-new?gh_src=email&lang=en",
    )
    older = _job(db_conn, "click-old", created_at=t - timedelta(hours=2))
    _run_5pm(DAY1)
    request = resend_api.to("clicker@example.com")
    [send] = _sends(db_conn)
    return {
        "user_id": reader,
        "request": request,
        "send_id": send["id"],
        "urls": [newest, older],
    }


def _click(client, link_or_path: str):
    path = _backend_path(link_or_path) if link_or_path.startswith(SITE) else link_or_path
    return client.get(path, headers={"User-Agent": BROWSER_UA}, follow_redirects=False)


def test_a_job_link_from_the_email_redirects_to_the_posting_and_logs_the_click(
    db_conn, client, posthog, one_digest
):
    first_link = _job_links(one_digest["request"])[0]

    response = _click(client, first_link)

    assert response.status_code == 302
    assert response.headers["location"] == one_digest["urls"][0]
    [click] = _clicks(db_conn)
    assert click["email_send_id"] == one_digest["send_id"]
    assert click["user_id"] == one_digest["user_id"]
    assert (click["surface"], click["source_id"], click["job_id"]) == (
        "email",
        SOURCE,
        "click-new",
    )
    # A browser, long after the 5pm send: not a scanner.
    assert click["suspected_bot"] is False
    [event] = posthog.named("job_apply_clicked")
    assert event["distinct_id"] == "google-oauth2|clicker"
    assert event["properties"]["surface"] == "email"
    assert event["properties"]["email_send_id"] == one_digest["send_id"]
    assert event["properties"]["suspected_bot"] is False
    assert (event["properties"]["source_id"], event["properties"]["job_id"]) == (
        SOURCE,
        "click-new",
    )


def test_a_job_closed_since_the_email_still_redirects_to_its_posting(
    db_conn, client, one_digest
):
    # The scraper closes the job after the email went out.
    with db_conn.cursor() as cur:
        cur.execute(
            "UPDATE job_listings SET status = 'CLOSED' WHERE source_id = %s AND id = %s",
            (SOURCE, "click-new"),
        )
    db_conn.commit()

    response = _click(client, _job_links(one_digest["request"])[0])

    # D6: always the posting, even closed (a 404 at the employer is fine).
    assert response.status_code == 302
    assert response.headers["location"] == one_digest["urls"][0]
    [click] = _clicks(db_conn)
    assert (click["email_send_id"], click["job_id"]) == (one_digest["send_id"], "click-new")


def test_a_tampered_or_forged_job_link_never_redirects_off_site(db_conn, client, one_digest):
    link = _job_links(one_digest["request"])[0]
    token = urlsplit(link).path.rsplit("/", 1)[1]
    segment, signature = token.split(".")
    # PLAN §6: the payload is base64url JSON whose "u" is the redirect target.
    payload = json.loads(_b64url_decode(segment))
    payload["u"] = "https://attacker.example/phish"
    evil_segment = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode())
    wrong_key = secrets.token_bytes(32)
    forged = (
        evil_segment
        + "."
        + _b64url_encode(hmac.new(wrong_key, evil_segment.encode(), hashlib.sha256).digest())
    )
    zeroed = segment + "." + _b64url_encode(bytes(32))

    for bad_token in (f"{evil_segment}.{signature}", forged, zeroed, "not-a-token"):
        response = _click(client, f"/api/email/c/{bad_token}")
        assert response.status_code == 302, bad_token
        # Home, never the attacker's URL (PLAN §6: no open redirect).
        assert response.headers["location"].rstrip("/") == SITE, bad_token

    assert _clicks(db_conn) == []
    # The untouched link still works.
    assert _click(client, link).headers["location"] == one_digest["urls"][0]


# ======================================================================
# 4. Unsubscribe: the confirm page and RFC 8058 one-click
# ======================================================================


def test_the_unsubscribe_link_only_asks_and_its_button_unsubscribes_with_source_link(
    db_conn, client, posthog, one_digest
):
    [link] = _site_links(one_digest["request"].body["html"], "/u/")
    page_path = _backend_path(link)

    page = client.get(page_path)

    # A GET only shows the question: mail scanners open links (PLAN §6).
    assert page.status_code == 200
    assert "text/html" in page.headers["content-type"]
    row = _user_row(db_conn, one_digest["user_id"])
    assert row["daily_updates_enabled"] is True
    assert row["daily_updates_changed_at"] is None
    assert posthog.named("email_unsubscribed") == []

    # Press the page's button, as a browser would submit its form.
    [form] = [f for f in _parse(page.text).forms if f["method"] == "post"]
    action = urlsplit(urljoin(f"http://testserver{page_path}", form["action"]))
    before = datetime.now(timezone.utc)
    response = client.post(
        action.path,
        content=urlencode(form["fields"]).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    after = datetime.now(timezone.utc)

    assert response.status_code == 200
    row = _user_row(db_conn, one_digest["user_id"])
    assert row["daily_updates_enabled"] is False
    assert before <= row["daily_updates_changed_at"] <= after
    assert posthog.named("email_unsubscribed") == [
        {
            "event": "email_unsubscribed",
            "distinct_id": "google-oauth2|clicker",
            "properties": {"source": "link"},
        }
    ]


def _multipart_one_click() -> tuple[bytes, str]:
    boundary = "e2e" + secrets.token_hex(8)
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="List-Unsubscribe"\r\n\r\n'
        "One-Click\r\n"
        f"--{boundary}--\r\n"
    ).encode()
    return body, f"multipart/form-data; boundary={boundary}"


@pytest.mark.parametrize("encoding", ["urlencoded", "multipart"])
def test_one_click_unsubscribe_from_the_header_unsubscribes_with_source_one_click(
    db_conn, client, posthog, one_digest, encoding
):
    https_uri = _one_click_https_uri(one_digest["request"])
    # RFC 8058 §3.2: the mailbox provider POSTs "List-Unsubscribe=One-Click"
    # to the HTTPS URI, as either form encoding, with no cookies or auth.
    if encoding == "urlencoded":
        body, content_type = b"List-Unsubscribe=One-Click", "application/x-www-form-urlencoded"
    else:
        body, content_type = _multipart_one_click()

    before = datetime.now(timezone.utc)
    response = client.post(
        _backend_path(https_uri), content=body, headers={"Content-Type": content_type}
    )
    after = datetime.now(timezone.utc)

    # PLAN §6: a one-click POST gets a 200.
    assert response.status_code == 200
    row = _user_row(db_conn, one_digest["user_id"])
    assert row["daily_updates_enabled"] is False
    assert before <= row["daily_updates_changed_at"] <= after
    assert posthog.named("email_unsubscribed") == [
        {
            "event": "email_unsubscribed",
            "distinct_id": "google-oauth2|clicker",
            "properties": {"source": "one_click"},
        }
    ]


# ======================================================================
# 5. The headers handed to Resend (RFC 2369 / RFC 8058)
# ======================================================================


def test_the_email_handed_to_resend_carries_one_click_unsubscribe_headers(one_digest):
    request = one_digest["request"]
    headers = request.body["headers"]

    # RFC 8058 §3.1: exactly this key/value pair.
    assert headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    # RFC 2369: a comma-separated list of <URI>s ...
    value = headers["List-Unsubscribe"]
    assert re.fullmatch(r"\s*<[^<>\s]+>(\s*,\s*<[^<>\s]+>)*\s*", value), value
    uris = re.findall(r"<([^<>]*)>", value)
    assert all(uri.lower().startswith(("https://", "mailto:")) for uri in uris), uris
    # ... and RFC 8058 §3.1: one HTTPS URI, on our site's unsubscribe path.
    [https_uri] = [uri for uri in uris if uri.lower().startswith("https://")]
    parts = urlsplit(https_uri)
    assert f"{parts.scheme}://{parts.netloc}" == SITE
    assert parts.path.startswith("/u/")
    # PLAN §6: no email address ever goes in a URL, the token's payload included.
    token = parts.path.removeprefix("/u/")
    decoded = _b64url_decode(token.split(".")[0]).decode()
    assert "@" not in https_uri and "%40" not in https_uri
    assert "clicker@example.com" not in decoded
    # Handed to Resend with our key, idempotent per send (Resend: at most 256
    # characters), and with tags Resend accepts: ASCII letters, digits, "_"
    # and "-" only, at most 256 characters each.
    assert request.headers["Authorization"] == f"Bearer {settings.resend_api_key}"
    assert 0 < len(request.headers["Idempotency-Key"]) <= 256
    tag_text = re.compile(r"[A-Za-z0-9_-]{1,256}")
    for tag in request.body["tags"]:
        assert tag_text.fullmatch(tag["name"]) and tag_text.fullmatch(tag["value"]), tag


# ======================================================================
# 6. Re-subscribing from the Daily job updates toggle (D8)
# ======================================================================


def test_turning_daily_updates_back_on_resubscribes_and_the_next_digest_arrives(
    db_conn, seed_taxonomy, resend_api, posthog, client
):
    t1, t2, t3 = _five_pm(DAY1), _five_pm(DAY2), _five_pm(DAY3)
    # Visited yesterday by the REAL clock: the toggle's GET/PUT read the D1
    # rules at the real time (60-day activity window), while the 5pm runs below
    # stop the clock on the fixed DAY1-3. A visit after those days is still
    # inside each run's window, so one stamp holds for both clocks, whatever
    # the date this suite runs on.
    reader = _user(
        db_conn,
        CALLER_EMAIL,
        auth0_id=CALLER_SUB,
        email_verified=True,
        last_visit_at=datetime.now(timezone.utc) - timedelta(days=1),
    )
    # D5/D8: daily updates are on by default, and the toggle says so.
    initial = client.get("/api/users/email-preferences")
    assert initial.status_code == 200, initial.text
    assert (initial.json()["dailyUpdatesEnabled"], initial.json()["eligibleReason"]) == (
        True,
        None,
    )
    _job(db_conn, "d1-a", created_at=t1 - timedelta(hours=1))
    _job(db_conn, "d1-b", created_at=t1 - timedelta(hours=3))
    _run_5pm(DAY1)
    first = resend_api.to(CALLER_EMAIL)

    # Unsubscribe from the inbox (one-click), then a day of new jobs: no email.
    unsubscribe = client.post(
        _backend_path(_one_click_https_uri(first)),
        content=b"List-Unsubscribe=One-Click",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert unsubscribe.status_code == 200
    unsubscribed_at = _user_row(db_conn, reader)["daily_updates_changed_at"]
    # D8: it is the same setting the Recent Jobs toggle shows.
    toggle = client.get("/api/users/email-preferences").json()
    assert (toggle["dailyUpdatesEnabled"], toggle["eligibleReason"]) == (
        False,
        "daily_updates_off",
    )
    d2_a = _job(db_conn, "d2-a", created_at=t2 - timedelta(hours=3))
    d2_b = _job(db_conn, "d2-b", created_at=t2 - timedelta(hours=4))
    _run_5pm(DAY2)
    assert len(resend_api.requests) == 1

    # Back on from the Recent Jobs toggle.
    before = datetime.now(timezone.utc)
    response = client.put("/api/users/email-preferences", json={"dailyUpdatesEnabled": True})
    after = datetime.now(timezone.utc)

    assert response.status_code == 200, response.text
    assert response.json()["dailyUpdatesEnabled"] is True
    assert response.json()["eligibleReason"] is None
    row = _user_row(db_conn, reader)
    assert row["daily_updates_enabled"] is True
    assert before <= row["daily_updates_changed_at"] <= after
    assert row["daily_updates_changed_at"] > unsubscribed_at
    assert posthog.named("email_resubscribed") == [
        {
            "event": "email_resubscribed",
            "distinct_id": CALLER_SUB,
            "properties": {"source": "toggle"},
        }
    ]

    # The next 5pm run emails them again: every job new since their LAST
    # digest (day 1), so day 2's jobs too, and never day 1's again.
    d3_a = _job(db_conn, "d3-a", created_at=t3 - timedelta(hours=1))
    d3_b = _job(db_conn, "d3-b", created_at=t3 - timedelta(hours=2))
    _run_5pm(DAY3)

    assert len(resend_api.requests) == 2
    latest = resend_api.requests[-1]
    assert latest.to == [CALLER_EMAIL]
    assert [_where_link_goes(client, link) for link in _job_links(latest)] == [
        d3_a,
        d3_b,
        d2_a,
        d2_b,
    ]


# ======================================================================
# 7. Resend's bounce webhook (Svix-signed)
# ======================================================================


def _post_webhook(client, body: bytes, headers: dict[str, str]):
    return client.post("/api/email/webhook", content=body, headers=headers)


def test_a_signed_hard_bounce_suppresses_the_reader_and_the_next_run_skips_them(
    db_conn, seed_taxonomy, resend_api, client, webhook_secret
):
    t1 = _five_pm(DAY1)
    _user(db_conn, "bouncer@example.com", last_visit_at=t1 - timedelta(days=1))
    _user(db_conn, "steady@example.com", last_visit_at=t1 - timedelta(days=1))
    _two_new_jobs(db_conn, DAY1)
    _run_5pm(DAY1)
    assert sorted(resend_api.recipients) == ["bouncer@example.com", "steady@example.com"]
    bounced_email = resend_api.to("bouncer@example.com")

    body = _bounce_event(bounced_email)
    now = int(time.time())
    headers = _svix_headers(webhook_secret, "msg_e2e_bounce", body, now)
    # Svix sends one space-delimited signature per active secret while a
    # secret is being rotated; any one valid signature verifies.
    retired_secret = "whsec_" + base64.b64encode(secrets.token_bytes(32)).decode()
    retired = _svix_headers(retired_secret, "msg_e2e_bounce", body, now)["svix-signature"]
    headers["svix-signature"] = f"{retired} {headers['svix-signature']}"
    response = _post_webhook(client, body, headers)

    assert response.status_code == 200, response.text
    suppressions = _fetch(db_conn, "SELECT email, reason FROM email_suppressions")
    assert suppressions == [{"email": "bouncer@example.com", "reason": "bounce"}]
    statuses = {send["to_email"]: send["status"] for send in _sends(db_conn)}
    assert statuses == {"bouncer@example.com": "bounced", "steady@example.com": "sent"}

    _two_new_jobs(db_conn, DAY2)
    _run_5pm(DAY2)

    day_two = resend_api.requests[2:]
    assert [request.to for request in day_two] == [["steady@example.com"]]


def test_a_signed_transient_bounce_is_acknowledged_but_suppresses_nobody(
    db_conn, seed_taxonomy, resend_api, client, webhook_secret
):
    # PLAN §7 suppresses on a HARD bounce only; a full mailbox is temporary.
    t1 = _five_pm(DAY1)
    _user(db_conn, "full-mailbox@example.com", last_visit_at=t1 - timedelta(days=1))
    _two_new_jobs(db_conn, DAY1)
    _run_5pm(DAY1)
    body = _bounce_event(resend_api.to("full-mailbox@example.com"), bounce_type="Transient")

    response = _post_webhook(
        client, body, _svix_headers(webhook_secret, "msg_e2e_soft", body, int(time.time()))
    )

    assert response.status_code == 200, response.text
    assert _fetch(db_conn, "SELECT * FROM email_suppressions") == []
    assert [send["status"] for send in _sends(db_conn)] == ["sent"]
    _two_new_jobs(db_conn, DAY2)
    _run_5pm(DAY2)
    assert resend_api.recipients == ["full-mailbox@example.com", "full-mailbox@example.com"]


def test_a_webhook_with_a_bad_signature_is_rejected_and_changes_nothing(
    db_conn, seed_taxonomy, resend_api, client, webhook_secret
):
    t1 = _five_pm(DAY1)
    _user(db_conn, "reader@example.com", last_visit_at=t1 - timedelta(days=1))
    _two_new_jobs(db_conn, DAY1)
    _run_5pm(DAY1)
    body = _bounce_event(resend_api.to("reader@example.com"))
    now = int(time.time())
    other_secret = "whsec_" + base64.b64encode(secrets.token_bytes(32)).decode()
    altered = body.replace(b"Permanent", b"Permanent ")

    attempts = {
        "signed with another secret": (body, _svix_headers(other_secret, "msg_x1", body, now)),
        "body altered after signing": (
            altered,
            _svix_headers(webhook_secret, "msg_x2", body, now),
        ),
        # Svix: reject a timestamp outside the tolerance (replay protection).
        "an hour-old signature": (
            body,
            _svix_headers(webhook_secret, "msg_x3", body, now - 3600),
        ),
        "signed under another svix-id": (
            body,
            {**_svix_headers(webhook_secret, "msg_x4", body, now), "svix-id": "msg_x5"},
        ),
    }
    for label, (sent_body, headers) in attempts.items():
        response = _post_webhook(client, sent_body, headers)
        assert response.status_code in (400, 401), (label, response.status_code)

    assert _fetch(db_conn, "SELECT * FROM email_suppressions") == []
    assert _fetch(db_conn, "SELECT * FROM resend_events") == []
    assert [send["status"] for send in _sends(db_conn)] == ["sent"]
    # And the reader still gets the next digest.
    _two_new_jobs(db_conn, DAY2)
    _run_5pm(DAY2)
    assert resend_api.recipients == ["reader@example.com", "reader@example.com"]


# ======================================================================
# 8. Once a day
# ======================================================================


def test_the_digest_runs_once_per_chicago_day_whatever_triggers_it_again(
    db_conn, seed_taxonomy, resend_api, posthog, client
):
    """The 5pm cron task, a Procrastinate retry of it, then admin run-now: one email."""
    now = datetime.now(timezone.utc)
    today = now.astimezone(CHICAGO).date()
    tick = int(_five_pm(today).timestamp())
    _user(db_conn, "reader@example.com", last_visit_at=now - timedelta(days=1))
    _job(db_conn, "today-a", created_at=now - timedelta(hours=1))
    _job(db_conn, "today-b", created_at=now - timedelta(hours=2))

    first = asyncio.run(send_email_digest(tick))

    assert first is not None
    assert (first["ran"], first["sent"], first["run_date"]) == (True, 1, today.isoformat())
    assert resend_api.recipients == ["reader@example.com"]
    assert len(posthog.named("email_digest_sent")) == 1

    # Something new arrives, so a second run would have a reason to email.
    _job(db_conn, "today-late", created_at=datetime.now(timezone.utc))
    _job(db_conn, "today-later", created_at=datetime.now(timezone.utc))
    retry = asyncio.run(send_email_digest(tick))
    run_now = client.post("/api/admin/email-digest/run-now")

    assert retry is not None
    assert (retry["ran"], retry["skip_reason"]) == (False, "already_ran")
    assert run_now.status_code == 200, run_now.text
    assert (run_now.json()["ran"], run_now.json()["skipReason"]) == (False, "already_ran")
    assert run_now.json()["runDate"] == today.isoformat()
    # No second Resend call, no second send row, one run row for the day.
    assert len(resend_api.requests) == 1
    assert len(_sends(db_conn)) == 1
    assert [run["run_date"] for run in _fetch(db_conn, "SELECT run_date FROM email_digest_runs")] == [
        today
    ]
    assert len(posthog.named("email_digest_sent")) == 1


# ======================================================================
# 9. Signed-in only (conftest's auth overrides removed for these requests)
# ======================================================================


def test_the_toggle_and_admin_run_now_need_a_signed_in_caller(
    db_conn, seed_taxonomy, resend_api, posthog, client, test_app, monkeypatch
):
    """No token: 401, and nothing changes, is run or is sent."""
    from api.auth.dependencies import get_current_user, require_admin

    now = datetime.now(timezone.utc)
    reader = _user(
        db_conn,
        CALLER_EMAIL,
        auth0_id=CALLER_SUB,
        email_verified=True,
        last_visit_at=now - timedelta(days=1),
    )
    _job(db_conn, "a", created_at=now - timedelta(hours=1))
    _job(db_conn, "b", created_at=now - timedelta(hours=2))
    # monkeypatch puts both back after the test: test_app is module-scoped.
    monkeypatch.delitem(test_app.dependency_overrides, get_current_user)
    monkeypatch.delitem(test_app.dependency_overrides, require_admin)

    read = client.get("/api/users/email-preferences")
    write = client.put("/api/users/email-preferences", json={"dailyUpdatesEnabled": False})
    run_now = client.post("/api/admin/email-digest/run-now")

    assert (read.status_code, write.status_code, run_now.status_code) == (401, 401, 401)
    assert _user_row(db_conn, reader) == {
        "daily_updates_enabled": True,
        "daily_updates_changed_at": None,
    }
    assert _fetch(db_conn, "SELECT run_date FROM email_digest_runs") == []
    assert _sends(db_conn) == []
    assert resend_api.requests == []
    assert posthog.events == []
