"""``upsert_jobs_batch`` writes only the jobs that are new, changed or not OPEN.

Every board is re-read twice an hour and nearly every job on it is unchanged, so an
unconditional upsert rewrote the whole table 48 times a day. These tests hold both
halves: an unchanged job is left alone, and everything a re-seen job must still get
(changes, reopening, search_text, freshness) still happens.
"""

import logging
import os
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from shared import database as db
from shared.constants import SourceId
from shared.models import JobListing

SOURCE = SourceId.GREENHOUSE
SEEN_BEFORE = "2026-01-10T10:00:00+00:00"
SEEN_NOW = "2026-01-10T10:30:00+00:00"


def _job(job_id="job-1", **changes) -> JobListing:
    fields = dict(
        id=job_id,
        title="Backend Engineer",
        company="acme",
        location="Austin, TX",
        url=f"https://example.com/{job_id}",
        source_id=SOURCE,
        details={
            "content": "Build things. " * 400,  # large enough to live in TOAST
            "tags": ["python", "go"],
            "salary": {"min": 100000, "max": 150000.5},
            "experience_level": "Mid-level",
            "is_remote_eligible": False,
        },
        posted_on="2026-01-05T00:00:00+00:00",
        created_at="2026-01-06T00:00:00+00:00",
        first_seen_at="2026-01-05T00:00:00+00:00",
        last_seen_at=SEEN_BEFORE,
        details_scraped=True,
    )
    fields.update(changes)
    return JobListing(**fields)


def _details(**changes) -> dict:
    return {**_job().details, **changes}


def _query(conn, sql, params=()):
    with conn.cursor() as cur:
        cur.execute(sql, params)
        row = cur.fetchone()
    conn.commit()
    return row


def _execute(conn, sql, params=()):
    with conn.cursor() as cur:
        cur.execute(sql, params)
    conn.commit()


def _version(conn, job_id="job-1"):
    """Identity of the stored row version.

    ``ctid``/``xmin`` move when the row is rewritten and ``xmax`` is set when it is
    only locked, which already dirties and logs its page.
    """
    row = _query(
        conn,
        "SELECT ctid::text, xmin::text, xmax::text FROM job_listings "
        "WHERE source_id = %s AND id = %s",
        (SOURCE, job_id),
    )
    return tuple(row.values())


def _freshness(conn, job_id="job-1"):
    row = _query(
        conn,
        "SELECT last_seen_at, consecutive_misses FROM job_freshness "
        "WHERE source_id = %s AND id = %s",
        (SOURCE, job_id),
    )
    return row["last_seen_at"].isoformat(), row["consecutive_misses"]


def _stored(conn, job_id="job-1"):
    return _query(
        conn,
        "SELECT * FROM job_listings WHERE source_id = %s AND id = %s",
        (SOURCE, job_id),
    )


@pytest.fixture
def other_conn(postgres_db):
    """A second writer on the same test schema.

    With a lock timeout, because some tests hold a row in this same thread: a batch
    that starts to wait for it again must fail the test, not hang the suite.
    """
    conn = db.get_connection(os.environ["DATABASE_URL"])
    _execute(conn, "SET lock_timeout = '10s'")
    yield conn
    conn.close()


