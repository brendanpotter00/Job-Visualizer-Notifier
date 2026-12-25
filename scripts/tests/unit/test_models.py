"""
Unit tests for Pydantic models (shared/models.py)
"""


import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from shared.models import JobListing, ScrapeRun


class TestJobListing:
    """Tests for JobListing Pydantic model"""


    def test_job_listing_defaults(self):
        """Verify default values (status='OPEN', consecutive_misses=0)"""
        job = JobListing(
            id="test-001",
            title="Test Job",
            company="google",
            url="https://example.com/job",
            source_id="test_scraper",
            created_at="2024-01-15T10:30:00Z",
            first_seen_at="2024-01-15T10:30:00Z",
            last_seen_at="2024-01-15T10:30:00Z"
        )

        # Verify defaults
        assert job.status == "OPEN"
        assert job.consecutive_misses == 0
        assert job.has_matched is False
        assert job.details_scraped is False
        assert job.details == {}
        assert job.ai_metadata == {}


class TestScrapeRun:
    """Tests for ScrapeRun Pydantic model"""


    def test_scrape_run_defaults(self):
        """Verify default counters are 0"""
        run = ScrapeRun(
            run_id="test-run-002",
            company="google",
            started_at="2024-01-15T10:30:00Z",
            mode="full"
        )

        assert run.jobs_seen == 0
        assert run.new_jobs == 0
        assert run.closed_jobs == 0
        assert run.details_fetched == 0
        assert run.error_count == 0
        assert run.completed_at is None
