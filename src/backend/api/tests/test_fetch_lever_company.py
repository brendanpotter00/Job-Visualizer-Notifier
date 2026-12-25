"""Integration tests: fetch_lever_company Procrastinate task.

Tests run against a real per-worker Postgres schema (see conftest.db_conn)
with httpx replaced by a MockTransport. The Procrastinate worker is run
in a one-shot drain mode so each test deterministically reaches a
terminal state.
"""

from __future__ import annotations

import asyncio
import json
import os

import httpx
import pytest
import pytest_asyncio
from psycopg2 import sql

from api.tasks import procrastinate_app as task_module_pkg  # noqa: F401
from api.tasks.lever_board import fetch_lever_company
from api.tasks.procrastinate_app import (
    ensure_schema_async,
    procrastinate_app,
)
from scripts.shared.constants import SourceId


pytestmark = pytest.mark.asyncio


def _seed_company(conn, company_id: str, board_token: str) -> None:
    cur = conn.cursor()
    cur.execute(
        sql.SQL(
            "INSERT INTO {} (id, display_name, ats, board_token, enabled) "
            "VALUES (%s, %s, %s, %s, %s)"
        ).format(sql.Identifier("companies")),
        (company_id, company_id.title(), "lever", board_token, True),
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
            job_id, "T", company, "L", "https://x", SourceId.LEVER,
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
            (consecutive_misses, SourceId.LEVER, job_id),
        )
        conn.commit()


def _job_row(conn, job_id: str, source_id: str = SourceId.LEVER) -> dict | None:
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


def _make_raw_job(raw_id: str, title: str = "Engineer") -> dict:
    return {
        "id": raw_id,
        "text": title,
        "hostedUrl": f"https://jobs.lever.co/example/{raw_id}",
        "categories": {
            "commitment": "Full-time",
            "department": "Eng",
            "location": "Remote",
            "team": "Platform",
        },
        "createdAt": 1735689600000,  # 2025-01-01T00:00:00Z
        "tags": ["python"],
        "workplaceType": "remote",
        "description": "<p>desc</p>",
        "descriptionPlain": "desc",
    }


