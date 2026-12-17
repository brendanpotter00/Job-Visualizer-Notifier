"""
Integration tests for database operations (shared/database.py)

Tests run against PostgreSQL (requires docker-compose postgres to be running).
"""

import pytest
import json
from datetime import datetime

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from shared.constants import SourceId
from shared.models import JobListing, ScrapeRun
from shared import database as db


def _parse_ts(value):
    """Normalize a timestamptz column value (datetime or ISO str) for comparison."""
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


class TestInsertAndRetrieve:
    """Tests for insert_job and get_job_by_id functions"""

    def test_insert_job_and_retrieve(self, in_memory_db, sample_job_listing):
        """Insert JobListing, verify with get_job_by_id"""
        db.insert_job(in_memory_db, sample_job_listing)

        retrieved = db.get_job_by_id(in_memory_db, sample_job_listing.source_id, sample_job_listing.id)

        assert retrieved is not None
        assert retrieved["id"] == sample_job_listing.id
        assert retrieved["title"] == sample_job_listing.title
        assert retrieved["company"] == sample_job_listing.company
        assert retrieved["status"] == "OPEN"

    def test_insert_job_json_serialization(self, in_memory_db, sample_job_listing):
        """Details dict serialized to JSON correctly"""
        db.insert_job(in_memory_db, sample_job_listing)

        retrieved = db.get_job_by_id(in_memory_db, sample_job_listing.source_id, sample_job_listing.id)

        # Details should be JSONB (already parsed by psycopg2)
        details = retrieved["details"]
        if isinstance(details, str):
            details = json.loads(details)
        assert "minimum_qualifications" in details
        assert details["minimum_qualifications"] == sample_job_listing.details["minimum_qualifications"]

    def test_get_job_by_id_not_found(self, in_memory_db):
        """Returns None for non-existent job"""
        result = db.get_job_by_id(in_memory_db, SourceId.GOOGLE, "nonexistent-id")
        assert result is None


class TestActiveJobIds:
    """Tests for get_active_job_ids function"""

    def test_get_active_job_ids_returns_open_only(self, in_memory_db, multiple_job_listings):
        """Only returns OPEN status jobs"""
        # Insert jobs
        for job in multiple_job_listings:
            db.insert_job(in_memory_db, job)

        # Mark one as closed
        db.mark_jobs_closed(in_memory_db, SourceId.GOOGLE, ["job-001"], "2024-01-16T10:00:00Z")

        # Get active job IDs
        active_ids = db.get_active_job_ids(in_memory_db, SourceId.GOOGLE, "google")

        # Should only have 2 jobs (job-000 and job-002)
        assert len(active_ids) == 2
        assert "job-001" not in active_ids
        assert "job-000" in active_ids
        assert "job-002" in active_ids

    def test_get_active_job_ids_empty(self, in_memory_db):
        """Returns empty set when no jobs exist"""
        active_ids = db.get_active_job_ids(in_memory_db, SourceId.GOOGLE, "google")
        assert active_ids == set()


class TestUpdateLastSeen:
    """Tests for update_last_seen function"""

    def test_update_last_seen_resets_misses(self, in_memory_db, sample_job_listing):
        """Updates timestamp and resets consecutive_misses"""
        db.insert_job(in_memory_db, sample_job_listing)

        # Accrue misses through the real path: the job_freshness sidecar is
        # seeded at 0 misses by the AFTER INSERT trigger (not from the model's
        # consecutive_misses), so we increment twice to reach 2.
        db.increment_consecutive_misses(in_memory_db, sample_job_listing.source_id, [sample_job_listing.id])
        db.increment_consecutive_misses(in_memory_db, sample_job_listing.source_id, [sample_job_listing.id])

        # Verify misses incremented
        job = db.get_job_by_id(in_memory_db, sample_job_listing.source_id, sample_job_listing.id)
        assert job["consecutive_misses"] == 2

        # Update last seen
        new_timestamp = "2024-01-20T10:00:00Z"
        db.update_last_seen(in_memory_db, sample_job_listing.source_id, [sample_job_listing.id], new_timestamp)

        # Verify misses reset and timestamp updated
        job = db.get_job_by_id(in_memory_db, sample_job_listing.source_id, sample_job_listing.id)
        assert job["consecutive_misses"] == 0
        assert _parse_ts(job["last_seen_at"]) == _parse_ts(new_timestamp)

    def test_update_last_seen_empty_list(self, in_memory_db):
        """Handles empty job list gracefully"""
        # Should not raise
        db.update_last_seen(in_memory_db, SourceId.GOOGLE, [], "2024-01-20T10:00:00Z")


class TestIncrementMisses:
    """Tests for increment_consecutive_misses function"""

    def test_increment_consecutive_misses(self, in_memory_db, sample_job_listing):
        """Increments counter correctly"""
        db.insert_job(in_memory_db, sample_job_listing)

        # Increment misses
        db.increment_consecutive_misses(in_memory_db, sample_job_listing.source_id, [sample_job_listing.id])

        job = db.get_job_by_id(in_memory_db, sample_job_listing.source_id, sample_job_listing.id)
        assert job["consecutive_misses"] == 1

        # Increment again
        db.increment_consecutive_misses(in_memory_db, sample_job_listing.source_id, [sample_job_listing.id])

        job = db.get_job_by_id(in_memory_db, sample_job_listing.source_id, sample_job_listing.id)
        assert job["consecutive_misses"] == 2


class TestMarkJobsClosed:
    """Tests for mark_jobs_closed function"""

    def test_mark_jobs_closed(self, in_memory_db, sample_job_listing):
        """Sets status=CLOSED and closed_on timestamp"""
        db.insert_job(in_memory_db, sample_job_listing)

        close_timestamp = "2024-01-20T15:00:00Z"
        db.mark_jobs_closed(in_memory_db, sample_job_listing.source_id, [sample_job_listing.id], close_timestamp)

        job = db.get_job_by_id(in_memory_db, sample_job_listing.source_id, sample_job_listing.id)
        assert job["status"] == "CLOSED"
        assert _parse_ts(job["closed_on"]) == _parse_ts(close_timestamp)

    def test_mark_jobs_closed_multiple(self, in_memory_db, multiple_job_listings):
        """Can close multiple jobs at once"""
        for job in multiple_job_listings:
            db.insert_job(in_memory_db, job)

        ids_to_close = ["job-000", "job-001"]
        db.mark_jobs_closed(in_memory_db, SourceId.GOOGLE, ids_to_close, "2024-01-20T15:00:00Z")

        for job_id in ids_to_close:
            job = db.get_job_by_id(in_memory_db, SourceId.GOOGLE, job_id)
            assert job["status"] == "CLOSED"

        # job-002 should still be open
        job = db.get_job_by_id(in_memory_db, SourceId.GOOGLE, "job-002")
        assert job["status"] == "OPEN"


