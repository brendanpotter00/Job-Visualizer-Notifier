"""Run every migration on an empty database, then fill it with the jobs of a sample.

Without a sample it stays as the migrations leave it: companies and labels, no jobs.

Runs with the backend code of ``main``, the code that gave these jobs their labels
and places. What a branch changes is applied later, by ``prepare.py``.

The column lists here are matched against the database: a column the schema no
longer has is skipped and reported, never an error and never silent.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

import psycopg2
from psycopg2 import sql
from psycopg2.extensions import cursor as Cursor
from psycopg2.extras import execute_values

from api import migrations
from api.config import settings
from api.migrations import apply_alembic_migrations
from api.services.decider.labels import Rubric
from api.services.location_normalization import normalize_string

from . import migration_log
from .sample import read
from .stack_app import check_hosting, check_settings
from .template import PREFIX as TEMPLATE_PREFIX

# A company the migrations do not know has no board address we could fetch.
NO_BOARD = "local-sample"
# The site does not say how sure the labeller was. High enough for the email digest.
ASSUMED_CONFIDENCE = 0.95

Row = dict[str, Any]
Place = tuple[str | None, ...]


class EmptyLoad(Exception):
    """The sample produced a database nobody can test anything with."""


class Loader:
    def __init__(self, cur: Cursor) -> None:
        self._cur = cur
        self.skipped_columns: set[str] = set()

    def load(self, sample: dict[str, Any]) -> dict[str, Any]:
        """Returns the report that ``./local status`` shows."""
        jobs = sample["jobs"]
        added = self._companies(sample["companies"], jobs)
        self._jobs(jobs)
        self._settings(sample["settings"])
        self._places(jobs)
        counts = self._counts()
        empty = [name for name, count in counts.items() if not count]
        if empty:
            raise EmptyLoad(f"the sample loaded no {', '.join(empty)}")
        return {
            "counts": counts,
            "added_companies": added,
            "skipped_columns": sorted(self.skipped_columns),
        }

    def _insert(self, table: str, rows: Iterable[Row]) -> None:
        rows = list(rows)
        if not rows:
            return
        known = self._columns(table)
        self.skipped_columns |= {f"{table}.{name}" for name in rows[0] if name not in known}
        names = [name for name in rows[0] if name in known]
        if not names:
            return
        execute_values(
            self._cur,
            sql.SQL("INSERT INTO {} ({}) VALUES %s ON CONFLICT DO NOTHING").format(
                sql.Identifier(table), sql.SQL(", ").join(map(sql.Identifier, names))
            ),
            [[row[name] for name in names] for row in rows],
            page_size=1000,
        )

    def _columns(self, table: str) -> set[str]:
        self._cur.execute(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = current_schema() AND table_name = %s",
            (table,),
        )
        return {name for (name,) in self._cur.fetchall()}

    def _companies(self, companies: list[Row], jobs: list[Row]) -> list[str]:
        self._cur.execute("SELECT id FROM companies")
        migrated = {company for (company,) in self._cur.fetchall()}
        rows = {
            company["id"]: {
                "id": company["id"],
                "display_name": company["displayName"],
                "ats": company["ats"],
                "board_token": NO_BOARD,
                "blurb": company.get("blurb"),
                "accomplishment": company.get("accomplishment"),
            }
            for company in companies
        }
        missing = sorted(set(rows) - migrated)
        self._insert("companies", (rows[company] for company in missing))
        # The app itself adds the scraped ones when it starts (companies_seed.py).
        return [company for company in missing if rows[company]["ats"] != "script"]

    def _jobs(self, jobs: list[Row]) -> None:
        self._insert(
            "job_listings",
            (
                {
                    "id": job["id"],
                    "title": job["title"],
                    "company": job["company"],
                    "location": job["location"],
                    "url": job["url"],
                    "source_id": job["sourceId"],
                    "details": job["details"] or "{}",
                    "posted_on": job["postedOn"],
                    "created_at": job["createdAt"],
                    "closed_on": job["closedOn"],
                    "status": job["status"],
                    "first_seen_at": job["firstSeenAt"],
                    "details_scraped": job["detailsScraped"],
                    "normalization_status": "done" if job["locations"] else "failed",
                    "enrichment_status": job["enrichmentStatus"],
                    "enrichment_category": job["category"],
                    "enrichment_level": job["level"],
                    "enrichment_subcategories": job["subcategories"],
                }
                for job in jobs
            ),
        )
        self._insert(
            "job_enrichment",
            (
                {
                    "source_id": job["sourceId"],
                    "job_listing_id": job["id"],
                    # Not public either, so assume main's: it is the code running now.
                    "taxonomy_version": Rubric.load().provenance,
                    "classify_confidence": ASSUMED_CONFIDENCE,
                    "subcategory_confidence": ASSUMED_CONFIDENCE,
                }
                for job in jobs
                if job["enrichmentStatus"] == "done"
            ),
        )
        # A trigger wrote these rows with today's date.
        execute_values(
            self._cur,
            "UPDATE job_freshness f SET last_seen_at = v.seen::timestamptz"
            " FROM (VALUES %s) v (source_id, id, seen)"
            " WHERE f.source_id = v.source_id AND f.id = v.id",
            [(job["sourceId"], job["id"], job["lastSeenAt"]) for job in jobs],
            page_size=1000,
        )

    def _settings(self, switches: dict[str, Any]) -> None:
        """The owner's switches, so the app shows what the live site shows."""
        self._insert(
            "app_settings",
            (
                {
                    "key": re.sub("[A-Z]", lambda capital: "_" + capital[0].lower(), name),
                    "value": json.dumps(value),
                }
                for name, value in switches.items()
            ),
        )

    def _places(self, jobs: list[Row]) -> None:
        """Places, which job is where, and the answers the location task looks up
        before it would ask the paid model."""
        places: dict[Place, str] = {
            _place(spot): spot["canonicalName"] for job in jobs for spot in job["locations"]
        }
        self._insert(
            "locations",
            (
                dict(zip(("kind", "city", "region", "country", "remote_scope"), place, strict=True))
                | {"canonical_name": name}
                for place, name in places.items()
            ),
        )
        self._cur.execute("SELECT id, kind, city, region, country, remote_scope FROM locations")
        ids: dict[Place, Any] = {tuple(place): place_id for place_id, *place in self._cur.fetchall()}
        self._insert(
            "job_locations",
            (
                {
                    "job_listing_id": job["id"],
                    "normalized_location_id": ids[_place(spot)],
                    "is_primary": spot["isPrimary"],
                }
                for job in jobs
                for spot in job["locations"]
            ),
        )
        answers = answers_by_text(jobs)
        self._insert(
            "location_aliases",
            ({"raw_text": text, "source": "llm", "confidence": ASSUMED_CONFIDENCE} for text in answers),
        )
        self._insert(
            "alias_locations",
            (
                {"raw_text": text, "normalized_location_id": ids[place], "position": position}
                for text, answer in answers.items()
                for position, place in enumerate(answer)
            ),
        )

    def _counts(self) -> dict[str, int]:
        counts = {}
        for name, query in {
            "open jobs": "SELECT count(*) FROM job_listings WHERE status = 'OPEN'",
            "categories": "SELECT count(DISTINCT enrichment_category) FROM job_listings",
            "companies": "SELECT count(*) FROM companies WHERE enabled",
            "places": "SELECT count(*) FROM locations",
            "known place texts": "SELECT count(*) FROM location_aliases",
        }.items():
            self._cur.execute(query)
            row = self._cur.fetchone()
            counts[name] = int(row[0]) if row else 0
        return counts