def _patch_httpx(monkeypatch, handler) -> None:
    """Patch the task module's httpx.AsyncClient so it returns a
    MockTransport-backed client."""
    import api.tasks.job_board as task_mod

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

    import api.tasks.job_board as task_mod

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
            # Procrastinate's tables are installed in the per-test schema
            # (see test_procrastinate_bootstrap.py:14-18 — PGOPTIONS pins
            # search_path BEFORE open_async, so apply_schema_async() lands
            # CREATE TABLE in test_<hex>, NOT in public). The module-scoped
            # db_conn keeps that schema alive for every test in this file,
            # so leftover fan-out defers from earlier tests in the module
            # persist across cases. _drain()
            # would otherwise pick those leftovers up and contend with the
            # composite PK on job_listings (silent ON CONFLICT clobber on
            # (source_id, id)). Wipe both lever task rows so each
            # test sees a clean queue.
            # Mirrors the IN-clause pattern from test_jobs_qa_router.py:31-34.
            # Do NOT schema-qualify as `public.procrastinate_jobs` — the
            # table lives in the per-test schema, resolved via the
            # PGOPTIONS search_path set above.
            cur = db_conn.cursor()
            cur.execute(
                "DELETE FROM procrastinate_jobs "
                "WHERE task_name IN "
                "('fetch_lever_company', 'enqueue_lever_fan_out')"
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
    # Suspend the periodic registry while the test's worker is running.
    # Procrastinate's Worker unconditionally spins up a `periodic_deferrer`
    # side-coroutine; on a freshly-opened App, that deferrer backfills any
    # cron tick within the last 10 minutes (MAX_DELAY=600s in procrastinate
    # 2.15.1). For an `*/30 * * * *` periodic that means: if the test runs
    # within 10 minutes of :00 or :30 (i.e. roughly 1/3 of the clock), the
    # deferrer fires `enqueue_lever_fan_out`, the worker drains it, and the
    # fan-out defers a `fetch_lever_company` task for the test's seeded
    # company alongside the test's own deferred task. Both run, and the
    # missing-job `consecutive_misses` lifecycle gets incremented twice —
    # `assert c_row["consecutive_misses"] == 1` flakes to `2 == 1`.
    #
    # We disable the periodics by emptying the registry for the duration of
    # the drain. Tests that need fan-out semantics call the periodic task
    # directly via `await enqueue_lever_fan_out(timestamp=...)` and don't
    # rely on the deferrer.
    saved_periodics = procrastinate_app.periodic_registry.periodic_tasks
    procrastinate_app.periodic_registry.periodic_tasks = {}
    try:
        worker_task = asyncio.create_task(
            procrastinate_app.run_worker_async(
                queues=["lever_fetch"],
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


class TestFetchLeverCompany:
    async def test_happy_path_inserts_new_marks_missing(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        company = "notion"
        token = "notion"
        _seed_company(db_conn, company, token)

        # Note: PLAN.md required case says "3 raw jobs -> 3 upserted, scrape_run
        # recorded with error_count=0". We seed 3 existing jobs so we can also
        # verify the consecutive_misses lifecycle in a single test (one job
        # disappears -> miss=1) — mirrors the Greenhouse happy-path coverage.
        existing_a = "uuid-aaa"
        existing_b = "uuid-bbb"
        existing_c = "uuid-ccc"
        _seed_job(db_conn, existing_a, company)
        _seed_job(db_conn, existing_b, company)
        _seed_job(db_conn, existing_c, company)

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json=[
                    _make_raw_job("uuid-aaa"),
                    _make_raw_job("uuid-bbb"),
                    _make_raw_job("uuid-ddd"),
                ],
            )

        _patch_httpx(monkeypatch, handler)

        await fetch_lever_company.defer_async(
            company_id=company, board_token=token,
        )
        await _drain()
        db_conn.rollback()

        new_row = _job_row(db_conn, "uuid-ddd")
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


    async def test_partial_scrape_trips_guard_and_skips_destructive_writes(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        """Apple-style truncation: the board returns 73% of what the DB holds.

        Per-ATS copy of the case pinned exhaustively in
        ``test_fetch_greenhouse_company.py::test_safety_guard_boundaries``.
        This board shares ``job_board.py`` with three others; the case pins
        that it really goes through the guard there.

        73-of-100 clears BOTH conditions of rule (b): 73 < 0.85*100 = 85,
        and the 27-job drop is over the 15-job floor. Under the old
        0.10-only guard this ran the full destructive phase.

        The returned ids deliberately do NOT overlap the seeded ones: if
        the guard fails to trip, all 100 seeded rows get their
        ``consecutive_misses`` incremented and the drift assertion below
        fails loudly rather than subtly.
        """
        company = "partiallever"
        token = "partiallever"
        _seed_company(db_conn, company, token)

        for i in range(100):
            _seed_job(db_conn, f"uuid-{i}", company)

        raw_jobs = [_make_raw_job(f"fresh-{i}") for i in range(73)]

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=raw_jobs)

        _patch_httpx(monkeypatch, handler)
        defer_mock, _ = _patch_normalize_defer(monkeypatch)

        await fetch_lever_company.defer_async(
            company_id=company, board_token=token,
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


    async def test_programmer_error_propagates(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        """A programmer error must reach Procrastinate instead of being
        swallowed by the narrow ``except``, and the run is still recorded.
        """
        import api.tasks.lever_board as board_mod

        company = "anthropic"
        token = "anthropic"
        _seed_company(db_conn, company, token)

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=[_make_raw_job("uuid-x")])

        _patch_httpx(monkeypatch, handler)

        def boom(*args, **kwargs):
            raise AttributeError("simulated programmer error")

        monkeypatch.setattr(board_mod, "LEVER", board_mod.LEVER._replace(transform=boom))

        await fetch_lever_company.defer_async(
            company_id=company, board_token=token,
        )
        await _drain()
        db_conn.rollback()

        # Procrastinate sees the AttributeError as a task failure and either
        # retries or marks failed depending on RetryStrategy. The important
        # invariant is that the narrow except block did NOT swallow it: when
        # caught, the run row would have error_count=1 from the except-branch
        # assignment. Since AttributeError propagates past the narrow except,
        # error_count stays at its initial value 0 in the recorded row.
        runs = _scrape_runs(db_conn, company)
        assert len(runs) >= 1, "scrape_run finally block did not record"
        assert runs[0]["error_count"] == 0, (
            "AttributeError was caught by the narrow except (error_count=1); "
            "it should have propagated past the except block"
        )

        cur = db_conn.cursor()
        cur.execute(
            "SELECT status, attempts FROM procrastinate_jobs "
            "WHERE task_name = 'fetch_lever_company' "
            "ORDER BY id DESC LIMIT 1"
        )
        row = cur.fetchone()
        assert row is not None, "procrastinate_jobs row missing"
        # Procrastinate observed the unhandled exception and bumped attempts.
        assert row["attempts"] >= 1