class TestReactivateJob:
    """Tests for reactivate_job function"""

    def test_reactivate_job(self, in_memory_db, sample_job_listing):
        """Sets status=OPEN, clears closed_on, resets misses"""
        db.insert_job(in_memory_db, sample_job_listing)

        # Close the job
        db.mark_jobs_closed(in_memory_db, sample_job_listing.source_id, [sample_job_listing.id], "2024-01-20T15:00:00Z")

        # Verify closed
        job = db.get_job_by_id(in_memory_db, sample_job_listing.source_id, sample_job_listing.id)
        assert job["status"] == "CLOSED"

        # Reactivate
        reactivate_timestamp = "2024-01-21T10:00:00Z"
        db.reactivate_job(in_memory_db, sample_job_listing.source_id, sample_job_listing.id, reactivate_timestamp)

        # Verify reactivated
        job = db.get_job_by_id(in_memory_db, sample_job_listing.source_id, sample_job_listing.id)
        assert job["status"] == "OPEN"
        assert job["closed_on"] is None
        assert job["consecutive_misses"] == 0
        assert _parse_ts(job["last_seen_at"]) == _parse_ts(reactivate_timestamp)


class TestScrapeRun:
    """Tests for record_scrape_run function"""

    def test_record_scrape_run(self, in_memory_db, sample_scrape_run):
        """Inserts ScrapeRun metadata"""
        db.record_scrape_run(in_memory_db, sample_scrape_run)

        # Verify by direct query
        cursor = in_memory_db.cursor()
        cursor.execute(
            "SELECT * FROM scrape_runs WHERE run_id = %s",
            (sample_scrape_run.run_id,)
        )
        row = cursor.fetchone()

        assert row is not None
        assert dict(row)["company"] == "google"
        assert dict(row)["mode"] == "incremental"
        assert dict(row)["jobs_seen"] == 100
        assert dict(row)["new_jobs"] == 10

    def test_record_scrape_run_persists_skipped_update(self, in_memory_db):
        """``skipped_update`` must survive the round-trip to Postgres.

        The flag was computed by the scraper for a long time and then
        silently dropped on the floor by ``record_scrape_run`` — which is
        why a truncated run and a perfect run were indistinguishable in the
        table. Both values are asserted: writing ``True`` proves the column
        is wired, and writing ``False`` proves the writer isn't just
        defaulting everything to the same value.
        """
        for skipped in (True, False):
            run = ScrapeRun(
                run_id=f"guard-run-{skipped}",
                company="apple",
                started_at="2026-07-28T10:00:00Z",
                completed_at="2026-07-28T10:05:00Z",
                mode="incremental",
                jobs_seen=2585,
                new_jobs=0,
                closed_jobs=0,
                details_fetched=0,
                error_count=1 if skipped else 0,
                skipped_update=skipped,
            )
            db.record_scrape_run(in_memory_db, run)

            cursor = in_memory_db.cursor()
            cursor.execute(
                "SELECT skipped_update FROM scrape_runs WHERE run_id = %s",
                (run.run_id,),
            )
            row = cursor.fetchone()
            assert row is not None
            assert row["skipped_update"] is skipped

    def test_scrape_run_defaults_skipped_update_to_false(self, in_memory_db):
        """A caller that doesn't pass the flag records ``False``, not NULL.

        NULL in this column has a specific meaning — "row written before
        the column existed" — so live writers must never produce it.
        """
        run = ScrapeRun(
            run_id="guard-run-default",
            company="google",
            started_at="2026-07-28T10:00:00Z",
            completed_at="2026-07-28T10:05:00Z",
            mode="full",
            jobs_seen=798,
        )
        db.record_scrape_run(in_memory_db, run)

        cursor = in_memory_db.cursor()
        cursor.execute(
            "SELECT skipped_update FROM scrape_runs WHERE run_id = %s",
            (run.run_id,),
        )
        assert cursor.fetchone()["skipped_update"] is False