def answers_by_text(jobs: Iterable[Row]) -> dict[str, Sequence[Place]]:
    """Job text -> its places, primary first. Where jobs with the same text
    disagree, the answer most of them have."""
    votes: dict[str, Counter[Sequence[Place]]] = defaultdict(Counter)
    for job in jobs:
        if job["locations"] and (job["location"] or "").strip():
            primary_first = sorted(job["locations"], key=lambda spot: not spot["isPrimary"])
            answer = tuple(dict.fromkeys(map(_place, primary_first)))
            votes[normalize_string(job["location"])][answer] += 1
    return {text: answers.most_common(1)[0][0] for text, answers in votes.items()}


def _place(spot: Row) -> Place:
    return (spot["kind"], spot["city"], spot["region"], spot["country"], spot["remoteScope"])


def main(file: str | None) -> None:
    check_hosting(os.environ)
    check_settings(settings, prefix=TEMPLATE_PREFIX)
    apply_alembic_migrations(settings.database_url)
    versions = Path(migrations.__file__).parents[1] / "alembic" / "versions"
    migration_log.note(settings.database_url, versions)
    if file is None:
        print("{}")
        return
    sample = read(Path(file))
    conn = psycopg2.connect(settings.database_url)
    try:
        with conn, conn.cursor() as cur:
            report = Loader(cur).load(sample)
    finally:
        conn.close()
    about = {name: sample.get(name) for name in ("source", "fetched_at", "main_commit")}
    print(json.dumps(about | report))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else None)