class TestUnchangedJobs:
    def test_an_unchanged_job_is_neither_rewritten_nor_locked(self, postgres_db):
        db.upsert_jobs_batch(postgres_db, [_job()])
        before = _version(postgres_db)

        db.upsert_jobs_batch(postgres_db, [_job(last_seen_at=SEEN_NOW)])

        assert _version(postgres_db) == before

    def test_its_freshness_still_advances_and_misses_reset(self, postgres_db):
        """Closing jobs reads the misses, so a job still on the board must clear them."""
        db.upsert_jobs_batch(postgres_db, [_job(), _job("job-2")])
        db.increment_consecutive_misses(postgres_db, SOURCE, ["job-1", "job-2"])

        db.upsert_jobs_batch(
            postgres_db,
            [_job(last_seen_at=SEEN_NOW), _job("job-2", title="New", last_seen_at=SEEN_NOW)],
        )

        assert _freshness(postgres_db, "job-1") == (SEEN_NOW, 0)
        assert _freshness(postgres_db, "job-2") == (SEEN_NOW, 0)

    @pytest.mark.parametrize(
        "details",
        [
            dict(reversed(list(_job().details.items()))),
            _details(salary={"max": 150000.50, "min": 100000.0}),
        ],
        ids=["key order", "number format"],
    )
    def test_the_same_details_written_differently_are_not_a_change(
        self, postgres_db, details
    ):
        db.upsert_jobs_batch(postgres_db, [_job()])
        before = _version(postgres_db)

        db.upsert_jobs_batch(postgres_db, [_job(details=details)])

        assert _version(postgres_db) == before

    def test_the_result_counts_every_job_and_the_log_says_how_many_were_written(
        self, postgres_db, caplog
    ):
        db.upsert_jobs_batch(postgres_db, [_job(), _job("job-2")])

        with caplog.at_level(logging.INFO, logger="shared.database"):
            count = db.upsert_jobs_batch(
                postgres_db, [_job(), _job("job-2", title="New"), _job("job-3")]
            )

        assert count == 3
        assert "upserted 3 jobs, 2 new or changed" in caplog.text

    def test_only_the_changed_jobs_of_a_board_larger_than_a_page_are_written(
        self, postgres_db
    ):
        ids = [f"job-{n}" for n in range(250)]
        db.upsert_jobs_batch(postgres_db, [_job(i) for i in ids])
        before = {i: _version(postgres_db, i) for i in ids}
        changed = {"job-0", "job-120", "job-249"}

        db.upsert_jobs_batch(
            postgres_db,
            [_job(i, title="New") if i in changed else _job(i) for i in ids],
        )

        assert {i for i in ids if _version(postgres_db, i) != before[i]} == changed
        assert all(_stored(postgres_db, i)["title"] == "New" for i in changed)