class TestCountConsecutivePartialSkips:
    """Tests for the history read backing the bounded auto-release."""

    @staticmethod
    def _run(in_memory_db, run_id, company, started_at, skipped, reason="__auto__"):
        """Insert one scrape_runs row.

        ``reason`` defaults to the value a real writer would pair with
        ``skipped``; pass it explicitly to construct the divergent rows the
        release counter must handle (an empty_scrape skip, a legacy NULL).
        """
        if reason == "__auto__":
            reason = "partial_scrape" if skipped else None
        cursor = in_memory_db.cursor()
        cursor.execute(
            "INSERT INTO scrape_runs (run_id, company, started_at, mode, "
            "jobs_seen, skipped_update, guard_reason) "
            "VALUES (%s, %s, %s, 'incremental', 1, %s, %s)",
            (run_id, company, started_at, skipped, reason),
        )
        in_memory_db.commit()

    def test_no_history_is_zero(self, in_memory_db):
        assert db.count_consecutive_partial_skips(in_memory_db, "nobody") == 0

    def test_counts_the_leading_streak_only(self, in_memory_db):
        # Chronological: False, True, True, True. Newest-first the leading
        # streak is 3; the older False must not be counted.
        self._run(in_memory_db, "r1", "apple", "2026-07-01T00:00:00Z", False)
        self._run(in_memory_db, "r2", "apple", "2026-07-02T00:00:00Z", True)
        self._run(in_memory_db, "r3", "apple", "2026-07-03T00:00:00Z", True)
        self._run(in_memory_db, "r4", "apple", "2026-07-04T00:00:00Z", True)

        assert db.count_consecutive_partial_skips(in_memory_db, "apple", limit=10) == 3

    def test_a_healthy_newest_run_breaks_the_streak(self, in_memory_db):
        """The streak is anchored at the NEWEST run. One healthy run resets
        it to zero no matter how many skips precede it."""
        self._run(in_memory_db, "r1", "apple", "2026-07-01T00:00:00Z", True)
        self._run(in_memory_db, "r2", "apple", "2026-07-02T00:00:00Z", True)
        self._run(in_memory_db, "r3", "apple", "2026-07-03T00:00:00Z", False)

        assert db.count_consecutive_partial_skips(in_memory_db, "apple", limit=10) == 0

    def test_null_breaks_the_streak(self, in_memory_db):
        """NULL means "written before the column existed" — unknown, not
        skipped. An unknown must never count as evidence toward releasing a
        destructive guard."""
        self._run(in_memory_db, "r1", "apple", "2026-07-01T00:00:00Z", True)
        self._run(in_memory_db, "r2", "apple", "2026-07-02T00:00:00Z", None, reason=None)
        self._run(in_memory_db, "r3", "apple", "2026-07-03T00:00:00Z", True)

        assert db.count_consecutive_partial_skips(in_memory_db, "apple", limit=10) == 1

    def test_empty_scrape_skips_do_not_count(self, in_memory_db):
        """FALSIFICATION TEST. Both guard rules set ``skipped_update``, so a
        counter keyed on that boolean treated a dead scraper's empty runs as
        evidence of a permanent shrink and released the next truncated run
        immediately. Only ``partial_scrape`` may count."""
        for i in range(3):
            self._run(
                in_memory_db, f"e{i}", "apple", f"2026-07-0{i + 1}T00:00:00Z",
                True, reason="empty_scrape",
            )

        assert db.count_consecutive_partial_skips(in_memory_db, "apple", limit=10) == 0

    def test_an_empty_scrape_breaks_a_partial_streak(self, in_memory_db):
        """A total outage in the middle of a truncation run is not
        repetition of the same shrink — it resets the evidence."""
        self._run(in_memory_db, "r1", "apple", "2026-07-01T00:00:00Z", True)
        self._run(
            in_memory_db, "r2", "apple", "2026-07-02T00:00:00Z",
            True, reason="empty_scrape",
        )
        self._run(in_memory_db, "r3", "apple", "2026-07-03T00:00:00Z", True)

        assert db.count_consecutive_partial_skips(in_memory_db, "apple", limit=10) == 1

    def test_leaves_no_open_transaction(self, in_memory_db):
        """SELECT-only contract. This helper runs on a long-lived scraper /
        worker connection, so an idle-in-transaction leak here persists for
        the life of the process, pinning the xmin horizon and blocking
        vacuum."""
        import psycopg2.extensions

        self._run(in_memory_db, "r1", "apple", "2026-07-01T00:00:00Z", True)
        db.count_consecutive_partial_skips(in_memory_db, "apple")

        assert in_memory_db.status == psycopg2.extensions.STATUS_READY

    def test_is_scoped_per_company(self, in_memory_db):
        self._run(in_memory_db, "g1", "google", "2026-07-01T00:00:00Z", True)
        self._run(in_memory_db, "g2", "google", "2026-07-02T00:00:00Z", True)
        self._run(in_memory_db, "a1", "apple", "2026-07-03T00:00:00Z", False)

        assert db.count_consecutive_partial_skips(in_memory_db, "apple", limit=10) == 0
        assert db.count_consecutive_partial_skips(in_memory_db, "google", limit=10) == 2

    def test_result_is_capped_by_limit(self, in_memory_db):
        """The caller only asks "are there at least ``limit`` in a row?", so
        the count stops at ``limit``."""
        for i in range(6):
            self._run(in_memory_db, f"r{i}", "apple", f"2026-07-0{i + 1}T00:00:00Z", True)

        assert db.count_consecutive_partial_skips(in_memory_db, "apple", limit=3) == 3

    # -- Failed fetches (2026-12-16: cisco / blueorigin failed about every
    # other run, so the release never saw 3 skips in a row and ~400 stale OPEN
    # rows each held the guard shut for over a day).

    @staticmethod
    def _failed(in_memory_db, run_id, company, started_at):
        """A run whose fetch raised before the guard: what every leaf task
        records then (nothing seen, an error, no skip, no guard reason)."""
        cursor = in_memory_db.cursor()
        cursor.execute(
            "INSERT INTO scrape_runs (run_id, company, started_at, mode, "
            "jobs_seen, error_count, skipped_update, guard_reason) "
            "VALUES (%s, %s, %s, 'full', 0, 1, false, NULL)",
            (run_id, company, started_at),
        )
        in_memory_db.commit()

    def test_failed_fetches_between_skips_do_not_break_the_streak(self, in_memory_db):
        # The cisco shape: partial, failed, partial, failed, failed, partial.
        self._run(in_memory_db, "p1", "cisco", "2026-12-16T19:30:00Z", True)
        self._failed(in_memory_db, "f1", "cisco", "2026-12-16T19:31:00Z")
        self._run(in_memory_db, "p2", "cisco", "2026-12-16T20:00:00Z", True)
        self._failed(in_memory_db, "f2", "cisco", "2026-12-16T20:30:00Z")
        self._failed(in_memory_db, "f3", "cisco", "2026-12-16T20:35:00Z")
        self._run(in_memory_db, "p3", "cisco", "2026-12-16T21:00:00Z", True)

        assert db.count_consecutive_partial_skips(in_memory_db, "cisco", limit=3) == 3

    def test_failed_fetches_alone_are_no_evidence(self, in_memory_db):
        for i in range(5):
            self._failed(in_memory_db, f"f{i}", "cisco", f"2026-12-16T1{i}:00:00Z")

        assert db.count_consecutive_partial_skips(in_memory_db, "cisco", limit=3) == 0

    def test_a_failed_fetch_never_bridges_a_healthy_run(self, in_memory_db):
        """Newest first: partial, failed, HEALTHY, partial, partial. The
        healthy run still ends the streak at 1."""
        self._run(in_memory_db, "p1", "cisco", "2026-12-16T10:00:00Z", True)
        self._run(in_memory_db, "p2", "cisco", "2026-12-16T11:00:00Z", True)
        self._run(in_memory_db, "ok", "cisco", "2026-12-16T12:00:00Z", False)
        self._failed(in_memory_db, "f1", "cisco", "2026-12-16T13:00:00Z")
        self._run(in_memory_db, "p3", "cisco", "2026-12-16T14:00:00Z", True)

        assert db.count_consecutive_partial_skips(in_memory_db, "cisco", limit=3) == 1

    def test_a_failed_fetch_never_bridges_an_empty_scrape(self, in_memory_db):
        self._run(in_memory_db, "p1", "cisco", "2026-12-16T10:00:00Z", True)
        self._run(
            in_memory_db, "e1", "cisco", "2026-12-16T11:00:00Z",
            True, reason="empty_scrape",
        )
        self._failed(in_memory_db, "f1", "cisco", "2026-12-16T12:00:00Z")
        self._run(in_memory_db, "p2", "cisco", "2026-12-16T13:00:00Z", True)

        assert db.count_consecutive_partial_skips(in_memory_db, "cisco", limit=3) == 1

    def test_an_error_after_the_fetch_is_not_a_failed_fetch(self, in_memory_db):
        """A run that saw jobs and then errored (say, in the upsert) may have
        written; it is not "no observation", so it stops the count."""
        self._run(in_memory_db, "p1", "cisco", "2026-12-16T10:00:00Z", True)
        cursor = in_memory_db.cursor()
        cursor.execute(
            "INSERT INTO scrape_runs (run_id, company, started_at, mode, "
            "jobs_seen, error_count, skipped_update, guard_reason) "
            "VALUES ('late', 'cisco', '2026-12-16T11:00:00Z', 'full', 1400, 1, false, NULL)",
        )
        in_memory_db.commit()
        self._run(in_memory_db, "p2", "cisco", "2026-12-16T12:00:00Z", True)

        assert db.count_consecutive_partial_skips(in_memory_db, "cisco", limit=3) == 1

    def test_a_legacy_null_skip_is_not_a_failed_fetch(self, in_memory_db):
        """skipped_update NULL is unknown, so even with an error and nothing
        seen it stops the count rather than being passed over."""
        self._run(in_memory_db, "p1", "cisco", "2026-12-16T10:00:00Z", True)
        cursor = in_memory_db.cursor()
        cursor.execute(
            "INSERT INTO scrape_runs (run_id, company, started_at, mode, "
            "jobs_seen, error_count, skipped_update, guard_reason) "
            "VALUES ('old', 'cisco', '2026-12-16T11:00:00Z', 'full', 0, 1, NULL, NULL)",
        )
        in_memory_db.commit()
        self._run(in_memory_db, "p2", "cisco", "2026-12-16T12:00:00Z", True)

        assert db.count_consecutive_partial_skips(in_memory_db, "cisco", limit=3) == 1

    def test_the_lookback_past_failures_is_bounded(self, in_memory_db):
        """Skips older than PARTIAL_SKIP_LOOKBACK_ROWS rows of failures are
        out of reach: evidence that old does not release the guard."""
        for i in range(3):
            self._run(in_memory_db, f"p{i}", "cisco", f"2026-12-01T0{i}:00:00Z", True)
        for i in range(db.PARTIAL_SKIP_LOOKBACK_ROWS):
            self._failed(in_memory_db, f"f{i:03d}", "cisco", f"2026-12-16T00:{i:02d}:00Z")

        assert db.count_consecutive_partial_skips(in_memory_db, "cisco", limit=3) == 0

    def test_limit_below_one_is_coerced(self, in_memory_db):
        """A zero/negative limit would make Postgres reject the query (or,
        worse, invite someone to "fix" it by dropping the LIMIT and reading
        the whole 455k-row table)."""
        self._run(in_memory_db, "r1", "apple", "2026-07-01T00:00:00Z", True)

        assert db.count_consecutive_partial_skips(in_memory_db, "apple", limit=0) == 1


