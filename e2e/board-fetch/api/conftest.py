"""Fixtures for the board-fetch cases. The stack must already be up (run.sh)."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlsplit

import httpx
import pytest

_HERE = Path(__file__).resolve()
for _p in (str(_HERE.parents[1]), str(_HERE.parents[3])):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from boards import BOARDS, StandIn  # noqa: E402

from e2e.shared.auth.mint import custom_user, mint_token  # noqa: E402
from e2e.shared.db import assertions as db  # noqa: E402

BACKEND_URL = os.environ["E2E_BACKEND_URL"]
DSN = os.environ["E2E_DATABASE_URL"]
ADMIN = custom_user("auth0|e2e-board-fetch", "board-fetch@example.com")
CASES_DIR = Path(os.environ["E2E_ARTIFACTS_DIR"]) / "cases"


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "slow: waits for a real Procrastinate retry")


def company_of(board: str) -> str:
    return f"bf-{board}"


class Backend:
    """Drives the real tasks through the admin endpoints and reads back what they wrote."""

    def __init__(self, conn: Any) -> None:
        self._conn = conn
        self._http = httpx.Client(
            base_url=BACKEND_URL,
            timeout=30.0,
            headers={"Authorization": f"Bearer {mint_token(ADMIN)}"},
        )

    def rows(self, query: str, *params: Any) -> list[dict[str, Any]]:
        with self._conn.cursor() as cur:
            cur.execute(query, params)
            found = [dict(row) for row in cur.fetchall()] if cur.description else []
        self._conn.commit()
        return found

    def fetch(self, board: str) -> dict[str, Any]:
        """Trigger one company's fetch, wait for that attempt, return its scrape_runs row."""
        company = company_of(board)
        resp = self._http.post(
            f"/api/jobs-qa/trigger-{board}-fetch", params={"company_id": company}
        )
        assert resp.status_code == 202, resp.text
        assert resp.json()["already_enqueued"] is False
        self.wait_for_attempt(f"fetch_{board}_company", attempts=1)
        return self.last_run(board)

    def fan_out(self, board: str) -> None:
        resp = self._http.post(f"/api/jobs-qa/trigger-{board}-fan-out")
        assert resp.status_code == 202, resp.text

    def wait_for_attempt(self, task: str, attempts: int) -> dict[str, Any]:
        """Wait until the newest ``task`` job has finished ``attempts`` attempts."""
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            jobs = self.queued(task)
            if jobs and jobs[-1]["attempts"] >= attempts and jobs[-1]["status"] != "doing":
                return jobs[-1]
            time.sleep(0.05)
        raise AssertionError(f"{task} did not finish attempt {attempts}: {self.queued(task)}")

    def clear_queue(self) -> None:
        """Deleting a job the worker is still running would crash the worker, so let it finish."""
        while self.rows("SELECT 1 FROM procrastinate_jobs LIMIT 1"):
            self.rows("DELETE FROM procrastinate_jobs WHERE status <> 'doing'")
            time.sleep(0.02)

    def queued(self, task: str) -> list[dict[str, Any]]:
        return self.rows(
            "SELECT id, queue_name, queueing_lock, args, status::text, attempts "
            "FROM procrastinate_jobs WHERE task_name = %s ORDER BY id",
            task,
        )

    def last_run(self, board: str) -> dict[str, Any]:
        return self.rows(
            "SELECT * FROM scrape_runs WHERE company = %s ORDER BY completed_at DESC LIMIT 1",
            company_of(board),
        )[0]

    def jobs(self, board: str, status: str = "OPEN") -> dict[str, dict[str, Any]]:
        """What a reader sees: ``GET /api/jobs`` for the company, keyed by job id."""
        resp = self._http.get(
            "/api/jobs", params={"company": company_of(board), "status": status}
        )
        assert resp.status_code == 200, resp.text
        return {job["id"]: job for job in resp.json()}

    def close(self) -> None:
        self._http.close()


@pytest.fixture(scope="session")
def db_conn() -> Iterator[Any]:
    conn = db.connect(DSN)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO users (id, auth0_id, email, created_at, updated_at) "
            "VALUES (%s, %s, %s, now(), now()) ON CONFLICT (id) DO NOTHING",
            ("e2e-board-fetch", ADMIN["sub"], ADMIN["email"]),
        )
        # Seed migrations add real companies; a fan-out here must only see ours.
        cur.execute("UPDATE companies SET enabled = FALSE")
        for board in BOARDS:
            for company, enabled in ((company_of(board), True), (f"{company_of(board)}-off", False)):
                cur.execute(
                    "INSERT INTO companies (id, display_name, ats, board_token, enabled) "
                    "VALUES (%s, %s, %s, %s, %s) "
                    "ON CONFLICT (id) DO UPDATE SET enabled = EXCLUDED.enabled",
                    (company, company, board, company, enabled),
                )
    conn.commit()
    db.grant_admin(conn, user_id="e2e-board-fetch")
    yield conn
    conn.close()


@pytest.fixture(scope="session")
def _stand_in() -> Iterator[StandIn]:
    server = StandIn(urlsplit(os.environ["E2E_BOARDS_URL"]).port)
    yield server
    server.stop()


@pytest.fixture()
def boards(_stand_in: StandIn) -> StandIn:
    _stand_in.clear()
    return _stand_in


@pytest.fixture()
def backend(db_conn: Any) -> Iterator[Backend]:
    b = Backend(db_conn)
    b.clear_queue()
    b.rows("DELETE FROM job_listings")
    b.rows("DELETE FROM scrape_runs")
    yield b
    b.close()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo) -> Iterator[None]:
    """A failure writes ``cases/<test>/step.txt``, which the gate's red runbook reads."""
    report = (yield).get_result()
    if report.when == "call" and report.failed:
        case = CASES_DIR / "".join(c if c.isalnum() or c in "-_." else "_" for c in item.name)
        case.mkdir(parents=True, exist_ok=True)
        (case / "step.txt").write_text(str(report.longrepr), encoding="utf-8")
