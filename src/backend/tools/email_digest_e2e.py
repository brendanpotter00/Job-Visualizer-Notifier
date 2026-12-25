#!/usr/bin/env python3
"""Local end-to-end run of the daily email digest: one command, PASS or FAIL.

    src/backend/tools/email_digest_e2e.sh            # from the repo root
    .venv/bin/python src/backend/tools/email_digest_e2e.py --help

What it does, in order (docs/implementations/emailDigest/E2E.md has the long form):

1. Makes sure local Postgres answers, drops and recreates its OWN database
   (``email_digest_e2e`` by default; it refuses any ``jobscraper*`` name), builds
   the schema the way LOCAL-SETUP.md step 8 does (``create_all`` + ``alembic stamp
   head``, because the Alembic chain cannot build an empty database), then runs
   ``alembic upgrade head`` as the backend's boot does, and seeds the taxonomy,
   the companies and the boot-time seeds.
2. Seeds five ``@example.com`` users with saved Recent Jobs filters and a set of
   jobs on both sides of every rule (confidence, window, OPEN, http(s) URL).
3. Runs the real 5pm task (``tasks/send_email_digest.py``) with a fake Resend
   that writes every email to disk, and checks who got what against the seed.
4. Starts the real FastAPI app with uvicorn, in this process, on 127.0.0.1.
5. Clicks a job link, opens the unsubscribe page, does the RFC 8058 one-click
   POST, re-subscribes through PUT /api/users/email-preferences, posts a
   Svix-signed Resend bounce, then runs the digest again the same day (a no-op)
   and on the next day (only new jobs; the bounced address gets nothing).
6. Prints the summary and where the emails are, stops the backend, leaves
   Postgres and the database as they are for inspection.

A dev-only tool: ``src/backend/tools/`` is not copied into the Docker image.
Nothing here talks to Resend, PostHog, Auth0 or production. The secrets it uses
are random per run and never printed.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import hashlib
import hmac
import html
import json
import logging
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import traceback
import uuid
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

TOOLS_DIR = Path(__file__).resolve().parent
BACKEND_DIR = TOOLS_DIR.parent
REPO_DIR = BACKEND_DIR.parents[1]

DEFAULT_DB = "email_digest_e2e"
DEFAULT_PG = "postgresql://postgres:postgres@localhost:5432"
DEFAULT_PORT = 8811
DEFAULT_SITE = "https://onesecondswe.dev"
PG_CONTAINER = "jobscraper-postgres"
CHICAGO = ZoneInfo("America/Chicago")
SOURCE_ID = "greenhouse_api"

# Never drop these. Other checkouts and worktrees share the local Postgres.
_PROTECTED_PREFIXES = ("jobscraper",)
_PROTECTED_NAMES = frozenset({"postgres", "template0", "template1"})
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.5 Safari/605.1.15"
)


# =============================================================================
# The seed, and what the README's rules say should happen to it
# =============================================================================


@dataclass(frozen=True)
class SeedUser:
    key: str
    email: str
    auth0_id: str
    email_verified: bool | None
    category: list[str]
    level: list[str]
    subcategory: list[str]
    why: str


@dataclass(frozen=True)
class SeedJob:
    key: str
    company: str
    title: str
    category: str
    level: str
    subcategories: list[str]
    classify_confidence: float
    subcategory_confidence: float | None
    hours_ago: float
    status: str = "OPEN"
    url: str | None = None  # None: a normal https URL
    why: str = ""


USERS: tuple[SeedUser, ...] = (
    SeedUser(
        "alice", "alice@example.com", "auth0|e2e-alice", True,
        ["software_engineering"], ["mid"], ["backend"],
        "verified; filters SWE / backend / mid -> gets a1, a2, a3",
    ),
    SeedUser(
        "bob", "bob@example.com", "auth0|e2e-bob", True,
        ["hardware_engineer"], [], [],
        "only 1 of his 2 jobs clears 0.9 -> one is enough, gets b1",
    ),
    SeedUser(
        "carol", "carol@example.com", "auth0|e2e-carol", True,
        ["software_engineering"], ["mid"], ["backend"],
        "same filters as alice and meets every rule -> gets a1, a2, a3 too",
    ),
    SeedUser(
        "dave", "dave@example.com", "auth0|e2e-dave", None,
        ["software_engineering"], [], [],
        "an auth0| user with email_verified NULL -> not eligible",
    ),
    SeedUser(
        "erin", "erin@example.com", "google-oauth2|e2e-erin", None,
        ["software_engineering"], ["senior"], [],
        "Google subject counts as verified; filters SWE / senior -> gets e1, e2",
    ),
)

JOBS: tuple[SeedJob, ...] = (
    SeedJob("a1", "databricks", "Backend Engineer, Data Platform (e2e a1)",
            "software_engineering", "mid", ["backend"], 0.97, 0.95, 1.0,
            why="alice: clears the bar"),
    SeedJob("a2", "cloudflare", "Backend Engineer, API Gateway (e2e a2)",
            "software_engineering", "mid", ["backend"], 0.92, 0.70, 2.0,
            why="alice: clears the bar (the subcategory needs only 0.6)"),
    SeedJob("a3", "e2e-labs", "Backend Engineer, Billing (e2e a3)",
            "software_engineering", "mid", ["backend"], 0.95, None, 3.0,
            why="alice: NULL subcategory confidence passes (a rule set it); no companies row -> initial-letter logo"),
    SeedJob("x-low-classify", "airbnb", "Backend Engineer, Payments (e2e x-low-classify)",
            "software_engineering", "mid", ["backend"], 0.85, 0.95, 1.5,
            why="dropped by the bar: classify_confidence 0.85"),
    SeedJob("x-low-subcat", "discord", "Backend Engineer, Messaging (e2e x-low-subcat)",
            "software_engineering", "mid", ["backend"], 0.95, 0.55, 2.5,
            why="dropped by the bar: alice filters by subcategory and its confidence is 0.55"),
    SeedJob("x-closed", "datadog", "Backend Engineer, Metrics (e2e x-closed)",
            "software_engineering", "mid", ["backend"], 0.99, 0.99, 1.0, status="CLOSED",
            why="CLOSED"),
    SeedJob("x-old", "dropbox", "Backend Engineer, Sync (e2e x-old)",
            "software_engineering", "mid", ["backend"], 0.99, 0.99, 72.0,
            why="created 3 days ago, outside the window"),
    SeedJob("x-bad-url", "datadog", "Backend Engineer, Logs (e2e x-bad-url)",
            "software_engineering", "mid", ["backend"], 0.99, 0.99, 1.0,
            url="/careers/e2e-relative-link",
            why="URL is not http(s)"),
    SeedJob("x-frontend", "airbnb", "Frontend Engineer, Guest App (e2e x-frontend)",
            "software_engineering", "mid", ["frontend"], 0.99, 0.99, 1.0,
            why="frontend / mid: matches nobody's filters"),
    SeedJob("e1", "anthropic", "Senior Backend Engineer, Inference (e2e e1)",
            "software_engineering", "senior", ["backend"], 0.99, 0.99, 1.25,
            why="erin: clears the bar"),
    SeedJob("e2", "brex", "Senior Frontend Engineer, Cards (e2e e2)",
            "software_engineering", "senior", ["frontend"], 0.93, 0.50, 4.0,
            why="erin: subcategory confidence 0.50 does not matter, she filters by no subcategory"),
    SeedJob("b1", "anduril-e2e", "Hardware Engineer, RF (e2e b1)",
            "hardware_engineer", "mid", [], 0.95, None, 1.0,
            why="bob: clears the bar (the only one)"),
    SeedJob("b2", "anduril-e2e", "Hardware Engineer, Power (e2e b2)",
            "hardware_engineer", "mid", [], 0.60, None, 2.0,
            why="bob: dropped by the bar"),
)

# Hand-worked from README.md "When to send" for the seed above.
EXPECTED_RUN1: dict[str, Any] = {
    "recipients": {
        "alice": ["a1", "a2", "a3"],
        "bob": ["b1"],
        "carol": ["a1", "a2", "a3"],
        "erin": ["e1", "e2"],
    },
    "subjects": {
        # The count, then the newest listed job's age: a1, b1 and e1 were posted
        # 1h, 1h and 1.25h ago.
        "alice": "3 new jobs · posted 1h ago",
        "bob": "1 new job · posted 1h ago",
        "carol": "3 new jobs · posted 1h ago",
        "erin": "2 new jobs · posted 1h ago",
    },
    # alice, bob, carol, erin. dave fails the verified rule.
    "eligible": 4,
    "sent": 4,
    # One clearing job is enough (D3), so bob's b1 goes out.
    "skipped_below_min": 0,
    "failed": 0,
    # alice and carol: x-low-classify, x-low-subcat each. bob: b2. erin: none.
    "dropped_by_confidence": 5,
}


# =============================================================================
# Reporting
# =============================================================================


@dataclass
class Step:
    number: str
    title: str
    checks: list[tuple[bool, str, str]] = field(default_factory=list)
    error: str | None = None
    skipped: str | None = None

    @property
    def ok(self) -> bool:
        return self.skipped is None and self.error is None and all(c[0] for c in self.checks)

    @property
    def status(self) -> str:
        if self.skipped is not None:
            return "SKIP"
        return "PASS" if self.ok else "FAIL"


class Report:
    def __init__(self) -> None:
        self.steps: list[Step] = []

    @property
    def current(self) -> Step:
        return self.steps[-1]

    def begin(self, number: str, title: str) -> Step:
        step = Step(number, title)
        self.steps.append(step)
        print(f"\n== {number}. {title} ==", flush=True)
        return step

    def check(self, ok: bool, label: str, detail: str = "") -> bool:
        self.current.checks.append((bool(ok), label, detail))
        line = f"  {'PASS' if ok else 'FAIL'}  {label}"
        if detail and not ok:
            line += f"\n          {detail}"
        print(line, flush=True)
        return bool(ok)

    def equal(self, label: str, actual: Any, expected: Any) -> bool:
        return self.check(
            actual == expected, label, f"expected {expected!r}, got {actual!r}"
        )

    def note(self, text: str) -> None:
        print(f"        {text}", flush=True)

    @property
    def failed_checks(self) -> int:
        return sum(1 for s in self.steps for c in s.checks if not c[0])

    @property
    def total_checks(self) -> int:
        return sum(len(s.checks) for s in self.steps)

    @property
    def ok(self) -> bool:
        return all(s.ok for s in self.steps)


# =============================================================================
# Helpers: tokens, Svix, rewrites
# =============================================================================


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def verify_link_token(token: str, secret: str) -> tuple[bool, dict[str, Any] | None]:
    """Check a /c/ or /u/ token by the documented format, not the app's code.

    PLAN §6 / src/backend/AGENTS.md: ``base64url(json) + "." +
    base64url(HMAC-SHA256(EMAIL_LINK_SECRET, payload segment))``.
    """
    segment, dot, signature = token.partition(".")
    if not dot:
        return False, None
    expected = _b64url(hmac.new(secret.encode(), segment.encode("ascii"), hashlib.sha256).digest())
    try:
        payload = json.loads(_b64url_decode(segment))
    except ValueError:
        return False, None
    return hmac.compare_digest(expected, signature), payload


def forge_payload(token: str, **changes: Any) -> str:
    """Same signature, edited payload: what an attacker would try."""
    segment, _, signature = token.partition(".")
    payload = json.loads(_b64url_decode(segment))
    payload.update(changes)
    body = json.dumps(payload, separators=(",", ":"))
    return f"{_b64url(body.encode())}.{signature}"


def svix_headers(secret: str, body: bytes, msg_id: str, timestamp: int | None = None) -> dict[str, str]:
    """Sign a webhook the way Svix documents it (docs.svix.com, "Verifying manually").

    Key: base64-decode the part of ``whsec_<base64>`` after the prefix. Signed
    content: ``{svix-id}.{svix-timestamp}.{body}``. Header: ``v1,<base64 HMAC-SHA256>``.
    """
    ts = int(time.time()) if timestamp is None else timestamp
    key = base64.b64decode(secret.split("_", 1)[1])
    signed = f"{msg_id}.{ts}.".encode() + body
    signature = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()
    return {
        "svix-id": msg_id,
        "svix-timestamp": str(ts),
        "svix-signature": f"v1,{signature}",
        "content-type": "application/json",
    }


def vercel_rewrites() -> dict[str, str]:
    """``/c/`` and ``/u/`` → the backend path, read from the repo's vercel.json.

    On the site the email's links go through these rewrites to Railway; there is
    no Vercel locally, so the runner applies the same mapping itself.
    """
    config = json.loads((REPO_DIR / "vercel.json").read_text())
    mapping: dict[str, str] = {}
    for rule in config.get("rewrites", []):
        source = rule.get("source", "")
        if source in ("/c/:token", "/u/:token"):
            mapping[source.split("/")[1]] = urlsplit(rule["destination"]).path
    return mapping


# =============================================================================
# Fakes at the boundaries: Resend and PostHog
# =============================================================================


class FileEmailSender:
    """An ``EmailSender`` (services/email_sender.py) that writes each email to disk.

    Resend is never called. Each email becomes ``NN-<to>.html`` / ``.txt`` /
    ``.json`` (subject, to, from, headers, tags, idempotency key, message id).
    ``from`` is ``EMAIL_FROM``, which ``ResendEmailSender`` would send from.
    """

    def __init__(self, folder: Path, from_address: str) -> None:
        self.folder = folder
        self.from_address = from_address
        self.sent: list[dict[str, Any]] = []
        folder.mkdir(parents=True, exist_ok=True)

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
        message_id = str(uuid.uuid4())
        stem = f"{len(self.sent) + 1:02d}-{to.replace('@', '_at_')}"
        record = {
            "message_id": message_id,
            "to": to,
            "from": self.from_address,
            "subject": subject,
            "headers": dict(headers),
            "tags": dict(tags),
            "idempotency_key": idempotency_key,
            "written_at": datetime.now(timezone.utc).isoformat(),
            "html_file": f"{stem}.html",
            "text_file": f"{stem}.txt",
        }
        (self.folder / f"{stem}.html").write_text(html)
        (self.folder / f"{stem}.txt").write_text(text)
        (self.folder / f"{stem}.json").write_text(json.dumps(record, indent=2) + "\n")
        self.sent.append({**record, "html": html, "text": text})
        return message_id

    def file_count(self) -> int:
        return len(list(self.folder.glob("*.json")))


class RecordingPostHog:
    """Stands in for the PostHog client (``posthog_client._client``); appends JSONL."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.events: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def capture(self, event: str, *, distinct_id: str, properties: dict[str, Any], **_: Any) -> None:
        entry = {"event": event, "distinct_id": distinct_id, "properties": properties}
        with self._lock:
            self.events.append(entry)
            with self.path.open("a") as fh:
                fh.write(json.dumps(entry, default=str) + "\n")

    def named(self, event: str) -> list[dict[str, Any]]:
        with self._lock:
            return [e for e in self.events if e["event"] == event]