class TestUpsertJob:
    """Tests for upsert_job function (handles reappearing closed jobs)"""

    def test_upsert_job_inserts_new(self, in_memory_db, sample_job_listing):
        """New job gets inserted"""
        result = db.upsert_job(in_memory_db, sample_job_listing)

        assert result is True  # Was inserted (new)

        job = db.get_job_by_id(in_memory_db, sample_job_listing.source_id, sample_job_listing.id)
        assert job is not None
        assert job["title"] == sample_job_listing.title
        assert job["status"] == "OPEN"

    def test_upsert_job_reactivates_closed(self, in_memory_db, sample_job_listing):
        """Closed job gets reactivated when it reappears"""
        # Insert and close the job
        db.insert_job(in_memory_db, sample_job_listing)
        db.mark_jobs_closed(in_memory_db, sample_job_listing.source_id, [sample_job_listing.id], "2024-01-16T10:00:00Z")

        # Verify it's closed
        job = db.get_job_by_id(in_memory_db, sample_job_listing.source_id, sample_job_listing.id)
        assert job["status"] == "CLOSED"
        assert job["closed_on"] is not None

        # Now upsert with updated data (simulating job reappearing in scrape)
        updated_job = JobListing(
            id=sample_job_listing.id,
            title="Updated Title",  # Title might have changed
            company=sample_job_listing.company,
            location="New Location",  # Location might have changed
            url=sample_job_listing.url,
            source_id=sample_job_listing.source_id,
            details={"new": "details"},
            created_at="2024-01-17T10:00:00Z",
            first_seen_at="2024-01-17T10:00:00Z",
            last_seen_at="2024-01-17T10:00:00Z"
        )

        result = db.upsert_job(in_memory_db, updated_job)

        assert result is False  # Was updated (not inserted)

        # Verify it's reactivated with updated fields
        job = db.get_job_by_id(in_memory_db, sample_job_listing.source_id, sample_job_listing.id)
        assert job["status"] == "OPEN"
        assert job["closed_on"] is None
        assert job["consecutive_misses"] == 0
        assert job["title"] == "Updated Title"
        assert job["location"] == "New Location"
        # Original timestamps should be preserved
        assert _parse_ts(job["first_seen_at"]) == _parse_ts(sample_job_listing.first_seen_at)
        assert _parse_ts(job["created_at"]) == _parse_ts(sample_job_listing.created_at)

    def test_upsert_job_updates_existing_open(self, in_memory_db, sample_job_listing):
        """Existing open job gets updated (should not happen in practice, but handles edge case)"""
        db.insert_job(in_memory_db, sample_job_listing)

        # Upsert again with same ID
        updated_job = JobListing(
            id=sample_job_listing.id,
            title="Updated Title",
            company=sample_job_listing.company,
            url=sample_job_listing.url,
            source_id=sample_job_listing.source_id,
            created_at="2024-01-17T10:00:00Z",
            first_seen_at="2024-01-17T10:00:00Z",
            last_seen_at="2024-01-17T10:00:00Z"
        )

        result = db.upsert_job(in_memory_db, updated_job)

        assert result is False  # Was updated
        job = db.get_job_by_id(in_memory_db, sample_job_listing.source_id, sample_job_listing.id)
        assert job["title"] == "Updated Title"


class TestUpsertJobsBatchDedup:
    """Defense-in-depth dedup inside upsert_jobs_batch.

    PostgreSQL ON CONFLICT (source_id, id) DO UPDATE cannot affect the same
    composite key row twice in one statement (SQLSTATE 21000). The batch
    upsert drops later duplicates and logs a WARN so the upstream transformer
    bug is still visible. See
    docs/incidents/2026-05-20-eightfold-upsert-cardinality-violation.md.
    """

    def _make_job(self, source_id: str, job_id: str, title: str) -> JobListing:
        return JobListing(
            id=job_id,
            title=title,
            company="acme",
            url=f"https://example/{source_id}/{job_id}",
            source_id=source_id,
            created_at="2024-01-15T10:00:00Z",
            first_seen_at="2024-01-15T10:00:00Z",
            last_seen_at="2024-01-15T10:00:00Z",
        )

    def test_dedupes_duplicate_composite_keys_within_batch(self, in_memory_db, caplog):
        """Two JobListings sharing (source_id, id) → one row, WARN logged."""
        first = self._make_job(SourceId.EIGHTFOLD, "dup-1", "First seen — kept")
        second = self._make_job(SourceId.EIGHTFOLD, "dup-1", "Second seen — dropped")
        third = self._make_job(SourceId.EIGHTFOLD, "uniq-2", "Unrelated row")

        with caplog.at_level("WARNING", logger="shared.database"):
            count = db.upsert_jobs_batch(in_memory_db, [first, second, third])

        # Two rows actually inserted (the duplicate was silently dropped before SQL).
        assert count == 2

        kept = db.get_job_by_id(in_memory_db, SourceId.EIGHTFOLD, "dup-1")
        other = db.get_job_by_id(in_memory_db, SourceId.EIGHTFOLD, "uniq-2")
        assert kept is not None
        assert kept["title"] == "First seen — kept"
        assert other is not None

        warn_records = [
            r for r in caplog.records
            if r.levelname == "WARNING" and "deduped" in r.getMessage()
        ]
        assert len(warn_records) == 1, (
            f"expected 1 WARN about dedup, got {len(warn_records)}: "
            f"{[r.getMessage() for r in caplog.records]}"
        )
        assert "1 duplicate" in warn_records[0].getMessage()

    def test_no_dedup_warning_when_input_already_unique(self, in_memory_db, caplog):
        """No dedup needed → no WARN. Belt-and-suspenders is silent on the happy path."""
        a = self._make_job(SourceId.EIGHTFOLD, "uniq-a", "A")
        b = self._make_job(SourceId.EIGHTFOLD, "uniq-b", "B")

        with caplog.at_level("WARNING", logger="shared.database"):
            count = db.upsert_jobs_batch(in_memory_db, [a, b])

        assert count == 2
        warn_records = [
            r for r in caplog.records
            if r.levelname == "WARNING" and "deduped" in r.getMessage()
        ]
        assert warn_records == []

    def test_dedup_scoped_by_source_id_not_just_id(self, in_memory_db):
        """Same `id` under different `source_id` is NOT a duplicate — composite PK."""
        a = self._make_job("source_a", "shared-id", "Source A row")
        b = self._make_job("source_b", "shared-id", "Source B row")

        count = db.upsert_jobs_batch(in_memory_db, [a, b])
        assert count == 2

        assert db.get_job_by_id(in_memory_db, "source_a", "shared-id") is not None
        assert db.get_job_by_id(in_memory_db, "source_b", "shared-id") is not None


