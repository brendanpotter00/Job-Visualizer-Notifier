"""A full scrape adds jobs and leaves stored ones alone, unless asked to rewrite them."""

import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent.parent.parent))

from scripts import run_scraper
from scripts.shared import database as db
from scripts.shared.constants import SourceId
from scripts.shared.models import JobListing

NOW = "2026-08-26T12:00:00Z"


class _OneJob:
    """A scraper whose parser was changed between two runs."""

    title = "Engineer"

    def __init__(self, **_):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass

    async def scrape_all_queries(self, _max_jobs):
        return [{"id": "1"}]

    def transform_to_job_model(self, job_data):
        return JobListing(
            id=job_data["id"], title=self.title, company="google", url="https://example.com/1",
            source_id=SourceId.GOOGLE, created_at=NOW, first_seen_at=NOW, last_seen_at=NOW,
        )


@pytest.mark.parametrize(("update_existing", "stored"), [(False, "Engineer"), (True, "Chef")])
def test_a_stored_job_is_rewritten_only_when_asked(postgres_db, monkeypatch, update_existing, stored):
    monkeypatch.setattr(run_scraper, "apply_alembic_migrations", lambda _: None)
    monkeypatch.setitem(run_scraper.SCRAPER_CLASSES, "google", _OneJob)
    args = SimpleNamespace(
        company="google", db_url=os.environ["DATABASE_URL"],
        headless=True, detail_scrape=False, incremental=False, max_jobs=5,
        update_existing=update_existing,
    )
    for title in ("Engineer", "Chef"):
        monkeypatch.setattr(_OneJob, "title", title)
        asyncio.run(run_scraper.run_database_mode(args))

    assert db.get_job_by_id(postgres_db, SourceId.GOOGLE, "1")["title"] == stored