# =============================================================================
# Database helpers (the runner's own reads and seed writes)
# =============================================================================


class Db:
    def __init__(self, url: str) -> None:
        import psycopg2
        from psycopg2.extras import RealDictCursor

        self.conn = psycopg2.connect(url, cursor_factory=RealDictCursor)
        self.conn.autocommit = True

    def all(self, query: str, *params: Any) -> list[dict[str, Any]]:
        with self.conn.cursor() as cur:
            cur.execute(query, params)
            return [dict(r) for r in cur.fetchall()]

    def one(self, query: str, *params: Any) -> dict[str, Any] | None:
        rows = self.all(query, *params)
        return rows[0] if rows else None

    def scalar(self, query: str, *params: Any) -> Any:
        row = self.one(query, *params)
        return next(iter(row.values())) if row else None

    def execute(self, query: str, *params: Any) -> None:
        with self.conn.cursor() as cur:
            cur.execute(query, params)

    def close(self) -> None:
        self.conn.close()


def wait_for(fn: Callable[[], bool], timeout: float = 5.0, interval: float = 0.1) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if fn():
            return True
        time.sleep(interval)
    return fn()


# =============================================================================
# The runner
# =============================================================================


class Runner:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.report = Report()
        self.db_name: str = args.db
        self.admin_url = f"{args.pg_url.rstrip('/')}/postgres"
        self.db_url = f"{args.pg_url.rstrip('/')}/{self.db_name}"
        self.site: str = args.site_url.rstrip("/")
        self.port: int = args.port
        self.base_url = f"http://127.0.0.1:{self.port}"
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.out_dir: Path = (args.out or (REPO_DIR / ".e2e-out" / "email-digest" / stamp)).resolve()
        self.email_dir = self.out_dir / "emails"
        # Throwaway per-run secrets. Never printed, never written to disk.
        self.link_secret = secrets.token_urlsafe(32)
        self.webhook_secret = "whsec_" + base64.b64encode(secrets.token_bytes(24)).decode()
        self.internal_key = secrets.token_urlsafe(24) if args.with_internal_key else None
        self.bearer_prefix = f"e2e-{secrets.token_hex(8)}-"
        self.user_ids: dict[str, str] = {}
        self.job_urls: dict[str, str] = {}
        self.job_titles: dict[str, str] = {}
        self.sender: FileEmailSender | None = None
        self.posthog: RecordingPostHog | None = None
        self.db: Db | None = None
        self.server: Any = None
        self.server_thread: threading.Thread | None = None
        self.http: Any = None
        self.today = datetime.now(CHICAGO).date()
        self.rewrites: dict[str, str] = {}
        self.emails_by_user: dict[str, dict[str, Any]] = {}
        self.unsubscribed_at: datetime | None = None

    # ------------------------------------------------------------------ setup

    def configure_environment(self) -> None:
        """Settings are read once at import, so set them before importing ``api``."""
        env = {
            "DATABASE_URL": self.db_url,
            "EMAIL_LINK_SECRET": self.link_secret,
            "RESEND_WEBHOOK_SECRET": self.webhook_secret,
            # A dummy: the fake sender never calls Resend.
            "RESEND_API_KEY": "re_e2e_dummy_never_used",
            "PUBLIC_SITE_URL": self.site,
            "DB_BOOT_CONNECT_RETRY_SECONDS": "0",
        }
        os.environ.update(env)
        # Unset, not empty: an empty INTERNAL_API_KEY would still turn the gate on.
        for name in (
            "INTERNAL_API_KEY", "POSTHOG_PROJECT_TOKEN", "PERPLEXITY_API_KEY",
            "ANTHROPIC_API_KEY", "STRIPE_SECRET_KEY", "BROWSERBASE_API_KEY",
            "PYTEST_SCHEMA", "EMAIL_DIGEST_TEST_RECIPIENTS", "EMAIL_DIGEST_MAX_SENDS_PER_RUN",
            "EMAIL_DIGEST_MIN_CONFIDENCE", "EMAIL_DIGEST_MIN_SUBCATEGORY_CONFIDENCE",
            "EMAIL_DIGEST_MIN_JOBS", "EMAIL_DIGEST_MAX_JOBS",
        ):
            os.environ.pop(name, None)
        if self.internal_key:
            os.environ["INTERNAL_API_KEY"] = self.internal_key
        # Settings also read .env / .env.local from the working directory; run
        # from the output folder so a developer's local env files cannot leak in.
        new_folder = not self.out_dir.exists() or not any(self.out_dir.iterdir())
        self.out_dir.mkdir(parents=True, exist_ok=True)
        gitignore: Path | None = None
        if self.args.out is None:
            gitignore = self.out_dir.parents[1] / ".gitignore"
        elif new_folder and self.out_dir != REPO_DIR and self.out_dir.is_relative_to(REPO_DIR):
            # An --out inside the repo ignores itself. Only a folder this run
            # made (or found empty): a "*" there would hide anything else in it.
            gitignore = self.out_dir / ".gitignore"
        if gitignore is not None and not gitignore.exists():
            gitignore.write_text("# Written by src/backend/tools/email_digest_e2e.py\n*\n")
        os.chdir(self.out_dir)
        for path in (str(BACKEND_DIR), str(REPO_DIR)):
            if path not in sys.path:
                sys.path.insert(0, path)

    def configure_logging(self) -> None:
        """Send the app's logs to ``backend.log`` so the terminal shows only checks."""
        import api.main  # noqa: F401  (its import configures logging; undo that)

        handler = logging.FileHandler(self.out_dir / "backend.log")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        handlers: list[logging.Handler] = [handler]
        if self.args.verbose:
            handlers.append(logging.StreamHandler(sys.stderr))
        root = logging.getLogger()
        root.handlers = handlers
        root.setLevel(logging.INFO)
        for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
            lg = logging.getLogger(name)
            lg.handlers = handlers
            lg.propagate = False

    # ------------------------------------------------------------------ steps

    def run(self) -> int:
        print("Email digest end-to-end run")
        print(f"  database : {self.db_name} (on {urlsplit(self.admin_url).hostname}:{urlsplit(self.admin_url).port or 5432})")
        print(f"  backend  : {self.base_url}")
        print(f"  output   : {self.out_dir}")
        steps: list[tuple[str, str, Callable[[], None], bool]] = [
            ("1", "Postgres and a clean database at the Alembic head", self.step_database, True),
            ("2", "Seed users, saved filters and jobs", self.step_seed, True),
            # Not blocking: a wrong subject should not hide the HTTP results.
            # Steps that need step 3's email fail on their own if it is missing.
            ("3", "The 5pm digest run (real task, fake Resend)", self.step_digest_run, False),
            ("4", "The real backend over HTTP", self.step_start_backend, True),
            ("5a", "A job link in the email (click redirect)", self.step_click, False),
            ("5b", "The unsubscribe page and RFC 8058 one-click", self.step_unsubscribe, False),
            ("5c", "Re-subscribe with PUT /api/users/email-preferences", self.step_resubscribe, False),
            ("5d", "A Svix-signed Resend hard bounce", self.step_bounce_webhook, False),
            ("5e", "A second run the same Chicago day is a no-op", self.step_same_day_rerun, False),
            ("5f", "The next day's run", self.step_next_day_run, False),
        ]
        blocked: str | None = None
        try:
            for number, title, fn, required in steps:
                step = self.report.begin(number, title)
                if blocked is not None:
                    step.skipped = f"skipped: step {blocked} failed"
                    print(f"  SKIP  {step.skipped}")
                    continue
                try:
                    fn()
                except Exception as exc:  # report and keep going where it makes sense
                    step.error = f"{type(exc).__name__}: {exc}"
                    print(f"  FAIL  {number} raised {step.error}", flush=True)
                    self._log_traceback(number)
                print(f"STEP {number} {step.status}", flush=True)
                if required and not step.ok:
                    blocked = number
        except KeyboardInterrupt:
            print("\nInterrupted.")
        finally:
            self.stop_backend()
            if self.db is not None:
                self.db.close()
        return self.summary()

    def _log_traceback(self, number: str) -> None:
        with (self.out_dir / "runner-errors.log").open("a") as fh:
            fh.write(f"--- step {number} ---\n{traceback.format_exc()}\n")
        print(f"        traceback: {self.out_dir / 'runner-errors.log'}", flush=True)

    # 1 -----------------------------------------------------------------------

    def step_database(self) -> None:
        r = self.report
        how = ensure_postgres(self.admin_url)
        r.check(how is not None, f"Postgres answers on {urlsplit(self.admin_url).netloc.split('@')[-1]}", "could not reach or start Postgres")
        if how is None:
            return
        r.note(how)

        import psycopg2
        from psycopg2 import sql

        admin = psycopg2.connect(self.admin_url)
        admin.autocommit = True
        try:
            with admin.cursor() as cur:
                cur.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(self.db_name)))
                cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(self.db_name)))
        finally:
            admin.close()
        r.check(True, f"database {self.db_name} dropped and created empty")

        from alembic.config import Config
        from alembic.script import ScriptDirectory
        from sqlalchemy import create_engine

        import api.db_models as db_models
        from api.migrations import (
            _ALEMBIC_INI,
            _SCRIPT_LOCATION,
            apply_alembic_migrations,
            stamp_alembic_head,
        )

        # LOCAL-SETUP.md step 8: the Alembic chain is baselined on a schema that
        # already existed, so an empty database is built from the models and
        # stamped at head; then `upgrade head` runs as the backend's boot does.
        engine = create_engine(self.db_url)
        try:
            db_models.Base.metadata.create_all(engine)
        finally:
            engine.dispose()
        stamp_alembic_head(self.db_url)
        apply_alembic_migrations(self.db_url)
        cfg = Config(str(_ALEMBIC_INI))
        cfg.set_main_option("script_location", str(_SCRIPT_LOCATION))
        heads = ScriptDirectory.from_config(cfg).get_heads()
        self.db = Db(self.db_url)
        version = [row["version_num"] for row in self.db.all("SELECT version_num FROM alembic_version")]
        r.equal("one Alembic head", len(heads), 1)
        r.equal("alembic_version is at the head after `upgrade head`", version, list(heads))
        r.check(
            self.db.scalar("SELECT to_regclass('metrics.email_clicks_daily') IS NOT NULL"),
            "metrics.email_clicks_daily view exists",
        )
        for table in ("email_digest_runs", "email_digest_sends", "email_digest_send_jobs",
                      "email_suppressions", "resend_events"):
            r.check(self.db.scalar("SELECT to_regclass(%s) IS NOT NULL", table), f"table {table} exists")

        self._seed_reference_data()
        r.equal("job_categories seeded from taxonomy.json", self.db.scalar("SELECT count(*) FROM job_categories"), len(self._taxonomy()["categories"]))
        r.equal("job_levels seeded", self.db.scalar("SELECT count(*) FROM job_levels"), len(self._taxonomy()["levels"]))
        r.equal("job_subcategories seeded", self.db.scalar("SELECT count(*) FROM job_subcategories"), len(self._taxonomy()["subcategories"]))
        r.check(self.db.scalar("SELECT count(*) FROM companies") > 50, "companies seeded from seed/companies_seed.sql")

    @staticmethod
    def _taxonomy() -> dict[str, Any]:
        data: dict[str, Any] = json.loads((BACKEND_DIR / "taxonomy.json").read_text())
        return data

    def _seed_reference_data(self) -> None:
        """What migration bodies and the boot would have put there."""
        assert self.db is not None
        tax = self._taxonomy()
        for c in tax["categories"]:
            self.db.execute(
                "INSERT INTO job_categories (slug, label, sort_order) VALUES (%s, %s, %s)"
                " ON CONFLICT (slug) DO NOTHING",
                c["slug"], c["label"], c["sort_order"],
            )
        # Parents first: new_grad points at entry.
        for lv in sorted(tax["levels"], key=lambda x: x["parent_slug"] is not None):
            self.db.execute(
                "INSERT INTO job_levels (slug, label, rank, parent_slug) VALUES (%s, %s, %s, %s)"
                " ON CONFLICT (slug) DO NOTHING",
                lv["slug"], lv["label"], lv["sort_order"], lv["parent_slug"],
            )
        for s in tax["subcategories"]:
            self.db.execute(
                "INSERT INTO job_subcategories (slug, label, parent_slug, sort_order)"
                " VALUES (%s, %s, %s, %s) ON CONFLICT (slug) DO NOTHING",
                s["slug"], s["label"], s["parent_slug"], s["sort_order"],
            )
        with self.db.conn.cursor() as cur:
            cur.execute((BACKEND_DIR / "seed" / "companies_seed.sql").read_text())

        # The boot-time seeds the backend's lifespan runs (the runner's own
        # lifespan skips them).
        from api.services.companies_seed import seed_company_profiles
        from api.services.company_categories import seed_company_categories

        with self._service_conn() as conn:
            seed_company_profiles(conn)
            seed_company_categories(conn)

    @contextlib.contextmanager
    def _service_conn(self) -> Iterator[Any]:
        """A transactional RealDict connection for the app's own service functions."""
        import psycopg2
        from psycopg2.extras import RealDictCursor

        conn = psycopg2.connect(self.db_url, cursor_factory=RealDictCursor)
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # 2 -----------------------------------------------------------------------

    def step_seed(self) -> None:
        r = self.report
        assert self.db is not None
        from api.services.saved_filters_service import upsert_saved_filters

        now = datetime.now(timezone.utc)
        for user in USERS:
            user_id = uuid.uuid4().hex
            self.user_ids[user.key] = user_id
            self.db.execute(
                "INSERT INTO users (id, auth0_id, email, display_name, created_at, updated_at,"
                " email_verified, last_visit_at, visit_count)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                user_id, user.auth0_id, user.email, f"{user.key.title()} (e2e)",
                (now - timedelta(days=30)).isoformat(), (now - timedelta(days=30)).isoformat(),
                user.email_verified, now - timedelta(days=1), 7,
            )
            with self._service_conn() as conn:
                upsert_saved_filters(
                    conn, user_id,
                    recent_time_window="24h", trend_time_window="90d",
                    locations=[], category=user.category, level=user.level,
                    subcategory=user.subcategory,
                    recent_active_keyword_list_id=None, trend_active_keyword_list_id=None,
                    company_category=[],
                )
        r.equal("users seeded", self.db.scalar("SELECT count(*) FROM users"), len(USERS))
        r.equal("saved filters seeded", self.db.scalar("SELECT count(*) FROM user_saved_filters"), len(USERS))

        for job in JOBS:
            self._insert_job(job, now - timedelta(hours=job.hours_ago))
        r.equal("jobs seeded", self.db.scalar("SELECT count(*) FROM job_listings"), len(JOBS))
        r.equal("job_enrichment rows seeded", self.db.scalar("SELECT count(*) FROM job_enrichment"), len(JOBS))

        r.note("expected, from README 'When to send':")
        for user in USERS:
            r.note(f"  {user.key:6} {user.why}")

    def _insert_job(self, job: SeedJob, created_at: datetime) -> None:
        assert self.db is not None
        job_id = f"e2e-{job.key}"
        url = job.url if job.url is not None else f"https://jobs.example.com/e2e/{job.key}"
        self.job_urls[job.key] = url
        self.job_titles[job.key] = job.title
        self.db.execute(
            "INSERT INTO job_listings (id, title, company, location, url, source_id, created_at,"
            " status, first_seen_at, enrichment_status, enrichment_category, enrichment_level,"
            " enrichment_subcategories)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'done', %s, %s, %s)",
            job_id, job.title, job.company, "San Francisco, CA", url, SOURCE_ID, created_at,
            job.status, created_at, job.category, job.level, job.subcategories,
        )
        self.db.execute(
            "INSERT INTO job_enrichment (source_id, job_listing_id, classify_confidence,"
            " subcategory_confidence) VALUES (%s, %s, %s, %s)",
            SOURCE_ID, job_id, job.classify_confidence, job.subcategory_confidence,
        )

    # 3 -----------------------------------------------------------------------

    def _ticks(self, day: date) -> tuple[int, int]:
        """(the 17:00-Chicago tick, the other tick) of the ``0 22,23 * * *`` UTC cron on ``day``."""
        ticks = [datetime(day.year, day.month, day.day, hour, tzinfo=timezone.utc) for hour in (22, 23)]
        send = [t for t in ticks if t.astimezone(CHICAGO).hour == 17]
        other = [t for t in ticks if t.astimezone(CHICAGO).hour != 17]
        assert len(send) == 1 and len(other) == 1, ticks
        assert send[0].astimezone(CHICAGO).date() == day
        return int(send[0].timestamp()), int(other[0].timestamp())

    def _run_task(self, timestamp: int) -> dict[str, Any] | None:
        """Call the Procrastinate task itself, as the worker would for that tick."""
        from api.tasks.send_email_digest import send_email_digest

        result: dict[str, Any] | None = asyncio.run(send_email_digest(timestamp=timestamp))
        return result

    def step_digest_run(self) -> None:
        r = self.report
        assert self.db is not None
        from api.config import settings
        from api.services import posthog_client
        import api.tasks.send_email_digest as task_module

        self.sender = FileEmailSender(self.email_dir, settings.email_from)
        self.posthog = RecordingPostHog(self.out_dir / "posthog-events.jsonl")
        # The two external boundaries. Everything between them is the real code.
        task_module.resend_sender_from_settings = lambda *_a, **_k: self.sender  # type: ignore[assignment]
        posthog_client._client = self.posthog  # type: ignore[assignment]

        send_tick, other_tick = self._ticks(self.today)
        other_local = datetime.fromtimestamp(other_tick, CHICAGO).strftime("%H:%M")
        result = self._run_task(other_tick)
        r.equal(f"the other cron tick ({other_local} in Chicago) does nothing", result, None)
        r.equal("  ...and writes no run row", self.db.scalar("SELECT count(*) FROM email_digest_runs"), 0)
        r.equal("  ...and sends nothing", self.sender.file_count(), 0)

        result = self._run_task(send_tick)
        r.note(f"17:00 Chicago tick {datetime.fromtimestamp(send_tick, timezone.utc).isoformat()} -> {result}")
        exp = EXPECTED_RUN1
        r.check(result is not None and result.get("ran") is True, "the 17:00 Chicago tick runs the digest", f"got {result!r}")
        if result is None:
            return
        r.equal("run_date is today's Chicago date", result.get("run_date"), self.today.isoformat())
        r.equal("run status", result.get("status"), "done")
        for key in ("eligible", "sent", "skipped_below_min", "failed", "dropped_by_confidence"):
            r.equal(f"run summary {key}", result.get(key), exp[key])

        run = self.db.one("SELECT * FROM email_digest_runs WHERE run_date = %s", self.today)
        r.check(run is not None, "email_digest_runs has today's row")
        if run:
            r.equal("  ...status done, finished_at set", (run["status"], run["finished_at"] is not None), ("done", True))
            r.equal(
                "  ...counts match",
                {k: run[k] for k in ("eligible", "sent", "skipped_below_min", "failed", "dropped_by_confidence")},
                {k: exp[k] for k in ("eligible", "sent", "skipped_below_min", "failed", "dropped_by_confidence")},
            )

        # Who got mail: only alice, bob, carol and erin, one email each.
        by_to = {m["to"]: m for m in self.sender.sent}
        expected_to = {next(u.email for u in USERS if u.key == k) for k in exp["recipients"]}
        r.equal("emails went to exactly alice, bob, carol and erin", sorted(by_to), sorted(expected_to))
        for key in ("dave",):
            email = next(u.email for u in USERS if u.key == key)
            r.check(email not in by_to, f"{key} got no email")
        r.equal("email files on disk (html + txt + json each)", len(list(self.email_dir.iterdir())), 3 * len(expected_to))

        sends = self.db.all("SELECT * FROM email_digest_sends ORDER BY id")
        r.equal("email_digest_sends rows", len(sends), len(expected_to))
        send_by_user = {row["user_id"]: row for row in sends}
        for key, job_keys in exp["recipients"].items():
            self._check_one_email(key, job_keys, by_to, send_by_user)

        events = self.posthog.named("email_digest_sent")
        r.equal(
            "PostHog email_digest_sent for each send (fake client)",
            sorted((e["distinct_id"], e["properties"]["job_count"]) for e in events),
            sorted((next(u.auth0_id for u in USERS if u.key == k), len(v)) for k, v in exp["recipients"].items()),
        )
        self._write_index()

    def _check_one_email(
        self,
        key: str,
        job_keys: list[str],
        by_to: dict[str, dict[str, Any]],
        send_by_user: dict[str, dict[str, Any]],
    ) -> None:
        r = self.report
        assert self.db is not None
        user = next(u for u in USERS if u.key == key)
        user_id = self.user_ids[key]
        message = by_to.get(user.email)
        send = send_by_user.get(user_id)
        if message is None or send is None:
            r.check(False, f"{key}: an email and a send row", f"email={message is not None} send={send is not None}")
            return
        self.emails_by_user[key] = {"message": message, "send": send}
        r.equal(f"{key}: subject", message["subject"], EXPECTED_RUN1["subjects"][key])
        r.equal(
            f"{key}: send row (status, test_mode, to_email, job_count)",
            (send["status"], send["test_mode"], send["to_email"], send["job_count"]),
            ("sent", False, user.email, len(job_keys)),
        )
        r.equal(f"{key}: send row carries the Resend message id", send["resend_message_id"], message["message_id"])
        r.equal(f"{key}: Resend idempotency key", message["idempotency_key"], f"email-digest-{send['id']}")
        listed = [
            row["job_id"] for row in self.db.all(
                "SELECT job_id FROM email_digest_send_jobs WHERE send_id = %s ORDER BY position", send["id"]
            )
        ]
        r.equal(f"{key}: email_digest_send_jobs, newest first", listed, [f"e2e-{k}" for k in job_keys])

        links = [html.unescape(h) for h in re.findall(r'href="([^"]*)"', message["html"])]
        clicks = [h for h in links if h.startswith(f"{self.site}/c/")]
        # Title and View both link to the job: keep the first of each.
        click_order = list(dict.fromkeys(clicks))
        payloads = []
        all_signed = True
        for link in click_order:
            ok, payload = verify_link_token(link.rsplit("/", 1)[1], self.link_secret)
            all_signed = all_signed and ok
            payloads.append(payload or {})
        r.check(all_signed and bool(click_order), f"{key}: every job link is signed with EMAIL_LINK_SECRET (HMAC checked by hand)")
        r.equal(
            f"{key}: job links point at the expected jobs, in order",
            [(p.get("t"), p.get("s"), p.get("src"), p.get("j"), p.get("u")) for p in payloads],
            [("c", send["id"], SOURCE_ID, f"e2e-{k}", self.job_urls[k]) for k in job_keys],
        )
        missing = [link for link in click_order if link not in message["text"]]
        r.check(not missing, f"{key}: the plain-text part carries the same job links", f"missing: {missing[:1]}")
        shown = [k for k, title in self.job_titles.items() if html.escape(title) in message["html"]]
        r.equal(f"{key}: job titles in the HTML are exactly the expected jobs", sorted(shown), sorted(job_keys))

        headers = message["headers"]
        unsub_header = headers.get("List-Unsubscribe", "")
        r.equal(f"{key}: List-Unsubscribe-Post header (RFC 8058)", headers.get("List-Unsubscribe-Post"), "List-Unsubscribe=One-Click")
        match = re.fullmatch(r"<(.+)>", unsub_header)
        unsub_url = match.group(1) if match else ""
        r.check(unsub_url.startswith(f"{self.site}/u/"), f"{key}: List-Unsubscribe is <{self.site}/u/<token>>", unsub_header[:80])
        ok, payload = verify_link_token(unsub_url.rsplit("/", 1)[-1], self.link_secret)
        r.equal(f"{key}: unsubscribe token is signed and names this user", (ok, payload), (True, {"t": "u", "uid": user_id}))
        r.check(unsub_url in links, f"{key}: the footer's unsubscribe link is the header's URL")
        r.check("@" not in "".join(clicks) + unsub_url, f"{key}: no email address in any link")

    def _write_index(self) -> None:
        assert self.sender is not None
        rows = []
        for m in self.sender.sent:
            rows.append(
                "<tr>"
                f"<td>{html.escape(m['to'])}</td>"
                f"<td><a href=\"emails/{html.escape(m['html_file'])}\">{html.escape(m['subject'])}</a></td>"
                f"<td><a href=\"emails/{html.escape(m['text_file'])}\">text</a> · "
                f"<a href=\"emails/{html.escape(m['html_file'][:-5])}.json\">headers</a></td>"
                "</tr>"
            )
        (self.out_dir / "index.html").write_text(
            "<!doctype html><meta charset=utf-8><title>Email digest e2e</title>"
            "<style>body{font:15px system-ui;margin:32px}td{padding:4px 12px}</style>"
            "<h1>Email digest e2e: emails the fake Resend received</h1>"
            f"<p>Links in these emails point at {html.escape(self.site)} and are signed with a"
            " throwaway secret, so clicking them lands on the site's home page.</p>"
            "<table><tr><th>To</th><th>Subject</th><th></th></tr>" + "".join(rows) + "</table>"
        )

    # 4 -----------------------------------------------------------------------

    def step_start_backend(self) -> None:
        r = self.report
        import httpx
        import uvicorn
        from fastapi import Depends, HTTPException
        from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

        from api.auth.claims import TokenClaims
        from api.auth.dependencies import get_optional_user
        from api.config import settings
        from api.dependencies import close_pool, init_pool
        from api.main import app

        r.check(port_is_free(self.port), f"port {self.port} is free", "pass --port to use another")
        self.rewrites = vercel_rewrites()
        r.equal(
            "vercel.json rewrites /c/ and /u/ to the backend",
            self.rewrites,
            {"c": "/api/email/c/:token", "u": "/api/email/u/:token"},
        )

        @contextlib.asynccontextmanager
        async def e2e_lifespan(_app: Any) -> Any:
            # The real lifespan also starts the Procrastinate workers (the real
            # 5pm cron with a real Resend sender), the auto-scraper and the
            # watchdogs. None of that may run here, so only the DB pool opens.
            init_pool(settings.database_url, minconn=1, maxconn=5, timeout=settings.db_pool_timeout)
            _app.state.config = settings
            try:
                yield
            finally:
                close_pool()

        app.router.lifespan_context = e2e_lifespan

        # The backend has no local auth bypass, so JWT validation (and only
        # that) is replaced: a per-run bearer token maps to a seeded user's
        # claims. get_current_user still runs as is (401 without a token).
        claims_by_token: dict[str, TokenClaims] = {}
        for user in USERS:
            claims: TokenClaims = {"sub": user.auth0_id, "email": user.email}
            if user.email_verified is not None:
                claims["email_verified"] = user.email_verified
            claims_by_token[self.bearer_prefix + user.key] = claims
        bearer = HTTPBearer(auto_error=False)

        async def e2e_optional_user(
            credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
        ) -> TokenClaims | None:
            if credentials is None:
                return None
            found = claims_by_token.get(credentials.credentials)
            if found is None:
                raise HTTPException(status_code=401, detail="Invalid token")
            return found

        app.dependency_overrides[get_optional_user] = e2e_optional_user

        config = uvicorn.Config(
            app, host="127.0.0.1", port=self.port, log_config=None, lifespan="on",
            access_log=True,
        )
        self.server = uvicorn.Server(config)
        thread = threading.Thread(target=self.server.run, name="e2e-uvicorn", daemon=True)
        self.server_thread = thread
        thread.start()
        started = wait_for(lambda: self.server.started or not thread.is_alive(), timeout=20)
        r.check(started and self.server.started, f"uvicorn serving the real app on {self.base_url}", "see backend.log")
        self.http = httpx.Client(base_url=self.base_url, follow_redirects=False, timeout=15)
        health = self.http.get("/health")
        r.equal("GET /health", (health.status_code, health.text), (200, "OK"))

    def stop_backend(self) -> None:
        if self.http is not None:
            self.http.close()
            self.http = None
        if self.server is not None and self.server_thread is not None:
            self.server.should_exit = True
            self.server_thread.join(timeout=15)
            print(f"\nBackend stopped{'' if not self.server_thread.is_alive() else ' (thread still alive)'}.")
            self.server = None

    def _auth(self, key: str) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {self.bearer_prefix}{key}"}
        if self.internal_key:
            headers["X-Internal-Key"] = self.internal_key  # what the Vercel proxy adds
        return headers

    def _backend_path(self, url: str, kind: str) -> str:
        prefix = f"{self.site}/{kind}/"
        if not url.startswith(prefix):
            raise AssertionError(f"{url!r} is not a {prefix} link")
        return self.rewrites[kind].replace(":token", url[len(prefix):])

    def _alice(self) -> tuple[dict[str, Any], dict[str, Any]]:
        found = self.emails_by_user.get("alice")
        if found is None:
            raise AssertionError("no email for alice from step 3")
        return found["message"], found["send"]

    # 5a ----------------------------------------------------------------------

    def step_click(self) -> None:
        r = self.report
        assert self.db is not None and self.posthog is not None
        message, send = self._alice()
        links = [html.unescape(h) for h in re.findall(r'href="([^"]*)"', message["html"])]
        clicks = list(dict.fromkeys(h for h in links if h.startswith(f"{self.site}/c/")))
        user_id = self.user_ids["alice"]

        def click_rows() -> list[dict[str, Any]]:
            return self.db.all(  # type: ignore[union-attr]
                "SELECT c.*, extract(epoch FROM c.clicked_at - s.sent_at) AS after_send"
                " FROM job_apply_clicks c JOIN email_digest_sends s ON s.id = c.email_send_id"
                " ORDER BY c.id"
            )

        # Click 1: right after the send.
        resp = self.http.get(self._backend_path(clicks[0], "c"), headers={"User-Agent": BROWSER_UA})
        r.equal("GET /c/<token> -> 302 to the job's own URL", (resp.status_code, resp.headers.get("location")), (302, self.job_urls["a1"]))
        r.equal("  ...Cache-Control: no-store", resp.headers.get("cache-control"), "no-store")
        r.check(wait_for(lambda: len(click_rows()) >= 1), "  ...a job_apply_clicks row is written (after the response)")
        rows = click_rows()
        if rows:
            row = rows[0]
            r.equal(
                "  ...row: user, surface, email_send_id, job",
                (row["user_id"], row["surface"], row["email_send_id"], row["source_id"], row["job_id"]),
                (user_id, "email", send["id"], SOURCE_ID, "e2e-a1"),
            )
            # PLAN §6: a click less than 10 s after sent_at is a link scanner.
            expected_bot = float(row["after_send"]) < 10
            r.equal(f"  ...suspected_bot follows the 10 s rule ({float(row['after_send']):.1f}s after the send)", row["suspected_bot"], expected_bot)
            r.check(row["job_age_seconds"] is not None and row["job_age_seconds"] >= 3000, "  ...job_age_seconds from first_seen_at (about 1h)", str(row["job_age_seconds"]))

        # HEAD logs nothing.
        before = len(click_rows())
        resp = self.http.head(self._backend_path(clicks[0], "c"), headers={"User-Agent": BROWSER_UA})
        r.equal("HEAD /c/<token> -> 302, same Location", (resp.status_code, resp.headers.get("location")), (302, self.job_urls["a1"]))
        time.sleep(1.0)
        r.equal("  ...and logs no click", len(click_rows()), before)

        # A forged payload keeps the old signature: no open redirect.
        token = clicks[0].rsplit("/", 1)[1]
        forged = forge_payload(token, u="https://evil.example.net/phish")
        resp = self.http.get(self.rewrites["c"].replace(":token", forged), headers={"User-Agent": BROWSER_UA})
        r.equal("tampered click token -> 302 to the site home, never the forged URL", (resp.status_code, resp.headers.get("location")), (302, self.site))
        garbage = self.http.get(self.rewrites["c"].replace(":token", token[:-3] + "AAA"), headers={"User-Agent": BROWSER_UA})
        r.equal("bad click signature -> 302 to the site home", (garbage.status_code, garbage.headers.get("location")), (302, self.site))
        time.sleep(0.5)
        r.equal("  ...neither logs a click", len(click_rows()), before)

        # Click 2: at least 10 s after the send, a person's click.
        waited = self.db.scalar("SELECT extract(epoch FROM now() - sent_at) FROM email_digest_sends WHERE id = %s", send["id"])
        if waited is not None and float(waited) < 10.5:
            r.note(f"waiting {10.5 - float(waited):.1f}s so the next click is past the 10 s scanner window")
            time.sleep(10.5 - float(waited))
        resp = self.http.get(self._backend_path(clicks[1], "c"), headers={"User-Agent": BROWSER_UA})
        r.equal("second job link -> 302 to its URL", (resp.status_code, resp.headers.get("location")), (302, self.job_urls["a2"]))
        r.check(wait_for(lambda: len(click_rows()) >= before + 1), "  ...logged")
        rows = click_rows()
        if len(rows) >= before + 1:
            r.equal("  ...suspected_bot false (browser UA, over 10 s after the send)", (rows[-1]["job_id"], rows[-1]["suspected_bot"]), ("e2e-a2", False))

        # D6: a valid token still redirects after the job has closed.
        self.db.execute("UPDATE job_listings SET status = 'CLOSED' WHERE source_id = %s AND id = %s", SOURCE_ID, "e2e-a3")
        resp = self.http.get(self._backend_path(clicks[2], "c"), headers={"User-Agent": BROWSER_UA})
        r.equal("a job closed since the send still redirects (D6)", (resp.status_code, resp.headers.get("location")), (302, self.job_urls["a3"]))
        r.check(wait_for(lambda: len(click_rows()) >= before + 2), "  ...and is logged")

        def mirrored() -> list[tuple[Any, ...]]:
            return [
                (e["distinct_id"], e["properties"].get("surface"), e["properties"].get("email_send_id"), e["properties"].get("job_id"))
                for e in self.posthog.named("job_apply_clicked")  # type: ignore[union-attr]
            ]

        wait_for(lambda: len(mirrored()) >= 3)
        r.equal(
            "PostHog job_apply_clicked mirrors each logged click (fake client)",
            mirrored(),
            [("auth0|e2e-alice", "email", send["id"], f"e2e-{k}") for k in ("a1", "a2", "a3")],
        )

    # 5b ----------------------------------------------------------------------

    def step_unsubscribe(self) -> None:
        r = self.report
        assert self.db is not None and self.posthog is not None
        message, _send = self._alice()
        user_id = self.user_ids["alice"]

        def state(key: str = "alice") -> tuple[bool, Any]:
            row = self.db.one("SELECT daily_updates_enabled, daily_updates_changed_at FROM users WHERE id = %s", self.user_ids[key])  # type: ignore[union-attr]
            assert row is not None
            return row["daily_updates_enabled"], row["daily_updates_changed_at"]

        links = [html.unescape(h) for h in re.findall(r'href="([^"]*)"', message["html"])]
        footer = next(h for h in links if h.startswith(f"{self.site}/u/"))
        path = self._backend_path(footer, "u")
        page = self.http.get(path, headers={"User-Agent": BROWSER_UA})
        r.equal("GET the footer's unsubscribe link -> 200 HTML", (page.status_code, page.headers.get("content-type", "").split(";")[0]), (200, "text/html"))
        r.check("Turn off daily job updates?" in page.text, "  ...the confirm page asks 'Turn off daily job updates?'")
        form = re.search(r'<form method="post" action="([^"]*)"', page.text)
        action = urljoin(f"{self.base_url}{path}", html.unescape(form.group(1))) if form else None
        r.equal("  ...its button POSTs back to the same URL", action, f"{self.base_url}{path}")
        r.equal("  ...and a GET changes nothing (PLAN §6: scanners open links)", state(), (True, None))

        # A forged unsubscribe token: carol's id with alice's signature.
        forged = forge_payload(footer.rsplit("/", 1)[1], uid=self.user_ids["carol"])
        forged_path = self.rewrites["u"].replace(":token", forged)
        bad_get = self.http.get(forged_path)
        bad_post = self.http.post(forged_path, content=b"List-Unsubscribe=One-Click", headers={"Content-Type": "application/x-www-form-urlencoded"})
        r.equal("tampered unsubscribe token -> 400 on GET and POST", (bad_get.status_code, bad_post.status_code), (400, 400))
        r.equal("  ...carol is still subscribed", state("carol"), (True, None))

        unsub_url = re.fullmatch(r"<(.+)>", message["headers"]["List-Unsubscribe"]).group(1)  # type: ignore[union-attr]
        one_click_path = self._backend_path(unsub_url, "u")
        resp = self.http.post(
            one_click_path,
            content=b"List-Unsubscribe=One-Click",
            headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": "Gmail one-click"},
        )
        r.equal("RFC 8058 POST to the List-Unsubscribe URL -> 200", resp.status_code, 200)
        r.check("unsubscribed" in resp.text, "  ...'You're unsubscribed' page")
        enabled, changed_at = state()
        db_now = self.db.scalar("SELECT now()")
        r.equal("  ...users.daily_updates_enabled is false", enabled, False)
        r.check(changed_at is not None and timedelta(0) <= db_now - changed_at < timedelta(minutes=2), "  ...daily_updates_changed_at stamped just now", str(changed_at))
        self.unsubscribed_at = changed_at
        events = self.posthog.named("email_unsubscribed")
        r.equal("  ...PostHog email_unsubscribed, source one_click", [(e["distinct_id"], e["properties"].get("source")) for e in events], [("auth0|e2e-alice", "one_click")])

        again = self.http.post(one_click_path, content=b"List-Unsubscribe=One-Click", headers={"Content-Type": "application/x-www-form-urlencoded"})
        r.equal("a repeat one-click POST -> 200, nothing changes", (again.status_code, state()[1], len(self.posthog.named("email_unsubscribed"))), (200, changed_at, 1))

    # 5c ----------------------------------------------------------------------

    def step_resubscribe(self) -> None:
        r = self.report
        assert self.db is not None and self.posthog is not None
        prefs = "/api/users/email-preferences"

        def get_prefs(key: str) -> tuple[int, Any]:
            resp = self.http.get(prefs, headers=self._auth(key))
            return resp.status_code, resp.json() if resp.status_code == 200 else resp.text

        r.equal(
            "GET email-preferences as alice -> off, reason daily_updates_off",
            get_prefs("alice"),
            (200, {"dailyUpdatesEnabled": False, "verified": True, "eligibleReason": "daily_updates_off"}),
        )
        no_auth = self.http.put(prefs, json={"dailyUpdatesEnabled": True}, headers={k: v for k, v in self._auth("alice").items() if k != "Authorization"})
        r.equal("PUT without a token -> 401", no_auth.status_code, 401)
        if self.internal_key:
            no_key = self.http.put(prefs, json={"dailyUpdatesEnabled": True}, headers={"Authorization": f"Bearer {self.bearer_prefix}alice"})
            r.equal("PUT without X-Internal-Key -> 401 from the gate", (no_key.status_code, no_key.json()), (401, {"detail": "Unauthorized"}))

        resp = self.http.put(prefs, json={"dailyUpdatesEnabled": True}, headers=self._auth("alice"))
        r.equal(
            "PUT {dailyUpdatesEnabled: true} as alice -> 200, back on",
            (resp.status_code, resp.json() if resp.status_code == 200 else resp.text),
            (200, {"dailyUpdatesEnabled": True, "verified": True, "eligibleReason": None}),
        )
        row = self.db.one("SELECT daily_updates_enabled, daily_updates_changed_at FROM users WHERE id = %s", self.user_ids["alice"])
        assert row is not None
        before = self.unsubscribed_at
        r.equal("  ...users.daily_updates_enabled is true", row["daily_updates_enabled"], True)
        r.check(before is not None and row["daily_updates_changed_at"] > before, "  ...daily_updates_changed_at moved forward", f"{before} -> {row['daily_updates_changed_at']}")
        events = self.posthog.named("email_resubscribed")
        r.equal("  ...PostHog email_resubscribed, source toggle", [(e["distinct_id"], e["properties"].get("source")) for e in events], [("auth0|e2e-alice", "toggle")])

        # The rest of the seed, as the settings switch reports it.
        r.equal("carol meets every rule", get_prefs("carol"), (200, {"dailyUpdatesEnabled": True, "verified": True, "eligibleReason": None}))
        r.equal("dave is not verified (auth0|, email_verified NULL)", get_prefs("dave"), (200, {"dailyUpdatesEnabled": True, "verified": False, "eligibleReason": "email_not_verified"}))
        r.equal("erin counts as verified (google-oauth2| subject)", get_prefs("erin"), (200, {"dailyUpdatesEnabled": True, "verified": True, "eligibleReason": None}))

    # 5d ----------------------------------------------------------------------

    def step_bounce_webhook(self) -> None:
        r = self.report
        assert self.db is not None
        message, send = self._alice()
        svix_id = f"msg_e2e{secrets.token_hex(10)}"
        event = {
            "type": "email.bounced",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "data": {
                "created_at": datetime.now(timezone.utc).isoformat(),
                "email_id": send["resend_message_id"],
                "from": message["from"],
                "to": [message["to"]],
                "subject": message["subject"],
                "bounce": {
                    "message": "The recipient's mailbox does not exist.",
                    "subType": "General",
                    "type": "Permanent",
                },
            },
        }
        body = json.dumps(event).encode()

        wrong_secret = "whsec_" + base64.b64encode(secrets.token_bytes(24)).decode()
        bad = self.http.post("/api/email/webhook", content=body, headers=svix_headers(wrong_secret, body, svix_id))
        r.equal("webhook signed with the wrong secret -> 400", bad.status_code, 400)
        r.equal("  ...and writes nothing", (self.db.scalar("SELECT count(*) FROM resend_events"), self.db.scalar("SELECT count(*) FROM email_suppressions")), (0, 0))

        resp = self.http.post("/api/email/webhook", content=body, headers=svix_headers(self.webhook_secret, body, svix_id))
        r.equal("Svix-signed email.bounced (Permanent) -> 200 {received: true}", (resp.status_code, resp.json() if resp.status_code == 200 else resp.text), (200, {"received": True}))
        sup = self.db.all("SELECT email, reason, source_event_id FROM email_suppressions")
        r.equal("  ...email_suppressions has alice's address, reason bounce", sup, [{"email": "alice@example.com", "reason": "bounce", "source_event_id": svix_id}])
        r.equal("  ...her send is now 'bounced'", self.db.scalar("SELECT status FROM email_digest_sends WHERE id = %s", send["id"]), "bounced")
        r.equal("  ...resend_events records the delivery", self.db.all("SELECT svix_id, type FROM resend_events"), [{"svix_id": svix_id, "type": "email.bounced"}])

        replay = self.http.post("/api/email/webhook", content=body, headers=svix_headers(self.webhook_secret, body, svix_id))
        r.equal("a replay (same svix-id) -> 200 and no new rows", (replay.status_code, self.db.scalar("SELECT count(*) FROM resend_events")), (200, 1))

        prefs = self.http.get("/api/users/email-preferences", headers=self._auth("alice"))
        r.equal("GET email-preferences as alice -> reason suppressed", prefs.json() if prefs.status_code == 200 else prefs.text, {"dailyUpdatesEnabled": True, "verified": True, "eligibleReason": "suppressed"})

    # 5e ----------------------------------------------------------------------

    def step_same_day_rerun(self) -> None:
        r = self.report
        assert self.db is not None and self.sender is not None
        # New jobs: n1, n2 match erin, so a run that ignored the day's claim WOULD
        # email her; n3, n4 match alice and carol, so tomorrow's run (5f) sends
        # them to carol, and only alice's suppression (5d) keeps her out.
        now = datetime.now(timezone.utc)
        new_jobs = (
            SeedJob("n1", "datadog", "Senior Backend Engineer, Edge (e2e n1)",
                    "software_engineering", "senior", ["backend"], 0.95, 0.95, 0),
            SeedJob("n2", "cloudflare", "Senior Platform Engineer (e2e n2)",
                    "software_engineering", "senior", ["backend"], 0.95, 0.95, 0),
            SeedJob("n3", "databricks", "Backend Engineer, Jobs Service (e2e n3)",
                    "software_engineering", "mid", ["backend"], 0.96, 0.96, 0),
            SeedJob("n4", "discord", "Backend Engineer, Voice (e2e n4)",
                    "software_engineering", "mid", ["backend"], 0.94, 0.94, 0),
        )
        for minutes, job in enumerate(new_jobs, start=1):
            self._insert_job(job, now - timedelta(minutes=minutes))
        files_before = self.sender.file_count()
        sends_before = self.db.scalar("SELECT count(*) FROM email_digest_sends")
        run_before = self.db.one("SELECT * FROM email_digest_runs WHERE run_date = %s", self.today)
        send_tick, _ = self._ticks(self.today)
        result = self._run_task(send_tick)
        r.equal(
            "the same 17:00 tick again -> ran false, already_ran",
            (result or {}).get("ran"), False,
        )
        r.equal("  ...skip reason", (result or {}).get("skip_reason"), "already_ran")
        r.equal("  ...no new fake-Resend files", self.sender.file_count(), files_before)
        r.equal("  ...no new email_digest_sends rows", self.db.scalar("SELECT count(*) FROM email_digest_sends"), sends_before)
        r.equal("  ...today's run row is unchanged", self.db.one("SELECT * FROM email_digest_runs WHERE run_date = %s", self.today), run_before)

    # 5f ----------------------------------------------------------------------

    def step_next_day_run(self) -> None:
        r = self.report
        assert self.db is not None and self.sender is not None
        tomorrow = self.today + timedelta(days=1)
        send_tick, _ = self._ticks(tomorrow)
        before = len(self.sender.sent)
        result = self._run_task(send_tick)
        r.note(f"tomorrow's 17:00 Chicago tick -> {result}")
        # alice is suppressed now (without that she would get n3, n4); bob has
        # nothing new (b1 went out yesterday, b2 is older than his window), so he
        # is skipped below the minimum; carol has n3, n4, and her
        # window reaches 2 h back from her first digest, so x-low-classify is
        # dropped again (x-low-subcat is older than that); erin has n1, n2.
        r.equal(
            "run summary (eligible, sent, skipped_below_min, failed, dropped_by_confidence)",
            tuple((result or {}).get(k) for k in ("eligible", "sent", "skipped_below_min", "failed", "dropped_by_confidence")),
            (3, 2, 1, 0, 1),
        )
        new = self.sender.sent[before:]
        r.equal(
            "carol and erin got an email; the bounced address got nothing",
            sorted(m["to"] for m in new),
            ["carol@example.com", "erin@example.com"],
        )
        by_to = {m["to"]: m for m in new}
        for key, job_keys, subject in (
            # n1 and n3 were posted minutes before this run.
            ("carol", ["n3", "n4"], "2 new jobs · posted "),
            ("erin", ["n1", "n2"], "2 new jobs · posted "),
        ):
            message = by_to.get(f"{key}@example.com")
            if message is None:
                continue
            send = self.db.one("SELECT * FROM email_digest_sends WHERE run_date = %s AND user_id = %s", tomorrow, self.user_ids[key])
            listed = [row["job_id"] for row in self.db.all("SELECT job_id FROM email_digest_send_jobs WHERE send_id = %s ORDER BY position", send["id"])] if send else []
            r.equal(f"  ...{key}: only the 2 new jobs (day 1's are never sent twice)", listed, [f"e2e-{k}" for k in job_keys])
            r.check(
                re.fullmatch(re.escape(subject) + r"\d+m ago", message["subject"]) is not None,
                f"  ...{key}: subject",
                message["subject"],
            )

    # 6 -----------------------------------------------------------------------

    def summary(self) -> int:
        report = self.report
        print("\n== 6. Summary ==")
        for step in report.steps:
            passed = sum(1 for c in step.checks if c[0])
            extra = f" ({step.skipped})" if step.skipped else f" ({passed}/{len(step.checks)} checks)"
            if step.error:
                extra += f" error: {step.error}"
            print(f"  {step.status}  {step.number}. {step.title}{extra}")
        verdict = "PASS" if report.ok else "FAIL"
        print(f"\nRESULT: {verdict} ({report.total_checks} checks, {report.failed_checks} failed)")
        if self.sender is not None:
            print(f"Emails (fake Resend): {self.email_dir}")
            print(f"  open them: open {self.out_dir / 'index.html'}")
        print(f"Backend log: {self.out_dir / 'backend.log'}")
        print(f"Database left in place for inspection: {self.db_name}")
        summary = {
            "result": verdict,
            "database": self.db_name,
            "steps": [
                {
                    "number": s.number,
                    "title": s.title,
                    "status": s.status,
                    "error": s.error,
                    "checks": [{"ok": ok, "label": label, "detail": detail} for ok, label, detail in s.checks],
                }
                for s in report.steps
            ],
        }
        (self.out_dir / "summary.json").write_text(json.dumps(summary, indent=2, default=str) + "\n")
        return 0 if report.ok else 1