class TestGetAllActiveJobs:
    """Tests for get_all_active_jobs function"""

    def test_get_all_active_jobs(self, in_memory_db, multiple_job_listings):
        """Returns list of JobListing objects"""
        for job in multiple_job_listings:
            db.insert_job(in_memory_db, job)

        # Mark one as closed
        db.mark_jobs_closed(in_memory_db, SourceId.GOOGLE, ["job-001"], "2024-01-16T10:00:00Z")

        # Get all active jobs
        active_jobs = db.get_all_active_jobs(in_memory_db, "google")

        # Should return JobListing objects
        assert len(active_jobs) == 2
        assert all(isinstance(j, JobListing) for j in active_jobs)

        # Should only have open jobs
        job_ids = {j.id for j in active_jobs}
        assert "job-000" in job_ids
        assert "job-002" in job_ids
        assert "job-001" not in job_ids

    def test_get_all_active_jobs_empty(self, in_memory_db):
        """Returns empty list when no active jobs"""
        active_jobs = db.get_all_active_jobs(in_memory_db, "google")
        assert active_jobs == []

    def test_get_all_active_jobs_filters_by_company(self, in_memory_db, sample_job_listing):
        """Only returns jobs for specified company"""
        # Insert Google job
        db.insert_job(in_memory_db, sample_job_listing)

        # Insert Apple job
        apple_job = JobListing(
            id="apple-001",
            title="iOS Developer",
            company="apple",
            url="https://apple.com/job",
            source_id=SourceId.APPLE,
            created_at="2024-01-15T10:30:00Z",
            first_seen_at="2024-01-15T10:30:00Z",
            last_seen_at="2024-01-15T10:30:00Z"
        )
        db.insert_job(in_memory_db, apple_job)

        # Get Google jobs only
        google_jobs = db.get_all_active_jobs(in_memory_db, "google")
        assert len(google_jobs) == 1
        assert google_jobs[0].company == "google"

        # Get Apple jobs only
        apple_jobs = db.get_all_active_jobs(in_memory_db, "apple")
        assert len(apple_jobs) == 1
        assert apple_jobs[0].company == "apple"


class TestTimestamptzColumns:
    """End-to-end: scraper-side ISO 8601 strings must round-trip through
    timestamptz columns after migrations 0003 and 0004.

    The existing test_inserting_iso_string_works (test_migrations.py) proves
    psycopg2's implicit cast. This test proves the full upsert_job() path
    (Pydantic JobListing -> shared.database -> timestamptz column) works
    without changing the scraper-side str types.
    """

    def test_upsert_job_writes_iso_strings_to_timestamptz(
        self, in_memory_db, sample_job_listing
    ):
        from datetime import datetime

        db.upsert_job(in_memory_db, sample_job_listing)

        cursor = in_memory_db.cursor()
        cursor.execute(
            # last_seen_at comes off the job_freshness sidecar — the Unit 4
            # contract migration dropped job_listings' own copy.
            "SELECT created_at, first_seen_at, f.last_seen_at, "
            "pg_typeof(created_at) AS created_type "
            "FROM job_listings JOIN job_freshness f "
            "  ON f.source_id = job_listings.source_id AND f.id = job_listings.id "
            "WHERE job_listings.id = %s",
            (sample_job_listing.id,),
        )
        row = cursor.fetchone()
        assert row is not None

        # psycopg2 returns tz-aware datetimes from timestamptz columns.
        for col in ("created_at", "first_seen_at", "last_seen_at"):
            value = row[col]
            assert isinstance(value, datetime), f"{col} should be datetime, got {type(value)}"
            assert value.tzinfo is not None, f"{col} should be tz-aware"

        assert row["created_type"] == "timestamp with time zone"

    def test_get_all_active_jobs_returns_iso_string_timestamps(
        self, in_memory_db, sample_job_listing
    ):
        """get_all_active_jobs normalizes tz-aware datetimes from psycopg2
        back into ISO 8601 strings so the shared JobListing model (which
        types these fields as str) keeps validating. Without this test a
        refactor could regress the endpoint to emit datetime-repr strings
        that would still type-check as str but fail frontend parsing.
        """
        from datetime import datetime

        db.upsert_job(in_memory_db, sample_job_listing)

        jobs = db.get_all_active_jobs(in_memory_db, sample_job_listing.company)
        assert len(jobs) == 1
        job = jobs[0]

        for field in ("created_at", "first_seen_at", "last_seen_at"):
            value = getattr(job, field)
            assert isinstance(value, str), f"{field} must be str, got {type(value)}"
            parsed = datetime.fromisoformat(value)
            assert parsed.tzinfo is not None, f"{field} should round-trip as tz-aware"


