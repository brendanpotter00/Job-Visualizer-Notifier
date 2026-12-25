"""Integration tests: fetch_eightfold_company Procrastinate task.

Mirrors test_fetch_ashby_company.py in shape, plus adds Eightfold-specific
SSRF / provider_config validation cases. Tests run against a real
per-worker Postgres schema (see conftest.db_conn) with httpx replaced by
a MockTransport. The Procrastinate worker is run in a one-shot drain
mode so each test deterministically reaches a terminal state.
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
from api.tasks.fetch_eightfold_company import fetch_eightfold_company
from api.tasks.procrastinate_app import (
    ensure_schema_async,
    procrastinate_app,
)
from scripts.shared.constants import SourceId


pytestmark = pytest.mark.asyncio


NETFLIX_PROVIDER_CONFIG = {
    "tenant_host": "explore.jobs.netflix.net",
    "domain": "netflix.com",
}


def _seed_company(
    conn,
    company_id: str,
    *,
    ats: str = "eightfold",
    provider_config: dict | None = None,
) -> None:
    cur = conn.cursor()
    blob = json.dumps(provider_config or NETFLIX_PROVIDER_CONFIG)
    cur.execute(
        sql.SQL(
            "INSERT INTO {} (id, display_name, ats, board_token, enabled, "
            "provider_config) "
            "VALUES (%s, %s, %s, %s, %s, CAST(%s AS JSONB))"
        ).format(sql.Identifier("companies")),
        (company_id, company_id.title(), ats, company_id, True, blob),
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
            job_id, "T", company, "L", "https://x", SourceId.EIGHTFOLD,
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
            (consecutive_misses, SourceId.EIGHTFOLD, job_id),
        )
        conn.commit()


def _job_row(conn, job_id: str, source_id: str = SourceId.EIGHTFOLD) -> dict | None:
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


def _make_raw_position(raw_id: int, *, name: str = "Engineer") -> dict:
    return {
        "id": raw_id,
        "ats_job_id": f"req-{raw_id}",
        "display_job_id": f"R{raw_id:04d}",
        "name": name,
        "canonicalPositionUrl": f"https://explore.jobs.netflix.net/jobs/{raw_id}",
        "location": "Los Gatos,California,United States",
        "locations": ["Los Gatos,California,United States"],
        "department": "Engineering",
        "team": "Platform",
        "is_remote_eligible": False,
        "show_remote_eligibility": False,
        "t_create": 1_700_000_000,
        "isPrivate": False,
    }


def _patch_httpx(monkeypatch, handler) -> None:
    """Patch the task module's httpx.AsyncClient to use a MockTransport."""
    import api.tasks.fetch_eightfold_company as task_mod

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

    import api.tasks.fetch_eightfold_company as task_mod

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
            # Wipe leftover task rows for our names so each test sees a
            # clean queue — mirrors the Ashby test fixture comment about
            # cross-file leftovers and ON CONFLICT clobbers on
            # (source_id, id).
            cur = db_conn.cursor()
            cur.execute(
                "DELETE FROM procrastinate_jobs "
                "WHERE task_name IN "
                "('fetch_eightfold_company', 'enqueue_eightfold_fan_out')"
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
    # Suspend periodics to avoid cross-task contention — see the long
    # comment in test_fetch_ashby_company.py for the rationale.
    saved_periodics = procrastinate_app.periodic_registry.periodic_tasks
    procrastinate_app.periodic_registry.periodic_tasks = {}
    try:
        worker_task = asyncio.create_task(
            procrastinate_app.run_worker_async(
                queues=["eightfold_fetch"],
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


class TestProviderConfigValidation:
    """L3 SSRF defense: provider_config is re-validated at task entry."""

    async def test_missing_tenant_host_raises_without_http(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        called = {"hits": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            called["hits"] += 1
            return httpx.Response(200, json={"count": 0, "positions": []})

        _patch_httpx(monkeypatch, handler)

        company = "broken1"
        _seed_company(db_conn, company)

        await fetch_eightfold_company.defer_async(
            company_id=company,
            board_token=company,
            provider_config={"domain": "netflix.com"},  # tenant_host missing
        )
        await _drain()
        db_conn.rollback()

        # The task raised early — no HTTP, but ValueError was caught by the
        # narrow except (it's in the {httpx, ValueError, psycopg2} tuple),
        # OR raised before reaching the except. Either way, no upstream call.
        assert called["hits"] == 0

    async def test_off_allowlist_tenant_host_raises_without_http(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        called = {"hits": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            called["hits"] += 1
            return httpx.Response(200, json={"count": 0, "positions": []})

        _patch_httpx(monkeypatch, handler)

        company = "broken2"
        _seed_company(
            db_conn, company,
            provider_config={
                "tenant_host": "evil.com",
                "domain": "netflix.com",
            },
        )

        await fetch_eightfold_company.defer_async(
            company_id=company,
            board_token=company,
            provider_config={
                "tenant_host": "evil.com",
                "domain": "netflix.com",
            },
        )
        await _drain()
        db_conn.rollback()

        assert called["hits"] == 0


class TestFetchEightfoldCompany:
    async def test_happy_path_inserts_new_marks_missing(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        company = "netflix"
        _seed_company(db_conn, company)

        existing_a = "111"
        existing_b = "222"
        existing_c = "333"
        _seed_job(db_conn, existing_a, company)
        _seed_job(db_conn, existing_b, company)
        _seed_job(db_conn, existing_c, company)

        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.host == "explore.jobs.netflix.net"
            assert request.url.path == "/api/apply/v2/jobs"
            return httpx.Response(
                200,
                json={
                    "count": 3,
                    "positions": [
                        _make_raw_position(111),
                        _make_raw_position(222),
                        _make_raw_position(444),  # new
                    ],
                },
            )

        _patch_httpx(monkeypatch, handler)

        await fetch_eightfold_company.defer_async(
            company_id=company,
            board_token=company,
            provider_config=NETFLIX_PROVIDER_CONFIG,
        )
        await _drain()
        db_conn.rollback()

        new_row = _job_row(db_conn, "444")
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
        company = "netflix"
        _seed_company(db_conn, company)

        keeper = "k1"
        ghost = "g1"
        _seed_job(db_conn, keeper, company)
        _seed_job(db_conn, ghost, company, consecutive_misses=1)

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={"count": 1, "positions": [
                    {**_make_raw_position(0), "id": "k1"}
                ]},
            )

        _patch_httpx(monkeypatch, handler)

        await fetch_eightfold_company.defer_async(
            company_id=company,
            board_token=company,
            provider_config=NETFLIX_PROVIDER_CONFIG,
        )
        await _drain()
        db_conn.rollback()

        ghost_row = _job_row(db_conn, ghost)
        assert ghost_row["consecutive_misses"] >= 2
        assert ghost_row["status"] == "CLOSED"
        assert ghost_row["closed_on"] is not None

        runs = _scrape_runs(db_conn, company)
        assert runs[0]["closed_jobs"] == 1

    async def test_repeated_page_rows_do_not_count_as_misses(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        """A board that reorders mid-walk repeats one job and hides another.

        Job 12 is still live but hidden, and one miss away from closing. It must
        stay OPEN, then close on the first clean walk that really lacks it.
        """
        company = "netflix"
        _seed_company(db_conn, company)
        for i in range(1, 12):
            _seed_job(db_conn, str(i), company)
        _seed_job(db_conn, "12", company, consecutive_misses=1)

        page_two = [10, 11]  # 10 was already on page one; 12 is pushed out

        def handler(request: httpx.Request) -> httpx.Response:
            ids = {"0": range(1, 11), "10": page_two}[request.url.params["start"]]
            return httpx.Response(
                200,
                json={
                    "count": 10 + len(page_two),
                    "positions": [_make_raw_position(i) for i in ids],
                },
            )

        _patch_httpx(monkeypatch, handler)

        async def run() -> tuple[dict, dict]:
            await fetch_eightfold_company.defer_async(
                company_id=company,
                board_token=company,
                provider_config=NETFLIX_PROVIDER_CONFIG,
            )
            await _drain()
            db_conn.rollback()
            return _job_row(db_conn, "12"), _scrape_runs(db_conn, company)[0]

        hidden, scrape = await run()
        assert (hidden["status"], hidden["consecutive_misses"]) == ("OPEN", 1)
        assert (scrape["jobs_seen"], scrape["closed_jobs"]) == (11, 0)

        page_two[:] = [11]
        gone, scrape = await run()
        assert gone["status"] == "CLOSED"
        assert scrape["closed_jobs"] == 1

    async def test_cold_start_does_not_trip_safety_guard(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        company = "freshflix"
        _seed_company(db_conn, company)

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"count": 0, "positions": []})

        _patch_httpx(monkeypatch, handler)

        await fetch_eightfold_company.defer_async(
            company_id=company,
            board_token=company,
            provider_config=NETFLIX_PROVIDER_CONFIG,
        )
        await _drain()
        db_conn.rollback()

        runs = _scrape_runs(db_conn, company)
        assert len(runs) == 1
        run = runs[0]
        assert run["error_count"] == 0
        assert run["jobs_seen"] == 0
        assert run["new_jobs"] == 0
        assert run["closed_jobs"] == 0

    async def test_safety_guard_skips_destructive_writes(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        company = "netflix"
        _seed_company(db_conn, company)

        for i in range(100):
            _seed_job(db_conn, f"seed-{i}", company)

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"count": 0, "positions": []})

        _patch_httpx(monkeypatch, handler)

        await fetch_eightfold_company.defer_async(
            company_id=company,
            board_token=company,
            provider_config=NETFLIX_PROVIDER_CONFIG,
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
        company = "partialflix"
        _seed_company(db_conn, company)

        for i in range(100):
            _seed_job(db_conn, f"seed-{i}", company)

        positions = [_make_raw_position(900_000 + i) for i in range(73)]
        # Eightfold paginates; serve the whole truncated page once (count=73
        # satisfies its `len(all) >= count` exit) then empty pages.
        pages = {"served": False}

        def handler(request: httpx.Request) -> httpx.Response:
            if pages["served"]:
                return httpx.Response(200, json={"count": 73, "positions": []})
            pages["served"] = True
            return httpx.Response(200, json={"count": 73, "positions": positions})

        _patch_httpx(monkeypatch, handler)
        defer_mock, _ = _patch_normalize_defer(monkeypatch)

        await fetch_eightfold_company.defer_async(
            company_id=company,
            board_token=company,
            provider_config=NETFLIX_PROVIDER_CONFIG,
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

    async def test_http_5xx_records_failed_run(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        company = "netflix"
        _seed_company(db_conn, company)

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503, json={"error": "down"})

        _patch_httpx(monkeypatch, handler)

        await fetch_eightfold_company.defer_async(
            company_id=company,
            board_token=company,
            provider_config=NETFLIX_PROVIDER_CONFIG,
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
        """AttributeError must propagate (no narrow-except swallow)."""
        import api.tasks.fetch_eightfold_company as task_mod

        company = "netflix"
        _seed_company(db_conn, company)

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={"count": 1, "positions": [_make_raw_position(99)]},
            )

        _patch_httpx(monkeypatch, handler)

        def boom(*args, **kwargs):
            raise AttributeError("simulated programmer error")

        monkeypatch.setattr(task_mod, "transform_to_job_listings", boom)

        await fetch_eightfold_company.defer_async(
            company_id=company,
            board_token=company,
            provider_config=NETFLIX_PROVIDER_CONFIG,
        )
        await _drain()
        db_conn.rollback()

        runs = _scrape_runs(db_conn, company)
        assert len(runs) >= 1
        assert runs[0]["error_count"] == 0, (
            "AttributeError was caught by the narrow except (error_count=1); "
            "it should have propagated past the except block"
        )

    async def test_task_timeout_records_failed_run(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        """A task that hangs past `_TASK_TIMEOUT_S` raises asyncio.TimeoutError
        and is recorded with error_count=1 by the outer finally.

        Mirrors test_fetch_workday_company.py — all 6 ATS task files share
        the same wait_for + finally pattern; the guarantee must hold for
        every one of them, not just Workday.
        """
        import api.tasks.fetch_eightfold_company as task_mod

        monkeypatch.setattr(task_mod, "_TASK_TIMEOUT_S", 1.0)

        company = "netflix"
        _seed_company(db_conn, company)

        async def slow_handler(request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(5.0)  # > _TASK_TIMEOUT_S → wait_for fires
            return httpx.Response(200, json={"count": 0, "positions": []})

        _patch_httpx(monkeypatch, slow_handler)

        await fetch_eightfold_company.defer_async(
            company_id=company,
            board_token=company,
            provider_config=NETFLIX_PROVIDER_CONFIG,
        )
        await _drain(timeout=10.0)
        db_conn.rollback()

        runs = _scrape_runs(db_conn, company)
        assert len(runs) == 1, "timed-out task must still record a scrape_runs row"
        assert runs[0]["error_count"] == 1
        assert runs[0]["jobs_seen"] == 0

    async def test_defers_normalize_for_new_ids_only(
        self, procrastinate_open, db_conn, monkeypatch
    ):
        """Unit 6: after a successful scrape, normalize_location is deferred
        for the NEW ids only, with a per-id queueing_lock. Canonical edge
        coverage (AlreadyEnqueued, safety-guard) lives in
        test_fetch_greenhouse_company.py.
        """
        company = "netflix"
        _seed_company(db_conn, company)

        _seed_job(db_conn, "111", company)
        _seed_job(db_conn, "222", company)

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "count": 3,
                    "positions": [
                        _make_raw_position(111),
                        _make_raw_position(222),
                        _make_raw_position(444),  # new
                    ],
                },
            )

        _patch_httpx(monkeypatch, handler)
        defer_mock, configure_calls = _patch_normalize_defer(monkeypatch)

        await fetch_eightfold_company.defer_async(
            company_id=company,
            board_token=company,
            provider_config=NETFLIX_PROVIDER_CONFIG,
        )
        await _drain()
        db_conn.rollback()

        deferred_ids = {
            c.kwargs["job_id"] for c in defer_mock.await_args_list
        }
        assert deferred_ids == {"444"}
        assert defer_mock.await_count == 1
        assert configure_calls == [{"queueing_lock": "normalize:444", "priority": 1}]

        runs = _scrape_runs(db_conn, company)
        assert len(runs) == 1
        assert runs[0]["new_jobs"] == 1
        assert runs[0]["error_count"] == 0