# =============================================================================
# Postgres plumbing
# =============================================================================


def can_connect(url: str) -> bool:
    import psycopg2

    try:
        psycopg2.connect(url, connect_timeout=3).close()
        return True
    except psycopg2.OperationalError:
        return False


def ensure_postgres(admin_url: str) -> str | None:
    """Make sure the local Postgres answers. Returns how, or None if it never did.

    ``docker compose up -d postgres`` from a WORKTREE would start a second
    compose project whose ``container_name`` collides with the main checkout's
    ``jobscraper-postgres``, so: already up -> nothing; that container exists
    but is stopped -> ``docker start``; no container at all -> compose up.
    """
    if can_connect(admin_url):
        return "already running"
    probe = subprocess.run(
        ["docker", "inspect", "-f", "{{.State.Running}}", PG_CONTAINER],
        capture_output=True, text=True,
    )
    if probe.returncode == 0:
        subprocess.run(["docker", "start", PG_CONTAINER], check=True, capture_output=True)
        how = f"started the existing {PG_CONTAINER} container"
    else:
        subprocess.run(["docker", "compose", "up", "-d", "postgres"], cwd=REPO_DIR, check=True)
        how = "docker compose up -d postgres"
    if wait_for(lambda: can_connect(admin_url), timeout=60, interval=1.0):
        return how
    return None