class TestSourceScopedHelpersCrossSource:
    """Cross-source coverage for the source-scoped helpers in database.py.

    Each test seeds two jobs that share an `id` but differ in `source_id`,
    then runs a source-A operation and asserts source-B's row is untouched.
    A regression that drops `source_id = %s` from any of these helpers
    would clobber source B and these tests would fail.
    """

    SHARED_ID = "shared-id-7"

    def _seed_pair(self, conn):
        """Insert two jobs that share `id` but differ in `source_id`."""
        job_a = JobListing(
            id=self.SHARED_ID,
            title="Source A Role",
            company="acme",
            url="https://a.example/job",
            source_id="source_a",
            created_at="2024-01-15T10:00:00Z",
            first_seen_at="2024-01-15T10:00:00Z",
            last_seen_at="2024-01-15T10:00:00Z",
            consecutive_misses=0,
        )
        job_b = JobListing(
            id=self.SHARED_ID,
            title="Source B Role",
            company="acme",
            url="https://b.example/job",
            source_id="source_b",
            created_at="2024-01-15T10:00:00Z",
            first_seen_at="2024-01-15T10:00:00Z",
            last_seen_at="2024-01-15T10:00:00Z",
            consecutive_misses=0,
        )
        db.insert_job(conn, job_a)
        db.insert_job(conn, job_b)

    def test_update_last_seen_does_not_touch_other_source(self, in_memory_db):
        self._seed_pair(in_memory_db)
        # Read B's seeded value rather than assuming it. The AFTER INSERT trigger
        # seeds last_seen_at from now() (7a4c1e93b6d8), not from the model's
        # first_seen_at, so the literal it used to be compared against is no
        # longer the seed. What this test is about is that B does not MOVE.
        b_before = db.get_job_by_id(in_memory_db, "source_b", self.SHARED_ID)[
            "last_seen_at"
        ]
        new_ts = "2024-02-01T10:00:00Z"
        db.update_last_seen(in_memory_db, "source_a", [self.SHARED_ID], new_ts)

        a = db.get_job_by_id(in_memory_db, "source_a", self.SHARED_ID)
        b = db.get_job_by_id(in_memory_db, "source_b", self.SHARED_ID)
        assert _parse_ts(a["last_seen_at"]) == _parse_ts(new_ts)
        # Source B unchanged — and demonstrably not the value A was moved to.
        assert _parse_ts(b["last_seen_at"]) == _parse_ts(b_before)
        assert _parse_ts(b["last_seen_at"]) != _parse_ts(new_ts)

    def test_increment_consecutive_misses_does_not_touch_other_source(
        self, in_memory_db
    ):
        self._seed_pair(in_memory_db)
        db.increment_consecutive_misses(
            in_memory_db, "source_a", [self.SHARED_ID]
        )
        a = db.get_job_by_id(in_memory_db, "source_a", self.SHARED_ID)
        b = db.get_job_by_id(in_memory_db, "source_b", self.SHARED_ID)
        assert a["consecutive_misses"] == 1
        assert b["consecutive_misses"] == 0

    def test_mark_jobs_closed_does_not_touch_other_source(self, in_memory_db):
        self._seed_pair(in_memory_db)
        db.mark_jobs_closed(
            in_memory_db, "source_a", [self.SHARED_ID],
            "2024-02-01T10:00:00Z",
        )
        a = db.get_job_by_id(in_memory_db, "source_a", self.SHARED_ID)
        b = db.get_job_by_id(in_memory_db, "source_b", self.SHARED_ID)
        assert a["status"] == "CLOSED"
        assert b["status"] == "OPEN"
        assert b["closed_on"] is None

    def test_get_jobs_exceeding_miss_threshold_scopes_to_source(
        self, in_memory_db
    ):
        self._seed_pair(in_memory_db)
        # Push only source_b's misses above the threshold.
        db.increment_consecutive_misses(
            in_memory_db, "source_b", [self.SHARED_ID]
        )
        db.increment_consecutive_misses(
            in_memory_db, "source_b", [self.SHARED_ID]
        )

        # Querying source_a with threshold 1 should NOT see source_b's row.
        exceeded_a = db.get_jobs_exceeding_miss_threshold(
            in_memory_db, "source_a", [self.SHARED_ID], 1
        )
        assert exceeded_a == set()

        # Querying source_b finds it.
        exceeded_b = db.get_jobs_exceeding_miss_threshold(
            in_memory_db, "source_b", [self.SHARED_ID], 1
        )
        assert exceeded_b == {self.SHARED_ID}

    def test_reactivate_job_does_not_touch_other_source(self, in_memory_db):
        self._seed_pair(in_memory_db)
        # Close BOTH rows so we can prove reactivate only reopens source_a.
        db.mark_jobs_closed(
            in_memory_db, "source_a", [self.SHARED_ID],
            "2024-02-01T10:00:00Z",
        )
        db.mark_jobs_closed(
            in_memory_db, "source_b", [self.SHARED_ID],
            "2024-02-01T10:00:00Z",
        )

        db.reactivate_job(
            in_memory_db, "source_a", self.SHARED_ID,
            "2024-02-02T10:00:00Z",
        )

        a = db.get_job_by_id(in_memory_db, "source_a", self.SHARED_ID)
        b = db.get_job_by_id(in_memory_db, "source_b", self.SHARED_ID)
        assert a["status"] == "OPEN"
        assert a["closed_on"] is None
        assert b["status"] == "CLOSED"
        assert b["closed_on"] is not None

    def test_upsert_job_does_not_touch_other_source(self, in_memory_db):
        """ON CONFLICT (source_id, id) — upserting source_a must NOT
        overwrite source_b's row even though they share `id`."""
        self._seed_pair(in_memory_db)
        updated_a = JobListing(
            id=self.SHARED_ID,
            title="Source A Updated Title",
            company="acme",
            url="https://a.example/job",
            source_id="source_a",
            created_at="2024-01-15T10:00:00Z",
            first_seen_at="2024-01-15T10:00:00Z",
            last_seen_at="2024-03-01T10:00:00Z",
        )
        db.upsert_job(in_memory_db, updated_a)

        a = db.get_job_by_id(in_memory_db, "source_a", self.SHARED_ID)
        b = db.get_job_by_id(in_memory_db, "source_b", self.SHARED_ID)
        assert a["title"] == "Source A Updated Title"
        # Source B's title untouched.
        assert b["title"] == "Source B Role"

    def test_insert_jobs_batch_does_not_touch_other_source(self, in_memory_db):
        """ON CONFLICT (source_id, id) DO NOTHING — re-inserting source_a's
        row is a no-op, but inserting source_a with a new `id` succeeds
        independently of source_b's id space."""
        self._seed_pair(in_memory_db)

        # Re-insert source_a with the shared id (should be a no-op skip)
        # and a brand-new source_a id (should land). Source B untouched.
        new_a_id = "new-source-a-only"
        batch = [
            JobListing(
                id=self.SHARED_ID,  # collides with existing (source_a, shared)
                title="Should NOT overwrite source_a's existing row",
                company="acme",
                url="https://a.example/job-collide",
                source_id="source_a",
                created_at="2024-01-15T10:00:00Z",
                first_seen_at="2024-01-15T10:00:00Z",
                last_seen_at="2024-01-15T10:00:00Z",
            ),
            JobListing(
                id=new_a_id,
                title="Brand new source_a row",
                company="acme",
                url="https://a.example/new",
                source_id="source_a",
                created_at="2024-01-15T10:00:00Z",
                first_seen_at="2024-01-15T10:00:00Z",
                last_seen_at="2024-01-15T10:00:00Z",
            ),
        ]
        inserted = db.insert_jobs_batch(in_memory_db, batch)
        assert inserted == 1, (
            f"expected 1 actual insert (1 skip + 1 new), got {inserted}"
        )

        a_shared = db.get_job_by_id(in_memory_db, "source_a", self.SHARED_ID)
        a_new = db.get_job_by_id(in_memory_db, "source_a", new_a_id)
        b_shared = db.get_job_by_id(in_memory_db, "source_b", self.SHARED_ID)
        b_new = db.get_job_by_id(in_memory_db, "source_b", new_a_id)
        assert a_shared["title"] == "Source A Role"  # not clobbered
        assert a_new is not None
        assert b_shared["title"] == "Source B Role"  # untouched
        assert b_new is None  # source_b never had this id


