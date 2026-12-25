"""Integration tests: fetch_gem_company Procrastinate task.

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
from api.tasks.gem_board import fetch_gem_company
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
        (company_id, company_id.title(), "gem", board_token, True),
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
            job_id, "T", company, "L", "https://x", SourceId.GEM,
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
            (consecutive_misses, SourceId.GEM, job_id),
        )
        conn.commit()


def _job_row(conn, job_id: str, source_id: str = SourceId.GEM) -> dict | None:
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
        "title": title,
        "absolute_url": f"https://jobs.gem.com/example/{raw_id}",
        "content": "<p>desc</p>",
        "content_plain": "desc",
        "created_at": "2025-01-01T00:00:00Z",
        "updated_at": "2025-01-01T00:00:00Z",
        "first_published_at": "2025-01-01T00:00:00Z",
        "employment_type": "full_time",
        "location_type": "remote",
        "location": {"name": "San Francisco"},
        "departments": [{"id": "d1", "name": "Engineering"}],
        "offices": [{"id": "o1", "name": "San Francisco"}],
        "internal_job_id": f"INT-{raw_id}",
        "requisition_id": f"REQ-{raw_id}",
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
            # (see test_procrastinate_bootstrap.py — PGOPTIONS pins
            # search_path BEFORE open_async). Wipe any leftover Gem task
            # rows so each test sees a clean queue (mirrors the Ashby
            # test's cleanup of fan-out + per-company rows).
            cur = db_conn.cursor()
            cur.execute(
                "DELETE FROM procrastinate_jobs "
                "WHERE task_name IN "
                "('fetch_gem_company', 'enqueue_gem_fan_out')"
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
    # deferrer fires `enqueue_gem_fan_out`, the worker drains it, and the
    # fan-out defers a `fetch_gem_company` task for the test's seeded
    # company alongside the test's own deferred task. Both run, and the
    # missing-job `consecutive_misses` lifecycle gets incremented twice —
    # `assert c_row["consecutive_misses"] == 1` flakes to `2 == 1`.
    #
    # We disable the periodics by emptying the registry for the duration of
    # the drain. Tests that need fan-out semantics call the periodic task
    # directly via `await enqueue_gem_fan_out(timestamp=...)` and don't
    # rely on the deferrer.
    saved_periodics = procrastinate_app.periodic_registry.periodic_tasks
    procrastinate_app.periodic_registry.periodic_tasks = {}
    try:
        worker_task = asyncio.create_task(
            procrastinate_app.run_worker_async(
                queues=["gem_fetch"],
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


class TestFetchGemCompany:
    async def test_happy_path_inserts_new_marks_missing(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        company = "retool"
        token = "retool"
        _seed_company(db_conn, company, token)

        # 3 existing jobs; API returns 2 of them + 1 new -> third becomes
        # missing (consecutive_misses=1). Mirrors the Ashby happy-path
        # coverage.
        existing_a = "gem-aaa"
        existing_b = "gem-bbb"
        existing_c = "gem-ccc"
        _seed_job(db_conn, existing_a, company)
        _seed_job(db_conn, existing_b, company)
        _seed_job(db_conn, existing_c, company)

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json=[
                    _make_raw_job("gem-aaa"),
                    _make_raw_job("gem-bbb"),
                    _make_raw_job("gem-ddd"),
                ],
            )

        _patch_httpx(monkeypatch, handler)

        await fetch_gem_company.defer_async(
            company_id=company, board_token=token,
        )
        await _drain()
        db_conn.rollback()

        new_row = _job_row(db_conn, "gem-ddd")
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