def port_is_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def check_target(db_name: str, pg_url: str) -> str | None:
    """Why this database must not be used, or None if it is fine."""
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", db_name):
        return f"database name {db_name!r} must be lower-case letters, digits and _"
    if db_name in _PROTECTED_NAMES or db_name.startswith(_PROTECTED_PREFIXES):
        return (
            f"refusing to drop {db_name!r}: names starting with 'jobscraper' belong to the"
            " shared dev database and other checkouts"
        )
    host = urlsplit(pg_url).hostname or ""
    if host not in _LOOPBACK_HOSTS:
        return f"refusing a non-local Postgres host {host!r}; this tool drops its database"
    if urlsplit(pg_url).path not in ("", "/"):
        return "--pg-url is the server URL without a database name"
    return None


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Recreate a full email digest cycle locally and report PASS/FAIL.",
    )
    parser.add_argument("--db", default=os.environ.get("E2E_DB", DEFAULT_DB),
                        help=f"the runner's own database, dropped and recreated each run (default {DEFAULT_DB}; env E2E_DB)")
    parser.add_argument("--pg-url", default=os.environ.get("E2E_PG_URL", DEFAULT_PG),
                        help=f"local Postgres server URL, no database (default {DEFAULT_PG}; env E2E_PG_URL)")
    parser.add_argument("--port", type=int, default=int(os.environ.get("E2E_PORT", DEFAULT_PORT)),
                        help=f"port for the backend (default {DEFAULT_PORT}; env E2E_PORT)")
    parser.add_argument("--site-url", default=os.environ.get("E2E_SITE_URL", DEFAULT_SITE),
                        help=f"PUBLIC_SITE_URL the email's links are built on (default {DEFAULT_SITE})")
    parser.add_argument("--out", type=Path, default=None,
                        help="output folder (default <repo>/.e2e-out/email-digest/<timestamp>)")
    parser.add_argument("--with-internal-key", action="store_true",
                        help="also set a throwaway INTERNAL_API_KEY, as production has, and send it only"
                             " where the Vercel proxy would (the email routes must work without it)")
    parser.add_argument("--verbose", action="store_true", help="also stream the backend's log to stderr")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    problem = check_target(args.db, args.pg_url)
    if problem:
        print(f"email_digest_e2e: {problem}", file=sys.stderr)
        return 2
    runner = Runner(args)
    runner.configure_environment()
    runner.configure_logging()
    return runner.run()


if __name__ == "__main__":
    sys.exit(main())