class TestActiveJobIdsCrossSource:
    """Cross-source coverage for get_active_job_ids / count_active_jobs.

    Two sources can share a `company` post composite-PK. Without source_id
    scoping, a multi-source-per-company setup would silently miscount and
    miss-route the consecutive-misses lifecycle.
    """

    def test_get_active_job_ids_scopes_to_source(self, in_memory_db):
        # Same `company`, different `source_id`. Each source contributes
        # its own id space to the company.
        for i, sid in enumerate(("source_a", "source_b")):
            job = JobListing(
                id=f"only-in-{sid}",
                title=f"{sid} role",
                company="acme",
                url=f"https://{sid}.example/job",
                source_id=sid,
                created_at="2024-01-15T10:00:00Z",
                first_seen_at="2024-01-15T10:00:00Z",
                last_seen_at="2024-01-15T10:00:00Z",
            )
            db.insert_job(in_memory_db, job)

        a_ids = db.get_active_job_ids(in_memory_db, "source_a", "acme")
        b_ids = db.get_active_job_ids(in_memory_db, "source_b", "acme")
        assert a_ids == {"only-in-source_a"}
        assert b_ids == {"only-in-source_b"}

    def test_count_active_jobs_scopes_to_source(self, in_memory_db):
        for i in range(3):
            db.insert_job(
                in_memory_db,
                JobListing(
                    id=f"a-{i}",
                    title="t",
                    company="acme",
                    url="https://a.example/job",
                    source_id="source_a",
                    created_at="2024-01-15T10:00:00Z",
                    first_seen_at="2024-01-15T10:00:00Z",
                    last_seen_at="2024-01-15T10:00:00Z",
                ),
            )
        db.insert_job(
            in_memory_db,
            JobListing(
                id="b-0",
                title="t",
                company="acme",
                url="https://b.example/job",
                source_id="source_b",
                created_at="2024-01-15T10:00:00Z",
                first_seen_at="2024-01-15T10:00:00Z",
                last_seen_at="2024-01-15T10:00:00Z",
            ),
        )

        assert db.count_active_jobs(in_memory_db, "source_a", "acme") == 3
        assert db.count_active_jobs(in_memory_db, "source_b", "acme") == 1


class TestSourceScopedHelpersRejectEmptySource:
    """Lock the empty-source_id ValueError contract added in pass 2.

    Three representative shapes — SELECT, bulk-UPDATE, single-row. Future
    refactors that catch ValueError upstream or weaken `if not source_id`
    to `is None` would re-open the silent `WHERE source_id = ''` no-op
    surface that pass-1's divergence WARN was only a backstop for.
    """

    def test_get_active_job_ids_rejects_empty_source_id(self, in_memory_db):
        # SELECT-shape guard.
        with pytest.raises(ValueError, match="source_id"):
            db.get_active_job_ids(in_memory_db, "", "google")

    def test_update_last_seen_rejects_empty_source_id(self, in_memory_db):
        # Bulk-UPDATE-shape guard.
        with pytest.raises(ValueError, match="source_id"):
            db.update_last_seen(
                in_memory_db, "", ["job-001"], "2024-01-15T10:00:00Z"
            )

    def test_get_job_by_id_rejects_empty_source_id(self, in_memory_db):
        # Single-row-shape guard.
        with pytest.raises(ValueError, match="source_id"):
            db.get_job_by_id(in_memory_db, "", "job-001")


class TestListEnabledEightfoldCompanies:
    """Lock the contract of the Eightfold fan-out's company-discovery helper.

    Failure modes the helper has to defend against:
      - other ATSes returning rows (e.g. ashby with the same id pattern)
      - disabled rows being deferred to anyway
      - provider_config not being deserialized into a dict (psycopg2 cursor
        must return it via the RealDictCursor adapter so we get a dict, not
        a string)
      - ordering not being deterministic across cron ticks (queue payload
        ordering changing would make debugging harder; ORDER BY id is the
        contract)
    """

    def _seed_company(
        self,
        conn,
        company_id: str,
        *,
        ats: str = "eightfold",
        enabled: bool = True,
        provider_config: dict | None = None,
    ) -> None:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO companies (id, display_name, ats, board_token, enabled, "
            "provider_config) "
            "VALUES (%s, %s, %s, %s, %s, CAST(%s AS JSONB))",
            (
                company_id,
                company_id.title(),
                ats,
                company_id,
                enabled,
                json.dumps(provider_config or {}),
            ),
        )
        conn.commit()

    def test_returns_only_enabled_eightfold_rows(self, in_memory_db):
        # Mix of eightfold (enabled + disabled), ashby, greenhouse.
        self._seed_company(
            in_memory_db, "netflix",
            provider_config={
                "tenant_host": "explore.jobs.netflix.net",
                "domain": "netflix.com",
            },
        )
        self._seed_company(
            in_memory_db, "disabled_ef", enabled=False,
            provider_config={"tenant_host": "x.eightfold.ai", "domain": "x.com"},
        )
        self._seed_company(in_memory_db, "ashby_co", ats="ashby")
        self._seed_company(in_memory_db, "gh_co", ats="greenhouse")

        rows = db.list_enabled_eightfold_companies(in_memory_db)
        assert len(rows) == 1
        assert rows[0]["id"] == "netflix"
        assert rows[0]["board_token"] == "netflix"
        # provider_config must be a dict (deserialized), not a JSON string.
        assert isinstance(rows[0]["provider_config"], dict)
        assert rows[0]["provider_config"]["tenant_host"] == "explore.jobs.netflix.net"
        assert rows[0]["provider_config"]["domain"] == "netflix.com"

    def test_order_by_id_deterministic(self, in_memory_db):
        # Insert in non-alphabetical order; helper must return alphabetical.
        for cid in ("zebra", "apple", "mango"):
            self._seed_company(
                in_memory_db, cid,
                provider_config={
                    "tenant_host": f"{cid}.eightfold.ai",
                    "domain": f"{cid}.com",
                },
            )
        rows = db.list_enabled_eightfold_companies(in_memory_db)
        assert [r["id"] for r in rows] == ["apple", "mango", "zebra"]

    def test_no_eightfold_rows_returns_empty(self, in_memory_db):
        self._seed_company(in_memory_db, "ashby_only", ats="ashby")
        assert db.list_enabled_eightfold_companies(in_memory_db) == []

class TestDenormalizedDetailsColumns:
    """The two ``details`` sub-fields the ``/api/jobs`` list path serves are
    written as real columns, not read back out of the JSONB.

    This is the write half of a two-part contract: ``api/services/database.py``'s
    ``_LIST_COLUMNS`` builds the response's ``details`` object from
    ``experience_level`` / ``is_remote_eligible`` *columns* so it never detoasts
    the ~10 KB ``details`` value (2026-07-13 outage). If the write path stops
    filling a column, the read path serves a silent NULL.

    Neither column has any other writer: every scraper and every backend ATS
    fetch task funnels through ``upsert_jobs_batch`` / ``upsert_job`` /
    ``insert_job``, so these cases cover all of them.
    """

    @staticmethod
    def _columns(conn, job):
        cursor = conn.cursor()
        cursor.execute(
            "SELECT experience_level, is_remote_eligible"
            " FROM job_listings WHERE source_id = %s AND id = %s",
            (job.source_id, job.id),
        )
        return cursor.fetchone()

    @staticmethod
    def _with_level(job, experience_level):
        moved = job.model_copy(deep=True)
        moved.details = {**job.details, "experience_level": experience_level}
        return moved

    def test_insert_job_denormalizes_the_sub_fields(self, in_memory_db, sample_job_listing):
        db.insert_job(in_memory_db, sample_job_listing)

        row = self._columns(in_memory_db, sample_job_listing)
        assert row["experience_level"] == "Mid-level"
        assert row["is_remote_eligible"] is False

    def test_upsert_jobs_batch_denormalizes_the_sub_fields(self, in_memory_db, sample_job_listing):
        job = self._with_level(sample_job_listing, "Senior")

        db.upsert_jobs_batch(in_memory_db, [job])

        assert self._columns(in_memory_db, job)["experience_level"] == "Senior"

    def test_upsert_job_denormalizes_the_sub_fields(self, in_memory_db, sample_job_listing):
        job = self._with_level(sample_job_listing, "Staff")

        db.upsert_job(in_memory_db, job)

        assert self._columns(in_memory_db, job)["experience_level"] == "Staff"

    def test_upsert_refreshes_the_sub_fields_when_the_board_moves_a_role(
        self, in_memory_db, sample_job_listing
    ):
        """A re-scrape must carry a changed value through, not leave the first one
        frozen — ``experience_level`` is in the ON CONFLICT SET list for the same
        reason ``title`` and ``location`` are."""
        db.upsert_jobs_batch(in_memory_db, [self._with_level(sample_job_listing, "Senior")])

        moved = self._with_level(sample_job_listing, "Staff")
        db.upsert_jobs_batch(in_memory_db, [moved])

        assert self._columns(in_memory_db, moved)["experience_level"] == "Staff"

    def test_a_board_with_no_experience_level_writes_null_not_empty_string(
        self, in_memory_db, sample_job_listing
    ):
        """A board that publishes no seniority must land NULL, not ''."""
        stripped = sample_job_listing.model_copy(deep=True)
        stripped.details = {
            k: v for k, v in sample_job_listing.details.items() if k != "experience_level"
        }

        db.upsert_jobs_batch(in_memory_db, [stripped])

        assert self._columns(in_memory_db, stripped)["experience_level"] is None


