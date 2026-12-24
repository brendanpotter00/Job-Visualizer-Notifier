"""BF-01..BF-09, each on all four boards. What each case proves: ../CASES.md."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

import pytest
from boards import BOARDS, POSTED, StandIn
from conftest import Backend, company_of

pytestmark = pytest.mark.parametrize("board", BOARDS)

TWO = {"1": "Backend Engineer", "2": "Data Engineer"}
TWENTY = {str(i): f"Job {i}" for i in range(20)}


def test_bf01_a_new_job_appears(board: str, backend: Backend, boards: StandIn) -> None:
    boards.show(company_of(board), TWO)
    run = backend.fetch(board)

    assert (run["jobs_seen"], run["new_jobs"], run["closed_jobs"], run["error_count"]) == (2, 2, 0, 0)
    jobs = backend.jobs(board)
    assert {i: j["title"] for i, j in jobs.items()} == TWO
    assert datetime.fromisoformat(jobs["1"]["firstSeenAt"]) == datetime.fromisoformat(POSTED)


def test_bf02_a_changed_job_updates(board: str, backend: Backend, boards: StandIn) -> None:
    boards.show(company_of(board), TWO)
    backend.fetch(board)
    before = backend.jobs(board)["1"]

    boards.show(company_of(board), {**TWO, "1": "Staff Backend Engineer"})
    run = backend.fetch(board)

    after = backend.jobs(board)["1"]
    assert run["new_jobs"] == 0
    assert after["title"] == "Staff Backend Engineer"
    assert after["firstSeenAt"] == before["firstSeenAt"]
    assert after["lastSeenAt"] > before["lastSeenAt"]


def test_bf03_a_missing_job_closes_on_the_second_miss(
    board: str, backend: Backend, boards: StandIn
) -> None:
    boards.show(company_of(board), TWO)
    backend.fetch(board)

    boards.show(company_of(board), {"1": TWO["1"]})
    assert backend.fetch(board)["closed_jobs"] == 0
    assert set(backend.jobs(board)) == {"1", "2"}

    assert backend.fetch(board)["closed_jobs"] == 1
    assert set(backend.jobs(board)) == {"1"}
    assert set(backend.jobs(board, "CLOSED")) == {"2"}


def test_bf04_a_job_that_comes_back_reopens(board: str, backend: Backend, boards: StandIn) -> None:
    boards.show(company_of(board), TWO)
    backend.fetch(board)
    first_seen = backend.jobs(board)["2"]["firstSeenAt"]
    boards.show(company_of(board), {"1": TWO["1"]})
    backend.fetch(board)
    backend.fetch(board)
    assert set(backend.jobs(board, "CLOSED")) == {"2"}

    boards.show(company_of(board), TWO)
    backend.fetch(board)

    back = backend.jobs(board)["2"]
    assert back["closedOn"] is None
    assert back["consecutiveMisses"] == 0
    assert back["firstSeenAt"] == first_seen


@pytest.mark.parametrize(
    "shown, reason",
    [({}, "empty_scrape"), ({"0": "Job 0", "new": "New job"}, "partial_scrape")],
    ids=["empty", "truncated"],
)
def test_bf05_an_empty_or_truncated_board_changes_nothing(
    board: str, shown: dict[str, str], reason: str, backend: Backend, boards: StandIn
) -> None:
    boards.show(company_of(board), TWENTY)
    backend.fetch(board)
    before = backend.jobs(board)

    boards.show(company_of(board), shown)
    for _ in range(2):
        run = backend.fetch(board)
        assert (run["guard_reason"], run["skipped_update"], run["error_count"]) == (reason, True, 1)

    assert backend.jobs(board) == before
    assert backend.jobs(board, "CLOSED") == {}


def test_bf06_a_failing_board_records_a_failed_run(
    board: str, backend: Backend, boards: StandIn
) -> None:
    boards.show(company_of(board), TWO)
    backend.fetch(board)
    before = backend.jobs(board)

    boards.fail(company_of(board))
    run = backend.fetch(board)

    assert (run["error_count"], run["jobs_seen"], run["skipped_update"]) == (1, 0, False)
    assert backend.jobs(board) == before


def test_bf07_only_new_jobs_queue_location_tagging(
    board: str, backend: Backend, boards: StandIn
) -> None:
    def tagging() -> list[tuple[str, Any]]:
        return [(j["queueing_lock"], j["args"]) for j in backend.queued("normalize_location")]

    boards.show(company_of(board), {"1": TWO["1"]})
    backend.fetch(board)
    assert tagging() == [("normalize:1", {"job_id": "1"})]

    boards.show(company_of(board), TWO)
    backend.fetch(board)
    assert tagging() == [("normalize:1", {"job_id": "1"}), ("normalize:2", {"job_id": "2"})]


def test_bf08_the_half_hourly_task_queues_each_enabled_company(
    board: str, backend: Backend, boards: StandIn
) -> None:
    company = company_of(board)
    boards.show(company, TWO)
    backend.fan_out(board)
    backend.wait_for_attempt(f"enqueue_{board}_fan_out", attempts=1)
    backend.wait_for_attempt(f"fetch_{board}_company", attempts=1)

    (job,) = backend.queued(f"fetch_{board}_company")
    assert (job["queue_name"], job["queueing_lock"]) == (f"{board}_fetch", f"{board}:{company}")
    assert job["args"] == {"company_id": company, "board_token": company}
    assert set(backend.jobs(board)) == set(TWO)


def test_bf09_a_job_queued_by_the_previous_release_still_runs(
    board: str, backend: Backend, boards: StandIn
) -> None:
    company = company_of(board)
    boards.show(company, TWO)
    backend.rows(
        "INSERT INTO procrastinate_jobs (queue_name, task_name, queueing_lock, args) "
        "VALUES (%s, %s, %s, %s)",
        f"{board}_fetch",
        f"fetch_{board}_company",
        f"{board}:{company}",
        json.dumps({"company_id": company, "board_token": company}),
    )

    assert backend.wait_for_attempt(f"fetch_{board}_company", attempts=1)["status"] == "succeeded"
    assert set(backend.jobs(board)) == set(TWO)
