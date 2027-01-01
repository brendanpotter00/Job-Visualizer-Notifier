"""Integration tests: fetch_workday_company Procrastinate task.

Mirrors test_fetch_lever_company verbatim, adapted for Workday's POST +
provider_config shape. Tests run against a real per-worker Postgres
schema (see conftest.db_conn) with httpx replaced by a MockTransport.
The Procrastinate worker is run in one-shot drain mode so each test
reaches a terminal state deterministically.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import httpx
import psycopg2
import pytest
import pytest_asyncio
from psycopg2 import sql

from api.tasks import procrastinate_app as task_module_pkg  # noqa: F401
from api.tasks.fetch_workday_company import fetch_workday_company
from api.tasks.procrastinate_app import (
    ensure_schema_async,
    procrastinate_app,
)
from scripts.shared.constants import SourceId
from scripts.shared.incremental import MISSED_RUN_THRESHOLD


pytestmark = pytest.mark.asyncio

_HEALTH_WATCH_SKILL = (
    Path(__file__).resolve().parents[4] / ".claude/skills/scraper-health-watch/SKILL.md"
)


_PROVIDER_CONFIG: dict[str, Any] = {
    "base_url": "https://test.wd5.myworkdayjobs.com",
    "tenant_slug": "test",
    "career_site_slug": "TestCareerSite",
}


def _seed_company(
    conn,
    company_id: str,
    board_token: str,
    provider_config: dict[str, Any] | None = None,
) -> None:
    """Insert a Workday companies row with a JSONB provider_config.

    Workday-specific: also writes provider_config (other ATS seeds
    leave it as the server default '{}'::jsonb).
    """
    if provider_config is None:
        provider_config = _PROVIDER_CONFIG
    cur = conn.cursor()
    cur.execute(
        sql.SQL(
            "INSERT INTO {} (id, display_name, ats, board_token, enabled, provider_config) "
            "VALUES (%s, %s, %s, %s, %s, CAST(%s AS jsonb))"
        ).format(sql.Identifier("companies")),
        (
            company_id, company_id.title(), "workday", board_token, True,
            json.dumps(provider_config),
        ),
    )
    conn.commit()


def _seed_job(
    conn,
    job_id: str,
    company: str,
    *,
    status: str = "OPEN",
    consecutive_misses: int = 0,
) -> None:
    cur = conn.cursor()
    cur.execute(
        sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
            sql.Identifier("job_listings"),
            sql.SQL(", ").join(
                sql.Identifier(c)
                for c in (
                    "id", "title", "company", "location", "url", "source_id",
                    "details", "created_at", "status", "has_matched",
                    "ai_metadata", "first_seen_at", "details_scraped",
                )
            ),
            sql.SQL(", ").join(sql.Placeholder() for _ in range(13)),
        ),
        (
            job_id, "T", company, "L", "https://x", SourceId.WORKDAY,
            json.dumps({}), "2025-01-01T00:00:00Z", status, False,
            json.dumps({}), "2025-01-01T00:00:00Z", True,
        ),
    )
    conn.commit()
    # The AFTER INSERT trigger seeded job_freshness at consecutive_misses=0;
    # mirror the seeded value into the sidecar (freshness is authoritative there).
    if consecutive_misses:
        cur.execute(
            "UPDATE job_freshness SET consecutive_misses = %s "
            "WHERE source_id = %s AND id = %s",
            (consecutive_misses, SourceId.WORKDAY, job_id),
        )
        conn.commit()


def _job_row(conn, job_id: str, source_id: str = SourceId.WORKDAY) -> dict | None:
    cur = conn.cursor()
    cur.execute(
        # Freshness lives only on the sidecar now — the Unit-4 contract
        # migration dropped last_seen_at/consecutive_misses from job_listings,
        # so f.* is the sole source of those two keys in the row dict.
        sql.SQL(
            "SELECT {0}.*, f.last_seen_at, f.consecutive_misses "
            "FROM {0} JOIN job_freshness f "
            "ON f.source_id = {0}.source_id AND f.id = {0}.id "
            "WHERE {0}.source_id = %s AND {0}.id = %s"
        ).format(sql.Identifier("job_listings")),
        (source_id, job_id),
    )
    return cur.fetchone()


def _scrape_runs(conn, company: str) -> list[dict]:
    cur = conn.cursor()
    cur.execute(
        sql.SQL(
            "SELECT * FROM {} WHERE company = %s ORDER BY started_at DESC"
        ).format(sql.Identifier("scrape_runs")),
        (company,),
    )
    return list(cur.fetchall())


def _make_raw_workday_posting(req_id: str, title: str = "Engineer") -> dict:
    """Single-page Workday CXS posting fixture."""
    return {
        "title": title,
        "externalPath": f"/job/US-CA-Santa-Clara/{title.replace(' ', '-')}_{req_id}",
        "locationsText": "Santa Clara, CA",
        "postedOn": "Posted Today",
        "bulletFields": [req_id],
    }


def _make_workday_response(jobs: list[dict], total: int | None = None) -> dict:
    if total is None:
        total = len(jobs)
    return {"total": total, "jobPostings": jobs}


def _patch_httpx(monkeypatch, handler) -> None:
    """Patch the task module's httpx.AsyncClient so it returns a
    MockTransport-backed client."""
    import api.tasks.fetch_workday_company as task_mod

    transport = httpx.MockTransport(handler)

    class _PatchedClient(httpx.AsyncClient):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = transport
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(task_mod.httpx, "AsyncClient", _PatchedClient)


def _patch_normalize_defer(monkeypatch):
    """Patch normalize_location.configure so .defer_async is an AsyncMock.

    Canonical edge coverage (AlreadyEnqueued, safety-guard) lives in
    test_fetch_greenhouse_company.py. Returns (defer_mock, configure_calls).
    """
    from unittest.mock import AsyncMock, MagicMock

    import api.tasks.fetch_workday_company as task_mod

    defer_mock = AsyncMock(return_value=None)
    configure_calls = []

    def fake_configure(*args, **kwargs):
        configure_calls.append(kwargs)
        configured = MagicMock()
        configured.defer_async = defer_mock
        return configured

    monkeypatch.setattr(task_mod.normalize_location, "configure", fake_configure)
    return defer_mock, configure_calls


@pytest_asyncio.fixture
async def procrastinate_open(db_conn):
    """Open Procrastinate against the active test schema."""
    schema = os.environ.get("PYTEST_SCHEMA")
    assert schema, "db_conn fixture must set PYTEST_SCHEMA"

    prev_pgoptions = os.environ.get("PGOPTIONS")
    os.environ["PGOPTIONS"] = f'-c search_path="{schema}",public'
    try:
        await procrastinate_app.open_async()
        try:
            await ensure_schema_async(procrastinate_app)
            # Wipe leftover workday task rows from prior tests in this
            # module so each case starts with an empty queue. Mirrors
            # the cleanup pattern in test_fetch_lever_company.
            cur = db_conn.cursor()
            cur.execute(
                "DELETE FROM procrastinate_jobs "
                "WHERE task_name IN "
                "('fetch_workday_company', 'enqueue_workday_fan_out')"
            )
            db_conn.commit()
            yield
        finally:
            await procrastinate_app.close_async()
    finally:
        if prev_pgoptions is None:
            os.environ.pop("PGOPTIONS", None)
        else:
            os.environ["PGOPTIONS"] = prev_pgoptions


async def _drain(timeout: float = 15.0) -> None:
    # Disable periodic registry during drain — see test_fetch_lever_company
    # for the load-bearing explanation (Procrastinate's deferrer backfills
    # the last 10 minutes of cron ticks on a fresh App.open_async()).
    saved_periodics = procrastinate_app.periodic_registry.periodic_tasks
    procrastinate_app.periodic_registry.periodic_tasks = {}
    try:
        worker_task = asyncio.create_task(
            procrastinate_app.run_worker_async(
                queues=["workday_fetch"],
                concurrency=1,
                wait=False,
                install_signal_handlers=False,
            )
        )
        try:
            await asyncio.wait_for(worker_task, timeout=timeout)
        except asyncio.TimeoutError:
            worker_task.cancel()
            try:
                await worker_task
            except asyncio.CancelledError:
                pass
            raise
    finally:
        procrastinate_app.periodic_registry.periodic_tasks = saved_periodics


class TestFetchWorkdayCompany:
    async def test_happy_path_inserts_new_marks_missing(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        company = "nvidia"
        token = "nvidia"
        _seed_company(db_conn, company, token)

        existing_a = "JR-AAA"
        existing_b = "JR-BBB"
        existing_c = "JR-CCC"
        _seed_job(db_conn, existing_a, company)
        _seed_job(db_conn, existing_b, company)
        _seed_job(db_conn, existing_c, company)

        # Workday returns JR-AAA, JR-BBB, JR-DDD; JR-CCC disappears.
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.method == "POST"
            jobs = [
                _make_raw_workday_posting("JR-AAA"),
                _make_raw_workday_posting("JR-BBB"),
                _make_raw_workday_posting("JR-DDD"),
            ]
            return httpx.Response(200, json=_make_workday_response(jobs))

        _patch_httpx(monkeypatch, handler)

        await fetch_workday_company.defer_async(
            company_id=company, board_token=token, provider_config=_PROVIDER_CONFIG,
        )
        await _drain()
        db_conn.rollback()

        new_row = _job_row(db_conn, "JR-DDD")
        assert new_row is not None, "new job not inserted"
        assert new_row["status"] == "OPEN"

        a_row = _job_row(db_conn, existing_a)
        b_row = _job_row(db_conn, existing_b)
        assert a_row["consecutive_misses"] == 0
        assert b_row["consecutive_misses"] == 0

        c_row = _job_row(db_conn, existing_c)
        assert c_row["consecutive_misses"] == 1
        assert c_row["status"] == "OPEN"

        runs = _scrape_runs(db_conn, company)
        assert len(runs) == 1
        assert runs[0]["mode"] == "full"
        assert runs[0]["jobs_seen"] == 3
        assert runs[0]["new_jobs"] == 1
        assert runs[0]["closed_jobs"] == 0
        assert runs[0]["error_count"] == 0

    async def test_second_run_closes_persistently_missing(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        company = "adobe"
        token = "adobe"
        _seed_company(db_conn, company, token)

        keeper = "JR-KEEP"
        ghost = "JR-GHOST"
        _seed_job(db_conn, keeper, company)
        _seed_job(db_conn, ghost, company, consecutive_misses=1)

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json=_make_workday_response([_make_raw_workday_posting("JR-KEEP")]),
            )

        _patch_httpx(monkeypatch, handler)

        await fetch_workday_company.defer_async(
            company_id=company, board_token=token, provider_config=_PROVIDER_CONFIG,
        )
        await _drain()
        db_conn.rollback()

        ghost_row = _job_row(db_conn, ghost)
        assert ghost_row["consecutive_misses"] >= 2
        assert ghost_row["status"] == "CLOSED"
        assert ghost_row["closed_on"] is not None

        runs = _scrape_runs(db_conn, company)
        assert runs[0]["closed_jobs"] == 1

    async def test_pinned_job_reopens_and_the_label_row_closes(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        """Rows left by the old id rule repair themselves in two runs: the job
        closed while it was pinned reopens, and the row named after the label
        closes."""
        company = "intel"
        _seed_company(db_conn, company, company)
        _seed_job(db_conn, "JR0288669", company, status="CLOSED")
        _seed_job(db_conn, "Spotlight Job", company)

        def handler(request: httpx.Request) -> httpx.Response:
            pinned = [_make_raw_workday_posting(i) for i in ("JR0288669", "JR0290307")]
            for posting in pinned:
                posting["bulletFields"].insert(0, "Spotlight Job")
            return httpx.Response(200, json=_make_workday_response(pinned))

        _patch_httpx(monkeypatch, handler)

        for _ in range(2):
            await fetch_workday_company.defer_async(
                company_id=company, board_token=company,
                provider_config=_PROVIDER_CONFIG,
            )
            await _drain()
        db_conn.rollback()

        reopened = _job_row(db_conn, "JR0288669")
        assert reopened["status"] == "OPEN"
        assert reopened["closed_on"] is None
        assert _job_row(db_conn, "JR0290307")["status"] == "OPEN"
        assert _job_row(db_conn, "Spotlight Job")["status"] == "CLOSED"

    async def test_cold_start_does_not_trip_safety_guard(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        """No active jobs + 0 jobs from API must NOT trip the guard.

        Mirrors the cold-start invariant from fetch_lever_company tests.
        The ``active_count > 0`` precondition is what protects brand-new
        Workday boards being onboarded — without it, every cold-start
        tick would record error_count=1 and mask real outages later.
        """
        company = "freshboard"
        token = "freshboard"
        _seed_company(db_conn, company, token)

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=_make_workday_response([], total=0))

        _patch_httpx(monkeypatch, handler)

        await fetch_workday_company.defer_async(
            company_id=company, board_token=token, provider_config=_PROVIDER_CONFIG,
        )
        await _drain()
        db_conn.rollback()

        runs = _scrape_runs(db_conn, company)
        assert len(runs) == 1
        assert runs[0]["error_count"] == 0
        assert runs[0]["jobs_seen"] == 0
        assert runs[0]["new_jobs"] == 0
        assert runs[0]["closed_jobs"] == 0

    async def test_safety_guard_skips_destructive_writes(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        company = "snap"
        token = "snap"
        _seed_company(db_conn, company, token)

        for i in range(100):
            _seed_job(db_conn, f"JR-{i:04d}", company)

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=_make_workday_response([], total=0))

        _patch_httpx(monkeypatch, handler)

        await fetch_workday_company.defer_async(
            company_id=company, board_token=token, provider_config=_PROVIDER_CONFIG,
        )
        await _drain()
        db_conn.rollback()

        cur = db_conn.cursor()
        cur.execute(
            sql.SQL(
                "SELECT COUNT(*) AS n FROM {0} "
                "JOIN job_freshness f ON f.source_id = {0}.source_id "
                "AND f.id = {0}.id "
                "WHERE company = %s AND (f.consecutive_misses > 0 "
                "OR status = 'CLOSED')"
            ).format(sql.Identifier("job_listings")),
            (company,),
        )
        assert cur.fetchone()["n"] == 0

        runs = _scrape_runs(db_conn, company)
        assert len(runs) == 1
        assert runs[0]["error_count"] == 1
        assert runs[0]["closed_jobs"] == 0
        assert runs[0]["jobs_seen"] == 0

    async def test_partial_scrape_trips_guard_and_skips_destructive_writes(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        """Apple-style truncation: the board returns 73% of what the DB holds.

        Per-ATS copy of the case pinned exhaustively in
        ``test_fetch_greenhouse_company.py::test_safety_guard_boundaries``.
        The guard logic is shared (``evaluate_safety_guard``) but it is
        *called* separately in each of the six leaf tasks, so a divergence
        in exactly one of them — someone "fixing" a flaky company by
        loosening its own call — would otherwise ship silently. One case
        per ATS is what makes that impossible.

        73-of-100 clears BOTH conditions of rule (b): 73 < 0.85*100 = 85,
        and the 27-job drop is over the 15-job floor. Under the old
        0.10-only guard this ran the full destructive phase.

        The returned ids deliberately do NOT overlap the seeded ones: if
        the guard fails to trip, all 100 seeded rows get their
        ``consecutive_misses`` incremented and the drift assertion below
        fails loudly rather than subtly.
        """
        company = "partialwd"
        token = "partialwd"
        _seed_company(db_conn, company, token)

        for i in range(100):
            _seed_job(db_conn, f"JR-SEED-{i}", company)

        postings = [_make_raw_workday_posting(f"JR-FRESH-{i}") for i in range(73)]
        # Workday paginates; hand the whole truncated page over once and
        # then return an empty page so the client's exit condition fires
        # regardless of how it advances its offset.
        pages = {"served": False}

        def handler(request: httpx.Request) -> httpx.Response:
            if pages["served"]:
                return httpx.Response(200, json=_make_workday_response([], total=73))
            pages["served"] = True
            return httpx.Response(200, json=_make_workday_response(postings, total=73))

        _patch_httpx(monkeypatch, handler)
        defer_mock, _ = _patch_normalize_defer(monkeypatch)

        await fetch_workday_company.defer_async(
            company_id=company, board_token=token, provider_config=_PROVIDER_CONFIG,
        )
        await _drain()
        db_conn.rollback()

        cur = db_conn.cursor()
        cur.execute(
            sql.SQL(
                "SELECT COUNT(*) AS n FROM {} j "
                "JOIN {} f ON f.source_id = j.source_id AND f.id = j.id "
                "WHERE j.company = %s "
                "AND (f.consecutive_misses > 0 OR j.status = 'CLOSED')"
            ).format(sql.Identifier("job_listings"), sql.Identifier("job_freshness")),
            (company,),
        )
        assert cur.fetchone()["n"] == 0, (
            "a truncated scrape advanced the consecutive-misses lifecycle — "
            "two of these in a row would mass-close the board"
        )

        runs = _scrape_runs(db_conn, company)
        assert len(runs) == 1
        assert runs[0]["jobs_seen"] == 73
        assert runs[0]["error_count"] == 1
        assert runs[0]["skipped_update"] is True
        assert runs[0]["closed_jobs"] == 0
        assert runs[0]["new_jobs"] == 0

        # The guard returns before new_ids is populated, so nothing is
        # deferred for location normalization either.
        assert defer_mock.await_count == 0

    async def test_read_at_the_page_cap_adds_jobs_but_closes_none(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        """A board at the cap hides the rest, so a missing job may be live.

        One page of 20 stands in for the 2,000 cap. The 40 seeded jobs are all
        missing and one miss from closing, and 20 seen against 40 open trips the
        partial_scrape guard. The second run has the real cap, so it does close
        them.
        """
        from api.services import workday_client

        monkeypatch.setattr(workday_client, "WORKDAY_MAX_PAGES", 1)
        company = "overthecap"
        _seed_company(db_conn, company, company)
        seeded = [f"JR-OLD-{i}" for i in range(40)]
        for job_id in seeded:
            _seed_job(db_conn, job_id, company, consecutive_misses=1)

        board = [_make_raw_workday_posting(f"JR-NEW-{i}") for i in range(20)]

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=_make_workday_response(board))

        _patch_httpx(monkeypatch, handler)
        _patch_normalize_defer(monkeypatch)

        async def run_once() -> dict:
            await fetch_workday_company.defer_async(
                company_id=company, board_token=company,
                provider_config=_PROVIDER_CONFIG,
            )
            await _drain()
            db_conn.rollback()
            return _scrape_runs(db_conn, company)[0]

        run = await run_once()

        assert (run["jobs_seen"], run["new_jobs"], run["closed_jobs"]) == (20, 20, 0)
        assert run["error_count"] == 0
        assert run["guard_reason"] is None
        for job_id in seeded:
            row = _job_row(db_conn, job_id)
            assert (row["status"], row["consecutive_misses"]) == ("OPEN", 1)

        # A full read of the same board. The guard is loosened so that this one
        # run shows the closes, instead of the several its auto-release takes.
        monkeypatch.setattr(workday_client, "WORKDAY_MAX_PAGES", 100)
        monkeypatch.setattr(
            "scripts.shared.incremental.SCRAPER_GUARD_MIN_RATIO", 0.1
        )
        run = await run_once()

        assert run["closed_jobs"] == 40
        assert _job_row(db_conn, seeded[0])["status"] == "CLOSED"

    async def test_nearly_empty_read_at_the_cap_still_trips_empty_scrape(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        """A board reporting 2,000 jobs counts as the cap, but 2 seen of 30 open
        is under the 10% empty_scrape floor, so the run writes nothing."""
        company = "emptycap"
        _seed_company(db_conn, company, company)
        seeded = [f"JR-OLD-{i}" for i in range(30)]
        for job_id in seeded:
            _seed_job(db_conn, job_id, company)

        board = [_make_raw_workday_posting(f"JR-NEW-{i}") for i in range(2)]

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=_make_workday_response(board, total=2000))

        _patch_httpx(monkeypatch, handler)
        _patch_normalize_defer(monkeypatch)

        await fetch_workday_company.defer_async(
            company_id=company, board_token=company, provider_config=_PROVIDER_CONFIG,
        )
        await _drain()
        db_conn.rollback()

        run = _scrape_runs(db_conn, company)[0]
        assert run["guard_reason"] == "empty_scrape"
        assert (run["new_jobs"], run["closed_jobs"]) == (0, 0)
        assert _job_row(db_conn, "JR-NEW-0") is None
        for job_id in seeded:
            row = _job_row(db_conn, job_id)
            assert (row["status"], row["consecutive_misses"]) == ("OPEN", 0)

    async def test_http_5xx_records_failed_run_and_raises(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        company = "expedia"
        token = "expedia"
        _seed_company(db_conn, company, token)

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503, json={"error": "down"})

        _patch_httpx(monkeypatch, handler)

        await fetch_workday_company.defer_async(
            company_id=company, board_token=token, provider_config=_PROVIDER_CONFIG,
        )
        await _drain()
        db_conn.rollback()

        runs = _scrape_runs(db_conn, company)
        assert len(runs) == 1
        assert runs[0]["error_count"] == 1
        assert runs[0]["jobs_seen"] == 0

        cur = db_conn.cursor()
        cur.execute(
            "SELECT status, attempts FROM procrastinate_jobs "
            "WHERE task_name = 'fetch_workday_company' "
            "ORDER BY id DESC LIMIT 1"
        )
        row = cur.fetchone()
        assert row is not None, "procrastinate_jobs row missing"
        assert row["attempts"] >= 1
        assert row["status"] in ("todo", "failed", "doing")

    async def test_http_429_records_failed_run_and_does_not_retry(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        """A 429 that survives the client's in-place retries fails the job
        for good — no Procrastinate re-run on top (that was the retry storm).
        """
        from api.services import workday_client

        async def no_sleep(_seconds: float) -> None:
            return None

        monkeypatch.setattr(workday_client.asyncio, "sleep", no_sleep)

        company = "expedia"
        token = "expedia"
        _seed_company(db_conn, company, token)

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(429, headers={"Retry-After": "1"})

        _patch_httpx(monkeypatch, handler)

        await fetch_workday_company.defer_async(
            company_id=company, board_token=token, provider_config=_PROVIDER_CONFIG,
        )
        await _drain()
        db_conn.rollback()

        runs = _scrape_runs(db_conn, company)
        assert len(runs) == 1
        assert runs[0]["error_count"] == 1

        cur = db_conn.cursor()
        cur.execute(
            "SELECT status, attempts FROM procrastinate_jobs "
            "WHERE task_name = 'fetch_workday_company' "
            "ORDER BY id DESC LIMIT 1"
        )
        row = cur.fetchone()
        assert row is not None, "procrastinate_jobs row missing"
        assert row["status"] == "failed"

    async def test_missing_provider_config_keys_records_failed_run(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        """A malformed `provider_config` (missing required keys) is
        data-driven, not a programmer error — it should record a failed
        run via the narrow except path (error_count=1) rather than
        bubble unhandled.
        """
        company = "blueorigin"
        token = "blueorigin"
        # Seed with a "valid" provider_config in the DB; the task will
        # be invoked with a corrupt one via defer_async kwargs.
        _seed_company(db_conn, company, token)

        # No httpx handler patched — should never be called.
        bad_config = {"base_url": "https://x.wd5.myworkdayjobs.com"}  # missing 2 keys

        await fetch_workday_company.defer_async(
            company_id=company, board_token=token, provider_config=bad_config,
        )
        await _drain()
        db_conn.rollback()

        runs = _scrape_runs(db_conn, company)
        assert len(runs) == 1
        assert runs[0]["error_count"] == 1
        assert runs[0]["jobs_seen"] == 0

    async def test_programmer_error_propagates(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        """AttributeError (and other programmer errors) must propagate
        rather than be swallowed by the narrow `except` block. Mirrors
        the same invariant in fetch_lever_company.
        """
        import api.tasks.fetch_workday_company as task_mod

        company = "turo"
        token = "turo"
        _seed_company(db_conn, company, token)

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json=_make_workday_response([_make_raw_workday_posting("JR-X")]),
            )

        _patch_httpx(monkeypatch, handler)

        def boom(*args, **kwargs):
            raise AttributeError("simulated programmer error")

        monkeypatch.setattr(task_mod, "transform_to_job_listings", boom)

        await fetch_workday_company.defer_async(
            company_id=company, board_token=token, provider_config=_PROVIDER_CONFIG,
        )
        await _drain()
        db_conn.rollback()

        runs = _scrape_runs(db_conn, company)
        assert len(runs) >= 1, "scrape_run finally block did not record"
        assert runs[0]["error_count"] == 0, (
            "AttributeError was caught by the narrow except (error_count=1); "
            "it should have propagated past the except block"
        )

    async def test_defers_normalize_for_new_ids_only(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        """Unit 6: after a successful scrape, normalize_location is deferred
        for the NEW ids only, with a per-id queueing_lock. Canonical edge
        coverage (AlreadyEnqueued, safety-guard) lives in
        test_fetch_greenhouse_company.py.
        """
        company = "normwd"
        token = "normwd"
        _seed_company(db_conn, company, token)

        _seed_job(db_conn, "JR-AAA", company)
        _seed_job(db_conn, "JR-BBB", company)

        def handler(request: httpx.Request) -> httpx.Response:
            jobs = [
                _make_raw_workday_posting("JR-AAA"),
                _make_raw_workday_posting("JR-BBB"),
                _make_raw_workday_posting("JR-DDD"),
            ]
            return httpx.Response(200, json=_make_workday_response(jobs))

        _patch_httpx(monkeypatch, handler)
        defer_mock, configure_calls = _patch_normalize_defer(monkeypatch)

        await fetch_workday_company.defer_async(
            company_id=company, board_token=token, provider_config=_PROVIDER_CONFIG,
        )
        await _drain()
        db_conn.rollback()

        deferred_ids = {
            c.kwargs["job_id"] for c in defer_mock.await_args_list
        }
        assert deferred_ids == {"JR-DDD"}
        assert defer_mock.await_count == 1
        assert configure_calls == [{"queueing_lock": "normalize:JR-DDD", "priority": 1}]

        runs = _scrape_runs(db_conn, company)
        assert len(runs) == 1
        assert runs[0]["new_jobs"] == 1
        assert runs[0]["error_count"] == 0


class _FakeBoard:
    """A Workday board: a list (POST) plus one page per job (GET)."""

    def __init__(self, texts: dict[str, str], pages: dict[str, list[str] | int]):
        self.texts = texts  # job id -> locationsText in the list
        self.pages = pages  # job id -> places on its page, or an error status
        self.pages_read: list[str] = []
        self.blocked = False  # the list claims a second page, and it is refused

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            if json.loads(request.content)["offset"] > 0:
                return _cloudflare_challenge()
            jobs = [
                {**_make_raw_workday_posting(job_id), "locationsText": text}
                for job_id, text in self.texts.items()
            ]
            total = len(jobs) + self.blocked
            return httpx.Response(200, json=_make_workday_response(jobs, total))
        job_id = request.url.path.rsplit("_", 1)[-1]
        self.pages_read.append(job_id)
        places = self.pages[job_id]
        if isinstance(places, int):
            return httpx.Response(places)
        return httpx.Response(200, json={"jobPostingInfo": {
            "location": places[0], "additionalLocations": places[1:],
        }})


class TestJobsInSeveralPlaces:
    """The list says "3 Locations"; the places are on the job's own page."""

    company = "salesforce"

    async def _run(self, db_conn, monkeypatch, board: _FakeBoard) -> list[str]:
        """One scrape of ``board``. Returns the job pages it read."""
        board.pages_read = []
        _patch_httpx(monkeypatch, board)
        _patch_normalize_defer(monkeypatch)
        await fetch_workday_company.defer_async(
            company_id=self.company, board_token=self.company,
            provider_config=_PROVIDER_CONFIG,
        )
        await _drain()
        db_conn.rollback()
        run = _scrape_runs(db_conn, self.company)[0]
        assert run["error_count"] == int(board.blocked)
        return board.pages_read

    async def test_a_new_job_is_read_once_and_keeps_its_places(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        _seed_company(db_conn, self.company, self.company)
        board = _FakeBoard(
            {"JR-ONE": "Chicago, IL", "JR-MANY": "3 Locations"},
            {"JR-MANY": ["Austin, TX", "New York, NY", "Remote - US"]},
        )

        assert await self._run(db_conn, monkeypatch, board) == ["JR-MANY"]
        assert _job_row(db_conn, "JR-ONE")["location"] == "Chicago, IL"
        many = _job_row(db_conn, "JR-MANY")
        assert many["location"] == "Austin, TX; New York, NY; Remote - US"
        assert _scrape_runs(db_conn, self.company)[0]["details_fetched"] == 1

        # Tagged since: the next run must not undo that, or pay for the page again.
        db_conn.cursor().execute(
            "UPDATE job_listings SET normalization_status = 'done' WHERE id = 'JR-MANY'"
        )
        db_conn.commit()
        assert await self._run(db_conn, monkeypatch, board) == []
        many = _job_row(db_conn, "JR-MANY")
        assert many["location"] == "Austin, TX; New York, NY; Remote - US"
        assert many["normalization_status"] == "done"
        assert _scrape_runs(db_conn, self.company)[0]["details_fetched"] == 0

    async def test_a_failed_read_keeps_the_job_and_is_tried_again(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        _seed_company(db_conn, self.company, self.company)
        board = _FakeBoard({"JR-MANY": "2 Locations"}, {"JR-MANY": 500})

        assert await self._run(db_conn, monkeypatch, board) == ["JR-MANY"]
        row = _job_row(db_conn, "JR-MANY")
        assert (row["status"], row["location"]) == ("OPEN", None)
        # What the tagger does with a job that has no location.
        db_conn.cursor().execute(
            "UPDATE job_listings SET normalization_status = 'failed' WHERE id = 'JR-MANY'"
        )
        db_conn.commit()

        board.pages["JR-MANY"] = ["Austin, TX", "Boston, MA"]
        assert await self._run(db_conn, monkeypatch, board) == ["JR-MANY"]
        row = _job_row(db_conn, "JR-MANY")
        assert row["location"] == "Austin, TX; Boston, MA"
        assert row["normalization_status"] is None  # queued for tagging again

    async def test_a_changed_count_is_read_again_and_keeps_the_old_place_until_then(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        _seed_company(db_conn, self.company, self.company)
        board = _FakeBoard({"JR-GROWS": "Austin, TX"}, {})
        assert await self._run(db_conn, monkeypatch, board) == []

        board.texts["JR-GROWS"] = "2 Locations"
        board.pages["JR-GROWS"] = 500
        assert await self._run(db_conn, monkeypatch, board) == ["JR-GROWS"]
        assert _job_row(db_conn, "JR-GROWS")["location"] == "Austin, TX"

        board.pages["JR-GROWS"] = ["Austin, TX", "Boston, MA"]
        assert await self._run(db_conn, monkeypatch, board) == ["JR-GROWS"]
        assert _job_row(db_conn, "JR-GROWS")["location"] == "Austin, TX; Boston, MA"

        board.texts["JR-GROWS"] = "3 Locations"
        board.pages["JR-GROWS"] = ["Austin, TX", "Boston, MA", "Miami, FL"]
        assert await self._run(db_conn, monkeypatch, board) == ["JR-GROWS"]
        assert (
            _job_row(db_conn, "JR-GROWS")["location"]
            == "Austin, TX; Boston, MA; Miami, FL"
        )
        assert await self._run(db_conn, monkeypatch, board) == []

    async def test_a_reopened_job_is_read_again_even_with_the_same_count(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        _seed_company(db_conn, self.company, self.company)
        reposted = {"JR-MOVED": "2 Locations", "JR-RETRY": "2 Locations"}
        board = _FakeBoard(
            {"JR-STAYS": "Chicago, IL", **reposted},
            {job_id: ["Austin, TX", "Boston, MA"] for job_id in reposted},
        )
        assert sorted(await self._run(db_conn, monkeypatch, board)) == sorted(reposted)

        board.texts = {"JR-STAYS": "Chicago, IL"}
        for _ in range(MISSED_RUN_THRESHOLD):
            assert await self._run(db_conn, monkeypatch, board) == []
        for job_id in reposted:
            row = _job_row(db_conn, job_id)
            assert (row["status"], row["location"]) == (
                "CLOSED", "Austin, TX; Boston, MA",
            )

        board.texts.update(reposted)
        board.pages = {"JR-MOVED": ["Reno, NV", "Rome"], "JR-RETRY": 500}
        assert sorted(await self._run(db_conn, monkeypatch, board)) == sorted(reposted)
        moved = _job_row(db_conn, "JR-MOVED")
        assert (moved["status"], moved["location"]) == ("OPEN", "Reno, NV; Rome")
        retry = _job_row(db_conn, "JR-RETRY")
        assert (retry["status"], retry["location"]) == ("OPEN", None)

        board.pages["JR-RETRY"] = ["Miami, FL", "Denver, CO"]
        assert await self._run(db_conn, monkeypatch, board) == ["JR-RETRY"]
        assert _job_row(db_conn, "JR-RETRY")["location"] == "Miami, FL; Denver, CO"
        assert await self._run(db_conn, monkeypatch, board) == []

    async def test_open_rows_from_before_the_reads_wait_until_they_are_marked(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        """Correcting stored rows is a separate, one-time decision."""
        _seed_company(db_conn, self.company, self.company)
        for job_id, status in (("JR-OLD", "OPEN"), ("JR-BACK", "CLOSED")):
            _seed_job(db_conn, job_id, self.company, status=status)
        db_conn.cursor().execute("UPDATE job_listings SET location = NULL")
        db_conn.commit()
        board = _FakeBoard(
            {"JR-OLD": "2 Locations", "JR-BACK": "2 Locations"},
            {"JR-OLD": ["Austin, TX", "Boston, MA"], "JR-BACK": ["Reno, NV", "Rome"]},
        )

        # A reopened job counts as new; the open one is left alone, run after run.
        assert await self._run(db_conn, monkeypatch, board) == ["JR-BACK"]
        assert await self._run(db_conn, monkeypatch, board) == []
        assert _job_row(db_conn, "JR-OLD")["location"] is None
        assert _job_row(db_conn, "JR-BACK")["location"] == "Reno, NV; Rome"

        # The one-time change: mark the row, and the next run reads it.
        db_conn.cursor().execute(
            "UPDATE job_listings SET details = details || "
            "'{\"locations_text\": \"unread\"}' WHERE id = 'JR-OLD'"
        )
        db_conn.commit()
        assert await self._run(db_conn, monkeypatch, board) == ["JR-OLD"]
        assert _job_row(db_conn, "JR-OLD")["location"] == "Austin, TX; Boston, MA"
        assert await self._run(db_conn, monkeypatch, board) == []

    async def test_a_blocked_run_keeps_stored_places_and_reads_no_job_page(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        _no_challenge_sleep(monkeypatch)
        _seed_company(db_conn, self.company, self.company)
        board = _FakeBoard(
            {"JR-MANY": "2 Locations"},
            {"JR-MANY": ["Austin, TX", "Boston, MA"], "JR-NEW": ["Reno, NV", "Rome"]},
        )
        assert await self._run(db_conn, monkeypatch, board) == ["JR-MANY"]

        board.texts["JR-NEW"] = "2 Locations"
        board.blocked = True
        assert await self._run(db_conn, monkeypatch, board) == []
        assert _job_row(db_conn, "JR-MANY")["location"] == "Austin, TX; Boston, MA"
        assert _job_row(db_conn, "JR-NEW")["location"] is None

        # The next full read asks for the place the blocked one had to leave out.
        board.blocked = False
        assert await self._run(db_conn, monkeypatch, board) == ["JR-NEW"]
        assert _job_row(db_conn, "JR-NEW")["location"] == "Reno, NV; Rome"


@pytest.mark.asyncio
async def test_record_scrape_run_fallback_runs_on_primary_failure(
    procrastinate_open, db_conn, monkeypatch
):
    """Cover the defensive fallback path that opens a fresh psycopg2
    connection when the primary `record_scrape_run` raises (e.g. the
    primary transaction was poisoned by a prior failure on the same
    connection). Mirrors test_fetch_lever_company's verbatim test.
    """
    import psycopg2 as _psycopg2

    import api.tasks.fetch_workday_company as task_mod

    company = "workdayfallbackco"
    token = "workdayfallbackco"
    _seed_company(db_conn, company, token)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=_make_workday_response([_make_raw_workday_posting("JR-FB")]),
        )

    _patch_httpx(monkeypatch, handler)

    # Count get_connection calls so we can prove the fallback actually
    # opened a second connection.
    real_get_connection = task_mod.db.get_connection
    get_conn_calls = {"n": 0}

    def counting_get_connection(database_url, **kwargs):
        get_conn_calls["n"] += 1
        return real_get_connection(database_url, **kwargs)

    monkeypatch.setattr(task_mod.db, "get_connection", counting_get_connection)

    # First call to record_scrape_run raises; second succeeds.
    real_record_scrape_run = task_mod.db.record_scrape_run
    record_calls = {"n": 0}

    def flaky_record_scrape_run(conn, run_record):
        record_calls["n"] += 1
        if record_calls["n"] == 1:
            raise _psycopg2.OperationalError("primary conn poisoned")
        return real_record_scrape_run(conn, run_record)

    monkeypatch.setattr(task_mod.db, "record_scrape_run", flaky_record_scrape_run)

    await fetch_workday_company.defer_async(
        company_id=company, board_token=token, provider_config=_PROVIDER_CONFIG,
    )
    await _drain()
    db_conn.rollback()

    runs = _scrape_runs(db_conn, company)
    assert len(runs) == 1, (
        f"expected exactly 1 scrape_runs row from fallback; got {len(runs)} "
        f"(record_calls={record_calls['n']}, get_conn_calls={get_conn_calls['n']})"
    )
    assert record_calls["n"] == 2
    assert get_conn_calls["n"] >= 2


async def test_task_timeout_records_failed_run(
    procrastinate_open, db_conn, monkeypatch
):
    """A task that hangs past `_TASK_TIMEOUT_S` raises asyncio.TimeoutError
    inside the handler and is recorded with error_count=1.

    We monkeypatch the constant to 1.0s and patch httpx to sleep 5s. With
    the wait_for in place, the timeout fires after ~1s and the finally
    block still records a scrape_runs row — proving the cancellation
    propagates through the outer try/finally cleanly. Without the
    wait_for, the inner await would block for the full 5s sleep and the
    task would record a *successful* run (jobs_seen=0), which is the
    exact silent-hang failure class this PR exists to prevent.
    """
    import api.tasks.fetch_workday_company as task_mod

    monkeypatch.setattr(task_mod, "_TASK_TIMEOUT_S", 1.0)

    company = "workdaytimeoutco"
    token = "workdaytimeoutco"
    _seed_company(db_conn, company, token)

    async def slow_handler(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5.0)  # > _TASK_TIMEOUT_S → wait_for fires
        return httpx.Response(200, json=_make_workday_response([]))

    _patch_httpx(monkeypatch, slow_handler)

    await fetch_workday_company.defer_async(
        company_id=company, board_token=token, provider_config=_PROVIDER_CONFIG,
    )
    # Drain with a generous timeout — the task itself caps at 1s.
    await _drain(timeout=10.0)
    db_conn.rollback()

    runs = _scrape_runs(db_conn, company)
    assert len(runs) == 1, "timed-out task must still record a scrape_runs row"
    assert runs[0]["error_count"] == 1
    assert runs[0]["jobs_seen"] == 0
    # Not re-run: each re-run is a full re-scrape; the next tick retries.
    assert _latest_job_status(db_conn) == "failed"


def test_task_timeout_leaves_room_for_the_biggest_tenants():
    """The biggest tenants already took 111-120s against the old 120s cap."""
    import api.tasks.fetch_workday_company as task_mod

    assert task_mod._TASK_TIMEOUT_S == 600.0


def test_retry_strategy_skips_rate_limit_but_keeps_other_retries():
    from types import SimpleNamespace

    from api.services.workday_client import WorkdayBlockedError, WorkdayRateLimitedError
    from api.tasks.fetch_workday_company import _NoRetryOnRateLimit

    strategy = _NoRetryOnRateLimit(max_attempts=5, exponential_wait=2)
    job = SimpleNamespace(attempts=0)
    assert strategy.get_retry_decision(
        exception=WorkdayRateLimitedError("429"), job=job
    ) is None
    # A Cloudflare challenge is never re-run either: same IP, same challenge.
    assert strategy.get_retry_decision(
        exception=WorkdayBlockedError("Cloudflare challenge"), job=job
    ) is None
    # Nor a timeout: the next fan-out tick is the retry.
    assert strategy.get_retry_decision(
        exception=asyncio.TimeoutError(), job=job
    ) is None
    assert strategy.get_retry_decision(
        exception=httpx.ConnectError("boom"), job=job
    ) is not None


# ---------------------------------------------------------------------------
# Cloudflare challenge, end to end
# ---------------------------------------------------------------------------

def _latest_job_status(db_conn) -> str:
    cur = db_conn.cursor()
    cur.execute(
        "SELECT status FROM procrastinate_jobs "
        "WHERE task_name = 'fetch_workday_company' "
        "ORDER BY id DESC LIMIT 1"
    )
    row = cur.fetchone()
    assert row is not None, "procrastinate_jobs row missing"
    return row["status"]


def _cloudflare_challenge() -> httpx.Response:
    return httpx.Response(
        429, headers={"cf-mitigated": "challenge"}, text="Just a moment...",
    )


def _no_challenge_sleep(monkeypatch) -> None:
    """The client sleeps 5-20s between challenge retries; not in tests."""
    from api.services import workday_client

    async def no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(workday_client.asyncio, "sleep", no_sleep)


async def test_persistent_cloudflare_challenge_fails_and_is_not_rerun(
    procrastinate_open, db_conn, monkeypatch
):
    from api.services import workday_client

    _no_challenge_sleep(monkeypatch)
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return _cloudflare_challenge()

    _patch_httpx(monkeypatch, handler)
    company = "nvidia"
    _seed_company(db_conn, company, company)

    await fetch_workday_company.defer_async(
        company_id=company, board_token=company, provider_config=_PROVIDER_CONFIG,
    )
    await _drain()
    db_conn.rollback()

    # Page 1's in-place tries, and no Procrastinate re-run on top.
    assert calls["n"] == workday_client.WORKDAY_CHALLENGE_FIRST_PAGE_ATTEMPTS
    runs = _scrape_runs(db_conn, company)
    assert len(runs) == 1
    assert runs[0]["error_count"] == 1
    assert _stored_ids(db_conn) == set()
    assert _latest_job_status(db_conn) == "failed"


def _stored_ids(db_conn) -> set[str]:
    cur = db_conn.cursor()
    cur.execute("SELECT id FROM job_listings")
    return {row["id"] for row in cur.fetchall()}


async def _run_blocked_on_page_3(db_conn, monkeypatch, company: str) -> list[int]:
    """One tick of a 5-page board whose page 3 is always refused.

    Checks what every such run must leave behind, whatever it stored: one failed
    run that saw 0 jobs, and no re-run. Returns the pages asked for, in order.
    """
    _no_challenge_sleep(monkeypatch)
    asked: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        offset = json.loads(request.content)["offset"]
        asked.append(offset // 20 + 1)
        if asked[-1] == 3:
            return _cloudflare_challenge()
        jobs = [_make_raw_workday_posting(f"JR-{offset + i}") for i in range(20)]
        return httpx.Response(200, json=_make_workday_response(jobs, total=100))

    _patch_httpx(monkeypatch, handler)
    await fetch_workday_company.defer_async(
        company_id=company, board_token=company, provider_config=_PROVIDER_CONFIG,
    )
    await _drain()
    db_conn.rollback()

    runs = _scrape_runs(db_conn, company)
    assert len(runs) == 1
    expected = {
        "error_count": 1, "jobs_seen": 0, "new_jobs": 0, "closed_jobs": 0,
        "details_fetched": 0, "skipped_update": False, "guard_reason": None,
    }
    assert {key: runs[0][key] for key in expected} == expected
    # "todo" here would mean Procrastinate is about to read the board again.
    assert _latest_job_status(db_conn) == "failed"
    return asked


async def test_challenge_on_a_later_page_stores_the_pages_before_it(
    procrastinate_open, db_conn, monkeypatch
):
    """Adds and refreshes, never closes. A full read of 40 jobs against 62 open
    ones would trip the partial_scrape guard, so this also shows it is skipped."""
    company = "nvidia"
    _seed_company(db_conn, company, company)
    unread = {f"JR-OLD-{i}" for i in range(61)}
    for job_id in unread:
        _seed_job(db_conn, job_id, company, consecutive_misses=MISSED_RUN_THRESHOLD)
    _seed_job(db_conn, "JR-1", company, consecutive_misses=1)
    _seed_job(db_conn, "JR-2", company, status="CLOSED")

    asked = await _run_blocked_on_page_3(db_conn, monkeypatch, company)

    assert asked == [1, 2, 3, 3, 3], "nothing is asked for after the last refusal"
    assert _stored_ids(db_conn) == unread | {f"JR-{i}" for i in range(40)}
    for job_id in ("JR-0", "JR-1", "JR-2"):  # new, missed once, closed
        row = _job_row(db_conn, job_id)
        assert (row["status"], row["consecutive_misses"]) == ("OPEN", 0)
    for job_id in unread:
        row = _job_row(db_conn, job_id)
        assert (row["status"], row["consecutive_misses"]) == (
            "OPEN", MISSED_RUN_THRESHOLD,
        )


def _health_watch_sql(check: str) -> str:
    """The query the daily health watch runs for ``check``, from its skill file."""
    text = _HEALTH_WATCH_SKILL.read_text()
    section = text.split(f"**Check {check} ", 1)[1]
    return section.split("```sql\n", 1)[1].split("```", 1)[0]


async def test_a_blocked_run_that_stored_jobs_still_counts_as_failed(
    procrastinate_open, db_conn, monkeypatch
):
    """The guard's release count and the daily health watch must see a failure,
    not a healthy read of 40 jobs."""
    import api.tasks.fetch_workday_company as task_mod

    company = "nvidia"
    _seed_company(db_conn, company, company)
    cur = db_conn.cursor()
    # Past the health watch's warm-up time for new companies.
    cur.execute("UPDATE companies SET created_at = now() - interval '1 day'")
    db_conn.commit()

    await _run_blocked_on_page_3(db_conn, monkeypatch, company)

    assert len(_stored_ids(db_conn)) == 40
    assert task_mod.db._is_failed_fetch(_scrape_runs(db_conn, company)[0])
    for check in ("A1", "A2"):  # stale, and nothing but zeros
        cur.execute(_health_watch_sql(check))
        assert [row["company"] for row in cur.fetchall()] == [company], check
    cur.execute(_health_watch_sql("D"))  # share of companies read in 24 hours
    assert dict(cur.fetchone()) == {"enabled": 1, "scraped_ok_24h": 0}


def _database_error(conn, jobs):
    conn.cursor().execute("SELECT 1/0")  # leaves the transaction aborted


def _lost_connection(conn, jobs):
    conn.close()
    raise psycopg2.OperationalError("server closed the connection unexpectedly")


def _bug(conn, jobs):
    raise TypeError("not a database error")


@pytest.mark.parametrize("failure", [_database_error, _lost_connection, _bug])
async def test_a_blocked_run_that_cannot_store_still_ends_as_blocked(
    procrastinate_open, db_conn, monkeypatch, failure
):
    """Any other error would make Procrastinate read the whole board again, up
    to five times, through a proxy that is paid by the byte."""
    import api.tasks.fetch_workday_company as task_mod

    company = "nvidia"
    _seed_company(db_conn, company, company)
    monkeypatch.setattr(task_mod.db, "upsert_jobs_batch", failure)

    asked = await _run_blocked_on_page_3(db_conn, monkeypatch, company)

    assert asked == [1, 2, 3, 3, 3], "the board is not asked again"
    assert _stored_ids(db_conn) == set()


async def test_challenge_that_clears_on_retry_completes_the_run(
    procrastinate_open, db_conn, monkeypatch
):
    """Page 3 of 5 challenged once, then 200: the run finishes like a clean
    one, so every job is upserted and the old one gets its miss."""
    _no_challenge_sleep(monkeypatch)
    company = "nvidia"
    _seed_company(db_conn, company, company)
    _seed_job(db_conn, "JR-OLD", company, consecutive_misses=0)
    challenged = {"done": False}

    def handler(request: httpx.Request) -> httpx.Response:
        offset = json.loads(request.content)["offset"]
        if offset == 40 and not challenged["done"]:
            challenged["done"] = True
            return _cloudflare_challenge()
        jobs = [_make_raw_workday_posting(f"JR-{offset + i}") for i in range(20)]
        return httpx.Response(200, json=_make_workday_response(jobs, total=100))

    _patch_httpx(monkeypatch, handler)

    await fetch_workday_company.defer_async(
        company_id=company, board_token=company, provider_config=_PROVIDER_CONFIG,
    )
    await _drain()
    db_conn.rollback()

    assert challenged["done"]
    runs = _scrape_runs(db_conn, company)
    assert len(runs) == 1
    assert runs[0]["error_count"] == 0
    assert runs[0]["jobs_seen"] == 100
    assert _job_row(db_conn, "JR-40") is not None, "the retried page is upserted"
    assert _job_row(db_conn, "JR-OLD")["consecutive_misses"] == 1