class TestWhatMustStillBeWritten:
    def test_a_new_job_gets_its_row_freshness_and_search_text(self, postgres_db):
        db.upsert_jobs_batch(postgres_db, [_job()])

        row = _stored(postgres_db)
        assert (row["title"], row["status"], row["details"]) == (
            "Backend Engineer", "OPEN", _job().details,
        )
        assert row["search_text"].split("\n")[:3] == ["backend engineer", "austin, tx", "acme"]
        assert _freshness(postgres_db) == (SEEN_BEFORE, 0)

    @pytest.mark.parametrize(
        "old, new",
        [
            ({}, {"title": "Staff Engineer"}),
            ({}, {"url": "https://example.com/moved"}),
            ({}, {"location": "Boston, MA"}),
            ({}, {"location": None}),
            ({"location": None}, {}),
            ({}, {"posted_on": "2026-01-07T00:00:00+00:00"}),
            ({}, {"posted_on": None}),
            ({"posted_on": None}, {}),
            ({}, {"details_scraped": False}),
            ({}, {"details": _details(content="Rewritten")}),
            ({}, {"details": _details(tags=["go", "python"])}),
            ({}, {"details": _details(team=None)}),
            ({}, {"details": _details(experience_level="Senior")}),
            ({}, {"details": _details(experience_level=None)}),
            ({"details": _details(experience_level=None)}, {}),
            ({}, {"details": _details(is_remote_eligible=True)}),
            ({}, {"details": _details(is_remote_eligible=None)}),
            ({"details": _details(is_remote_eligible=None)}, {}),
        ],
        ids=str,
    )
    def test_a_changed_field_is_stored(self, postgres_db, old, new):
        db.upsert_jobs_batch(postgres_db, [_job(**old)])

        job = _job(**new)
        db.upsert_jobs_batch(postgres_db, [job])

        row = _stored(postgres_db)
        posted_on = row["posted_on"].isoformat() if row["posted_on"] else None
        assert (
            row["title"], row["url"], row["location"], posted_on, row["details_scraped"],
            row["details"], row["experience_level"], row["is_remote_eligible"],
        ) == (
            job.title, job.url, job.location, job.posted_on, job.details_scraped,
            job.details, job.details["experience_level"], job.details["is_remote_eligible"],
        )

    @pytest.mark.parametrize("column", ["experience_level", "is_remote_eligible"])
    def test_a_copied_column_that_drifted_from_details_is_repaired(self, postgres_db, column):
        """The list endpoint reads these copies, not ``details``."""
        db.upsert_jobs_batch(postgres_db, [_job()])
        _execute(postgres_db, f"UPDATE job_listings SET {column} = NULL")

        db.upsert_jobs_batch(postgres_db, [_job()])

        assert _stored(postgres_db)[column] == _job().details[column]

    def test_a_closed_job_seen_again_reopens_with_nothing_else_changed(self, postgres_db):
        db.upsert_jobs_batch(postgres_db, [_job()])
        db.mark_jobs_closed(postgres_db, SOURCE, ["job-1"], SEEN_BEFORE)

        db.upsert_jobs_batch(postgres_db, [_job(last_seen_at=SEEN_NOW)])

        row = _stored(postgres_db)
        assert (row["status"], row["closed_on"]) == ("OPEN", None)
        assert _freshness(postgres_db) == (SEEN_NOW, 0)

    @pytest.mark.parametrize(
        "changes, status",
        [
            ({}, "done"),
            ({"title": "Staff Engineer"}, "done"),
            ({"location": "AUSTIN,  tx "}, "done"),
            ({"location": "Boston, MA"}, None),
            ({"location": None}, None),
        ],
        ids=str,
    )
    def test_location_tagging_is_redone_only_for_a_new_place(
        self, postgres_db, changes, status
    ):
        db.upsert_jobs_batch(postgres_db, [_job()])
        _execute(postgres_db, "UPDATE job_listings SET normalization_status = 'done'")

        db.upsert_jobs_batch(postgres_db, [_job(**changes)])

        assert _stored(postgres_db)["normalization_status"] == status


class TestSearchText:
    @pytest.mark.parametrize(
        "changes", [{"title": "Staff Engineer"}, {"location": "Boston, MA"}], ids=str
    )
    def test_follows_the_title_and_location(self, postgres_db, changes):
        db.upsert_jobs_batch(postgres_db, [_job()])

        db.upsert_jobs_batch(postgres_db, [_job(**changes)])

        (value,) = changes.values()
        assert value.lower() in _stored(postgres_db)["search_text"]

    def test_text_left_stale_is_repaired_on_an_unchanged_job(self, postgres_db):
        """The worker that a deploy replaces can still write the text its own way."""
        db.upsert_jobs_batch(postgres_db, [_job()])
        right = _stored(postgres_db)["search_text"]
        _execute(postgres_db, "UPDATE job_listings SET search_text = search_text || 'kubernetes'")

        db.upsert_jobs_batch(postgres_db, [_job()])

        assert _stored(postgres_db)["search_text"] == right

    def test_is_filled_when_missing(self, postgres_db):
        db.upsert_jobs_batch(postgres_db, [_job()])
        _execute(postgres_db, "UPDATE job_listings SET search_text = NULL")

        db.upsert_jobs_batch(postgres_db, [_job()])

        assert "backend engineer" in _stored(postgres_db)["search_text"]