class TestUpsertResetsNormalizationOnLocationChange:
    """A job's location TAGS are derived from `job_listings.location`, but nothing
    re-derived them when a board changed that text: `scan_unnormalized` only
    selects `normalization_status IS NULL`, so a job normalized once kept its old
    tags forever. A role reposted from "Remote" to "Washington DC" silently kept
    its Remote tags. Prod has 215 OPEN jobs that are 'done' yet whose current
    location has no alias row -- the fingerprint of exactly this drift.
    """

    @staticmethod
    def _set_status(conn, job, status):
        cur = conn.cursor()
        cur.execute(
            "UPDATE job_listings SET normalization_status = %s "
            "WHERE source_id = %s AND id = %s",
            (status, job.source_id, job.id),
        )
        conn.commit()

    @staticmethod
    def _status(conn, job):
        row = db.get_job_by_id(conn, job.source_id, job.id)
        return row["normalization_status"]

    @staticmethod
    def _same_job_at(sample, location):
        return JobListing(
            id=sample.id,
            title=sample.title,
            company=sample.company,
            location=location,
            url=sample.url,
            source_id=sample.source_id,
            details=sample.details,
            created_at=sample.created_at,
            first_seen_at=sample.first_seen_at,
            last_seen_at=sample.last_seen_at,
        )

    def test_changed_location_clears_status(self, in_memory_db, sample_job_listing):
        job = self._same_job_at(sample_job_listing, "Remote")
        db.insert_job(in_memory_db, job)
        self._set_status(in_memory_db, job, "done")

        db.upsert_job(in_memory_db, self._same_job_at(sample_job_listing, "Washington DC"))

        assert self._status(in_memory_db, job) is None, (
            "a changed location must hand the job back to the safety-net scan"
        )

    def test_unchanged_location_preserves_status(self, in_memory_db, sample_job_listing):
        """An unconditional reset would re-normalize every OPEN row on every
        scrape cycle -- tens of thousands of needless Haiku calls."""
        job = self._same_job_at(sample_job_listing, "Remote")
        db.insert_job(in_memory_db, job)
        self._set_status(in_memory_db, job, "done")

        db.upsert_job(in_memory_db, self._same_job_at(sample_job_listing, "Remote"))

        assert self._status(in_memory_db, job) == "done"

    def test_other_fields_changing_does_not_clear_status(self, in_memory_db, sample_job_listing):
        job = self._same_job_at(sample_job_listing, "Remote")
        db.insert_job(in_memory_db, job)
        self._set_status(in_memory_db, job, "done")

        retitled = self._same_job_at(sample_job_listing, "Remote")
        retitled.title = "Staff Software Engineer"
        db.upsert_job(in_memory_db, retitled)

        assert self._status(in_memory_db, job) == "done"

    def test_null_to_value_counts_as_a_change(self, in_memory_db, sample_job_listing):
        """IS DISTINCT FROM, not <> -- a NULL comparison with <> yields NULL, so
        the CASE would fall through and the stale tags would survive."""
        job = self._same_job_at(sample_job_listing, None)
        db.insert_job(in_memory_db, job)
        self._set_status(in_memory_db, job, "failed")

        db.upsert_job(in_memory_db, self._same_job_at(sample_job_listing, "Austin, TX"))

        assert self._status(in_memory_db, job) is None

    def test_value_to_null_counts_as_a_change(self, in_memory_db, sample_job_listing):
        job = self._same_job_at(sample_job_listing, "Austin, TX")
        db.insert_job(in_memory_db, job)
        self._set_status(in_memory_db, job, "done")

        db.upsert_job(in_memory_db, self._same_job_at(sample_job_listing, None))

        assert self._status(in_memory_db, job) is None

    def test_batch_path_resets_too(self, in_memory_db, sample_job_listing):
        """upsert_jobs_batch shares _UPSERT_ON_CONFLICT, so it must behave the
        same -- the ATS fetch tasks go through the batch path, not upsert_job."""
        job = self._same_job_at(sample_job_listing, "Remote")
        db.insert_job(in_memory_db, job)
        self._set_status(in_memory_db, job, "done")

        db.upsert_jobs_batch(
            in_memory_db, [self._same_job_at(sample_job_listing, "Seattle, WA")]
        )

        assert self._status(in_memory_db, job) is None

    def test_whitespace_and_case_noise_does_not_reset(self, in_memory_db, sample_job_listing):
        """Comparing raw bytes would make this a treadmill.

        The pipeline keys its cache on normalize_string(), which lowercases and
        collapses whitespace runs -- so these spellings resolve to the SAME
        alias and re-normalizing yields byte-identical tags. Prod already carries
        such pairs ('San Francisco' / 'San Francisco '). A byte comparison would
        flip normalization_status on every scrape cycle for those jobs, and they
        would permanently occupy the safety-net scan window.
        """
        job = self._same_job_at(sample_job_listing, "San Francisco")
        db.insert_job(in_memory_db, job)
        self._set_status(in_memory_db, job, "done")

        for noisy in ["San Francisco ", " San Francisco", "san francisco",
                      "SAN FRANCISCO", "San  Francisco"]:
            db.upsert_job(in_memory_db, self._same_job_at(sample_job_listing, noisy))
            assert self._status(in_memory_db, job) == "done", (
                f"{noisy!r} differs from 'San Francisco' only in case/whitespace; "
                f"it normalizes to the same alias key, so it must not re-normalize"
            )

    def test_a_real_change_still_resets_despite_the_normalizing(self, in_memory_db, sample_job_listing):
        job = self._same_job_at(sample_job_listing, "San Francisco")
        db.insert_job(in_memory_db, job)
        self._set_status(in_memory_db, job, "done")

        db.upsert_job(in_memory_db, self._same_job_at(sample_job_listing, "San Francisco, CA"))
        assert self._status(in_memory_db, job) is None