class TestConcurrentWriters:
    @staticmethod
    def _start(conn, jobs):
        errors = []

        def run():
            try:
                db.upsert_jobs_batch(conn, jobs)
            except Exception as e:  # noqa: BLE001 - reported by the caller's assert
                errors.append(e)

        thread = threading.Thread(target=run)
        thread.start()
        return thread, errors

    @staticmethod
    def _wait_until_blocked(conn, thread):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            blocked = _query(
                conn,
                "SELECT count(*) AS n FROM pg_locks l JOIN pg_stat_activity a USING (pid) "
                "WHERE NOT l.granted AND a.datname = current_database()",
            )["n"]
            if blocked:
                return
            assert thread.is_alive(), "the batch finished without waiting"
            time.sleep(0.02)
        pytest.fail("the batch never waited for the other writer")

    @pytest.mark.parametrize("already_stored", [True, False], ids=["changed", "inserted"])
    def test_a_change_waits_for_the_other_writer_and_lands_on_top(
        self, postgres_db, other_conn, already_stored
    ):
        if already_stored:
            db.upsert_jobs_batch(postgres_db, [_job()])
        watcher = db.get_connection(os.environ["DATABASE_URL"])
        try:
            with postgres_db.cursor() as cur:  # the other writer, not committed yet
                if already_stored:
                    cur.execute("UPDATE job_listings SET title = 'Theirs'")
                else:
                    cur.execute(
                        "INSERT INTO job_listings (id, source_id, title, company, url, "
                        "created_at, first_seen_at) VALUES ('job-1', %s, 'Theirs', 'acme', "
                        "'https://example.com/x', now(), now())",
                        (SOURCE,),
                    )
            thread, errors = self._start(other_conn, [_job(title="Ours", location="Boston, MA")])
            self._wait_until_blocked(watcher, thread)
            postgres_db.commit()
            thread.join(20)
        finally:
            watcher.close()

        assert errors == []
        row = _stored(postgres_db)
        assert (row["title"], row["location"]) == ("Ours", "Boston, MA")
        assert row["search_text"].startswith("ours\nboston, ma")

    def test_an_unchanged_job_does_not_undo_a_change_in_progress(self, postgres_db, other_conn):
        db.upsert_jobs_batch(postgres_db, [_job()])
        with postgres_db.cursor() as cur:
            cur.execute("UPDATE job_listings SET title = 'Theirs'")

        db.upsert_jobs_batch(other_conn, [_job(last_seen_at=SEEN_NOW)])
        postgres_db.commit()

        assert _stored(postgres_db)["title"] == "Theirs"
        assert _freshness(postgres_db) == (SEEN_NOW, 0)

    def test_a_job_closed_while_it_is_being_seen_reopens_on_the_next_tick(
        self, postgres_db, other_conn
    ):
        db.upsert_jobs_batch(postgres_db, [_job()])
        with postgres_db.cursor() as cur:
            cur.execute("UPDATE job_listings SET status = 'CLOSED', closed_on = now()")

        db.upsert_jobs_batch(other_conn, [_job()])
        postgres_db.commit()
        db.upsert_jobs_batch(other_conn, [_job()])

        row = _stored(postgres_db)
        assert (row["status"], row["closed_on"]) == ("OPEN", None)

    def test_two_runs_listing_the_jobs_in_opposite_order_do_not_deadlock(
        self, postgres_db, other_conn
    ):
        ids = [f"job-{n}" for n in range(300)]
        db.upsert_jobs_batch(postgres_db, [_job(i) for i in ids])
        second_conn = db.get_connection(os.environ["DATABASE_URL"])
        try:
            for attempt in range(8):
                runs = [
                    self._start(conn, [_job(i, title=f"{name} {attempt}") for i in order])
                    for conn, name, order in (
                        (other_conn, "A", ids),
                        (second_conn, "B", ids[::-1]),
                    )
                ]
                for thread, _ in runs:
                    thread.join(60)
                assert [errors for _, errors in runs] == [[], []]
        finally:
            second_conn.close()

        titles = _query(postgres_db, "SELECT count(DISTINCT title) AS n FROM job_listings")
        assert titles["n"] == 1, "one run's titles must win as a whole"
