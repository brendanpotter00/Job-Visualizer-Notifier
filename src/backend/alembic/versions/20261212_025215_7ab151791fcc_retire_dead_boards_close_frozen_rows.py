"""retire xai, cursor and corma; close frozen rows on emptied boards

Revision ID: 7ab151791fcc
Revises: 70cb6d92fe4e
Create Date: 2026-12-12 02:52:15.000000+00:00

Hand-written data migration (the documented exception to the autogenerate-only
rule). No schema change: UPDATEs against ``companies`` and ``job_listings``
only.

Part 1: soft-disable three companies with no supported board
------------------------------------------------------------
Soft-disable, not delete: the unity3d / console / yutori / accomplish precedent
(``a7c31d9e0b46``, ``7e2c9a4b51df``, ``7e81b9662cf0``, ``ada19ecb6f55``).
``enabled = FALSE`` drops a company from the worker fan-out and hides its rows
from every public read. ``ats`` / ``board_token`` and its job rows are not
touched, so ``downgrade()`` restores it as-is.

- ``xai``: greenhouse/xai has returned 404 since 2026-12-01 (last good scrape
  01:03Z). Its roles now sit on greenhouse/spacex, which is already tracked, so
  repointing would duplicate every job.
- ``cursor``: ashby/cursor has returned 404 since 2026-11-30 (last good scrape
  23:31Z). cursor.com says "Cursor is now Grok Build", with no open positions;
  the roles also moved to greenhouse/spacex.
- ``corma``: its Ashby board has never listed a job (0 rows, 0 non-empty runs
  since it was added on 2026-10-22). It hires on Welcome to the Jungle, which
  is not a supported ATS.

Part 2: close frozen OPEN rows, keep the company enabled
--------------------------------------------------------
``spotify`` (lever_api), ``zed`` and ``openevidence`` (ashby_api) emptied their
boards. The ``empty_scrape`` guard then latched, and a latched run writes
nothing, so their OPEN rows froze: still shown as open, never closed. Every
frozen posting URL checked returns 404.

- ``spotify``: Lever board is 200 with ``[]`` since 2026-12-09T06:00Z (layoff
  announcement that day); lifeatspotify.com also lists 0 jobs.
- ``zed``: 2 -> 0 at 2026-12-01T00:34Z. zed.dev/jobs: "No job listings open".
- ``openevidence``: 4 -> 0 at 2026-11-30T21:34Z. Its board page is 404.

Closing them makes ``active = 0``, so the guard cannot latch again, and any
repost flows in through the normal upsert (which sets ``status='OPEN'`` and
``closed_on = NULL``). The companies stay enabled for exactly that reason.

This mirrors the scraper's own close (``mark_jobs_closed``): it sets only
``status`` and ``closed_on``. ``job_freshness`` is left alone, as that path
leaves it.

- ``closed_on`` is a FIXED per-company sentinel, the board's real drain time
  (the first ``empty_scrape`` run, rounded down to the minute). Each one is
  later than that company's MAX(closed_on) in prod on 2026-12-12 (spotify
  2026-12-08T12:30:20Z, openevidence 2026-11-30T18:34:03Z, zed none), so
  ``downgrade()`` re-opens exactly the rows this migration closed.
- The close is scoped by company AND source_id AND status='OPEN', AND skips any
  row a scrape has seen at or after the drain (``job_freshness.last_seen_at``).
  A latched run never re-stamps ``last_seen_at``, so every frozen row is older
  than the drain. A row seen later is a real repost and stays OPEN, even if the
  company reposts before this deploys.

Expected prod rowcounts (read-only query, 2026-12-12; logged, not asserted)
---------------------------------------------------------------------------
- 3 ``companies`` rows disabled (xai: 298 OPEN rows hidden, cursor: 85, corma: 0)
- spotify 104, zed 2, openevidence 6 ``job_listings`` rows closed

Frontend counterpart in the same PR: xai, cursor and corma removed from
``companies.ts`` + ``COMPANY_IDS``, the demo jobs and landing page lists, their
logos, curated profiles and company-category memberships.
"""
import logging
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


logger = logging.getLogger("alembic.runtime.migration")


revision: str = '7ab151791fcc'
down_revision: Union[str, None] = '70cb6d92fe4e'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


DISABLED = [
    {'id': 'xai', 'reason': 'greenhouse/xai 404; roles moved to greenhouse/spacex'},
    {'id': 'cursor', 'reason': 'ashby/cursor 404; now Grok Build, roles on greenhouse/spacex'},
    {'id': 'corma', 'reason': 'Ashby board never listed a job; hires on an unsupported ATS'},
]

# Fixed sentinel per company, NOT now(): the board's drain time.
FROZEN = [
    {'id': 'spotify', 'source_id': 'lever_api', 'closed_on': '2026-12-09T06:00:00+00:00'},
    {'id': 'zed', 'source_id': 'ashby_api', 'closed_on': '2026-12-01T00:34:00+00:00'},
    {'id': 'openevidence', 'source_id': 'ashby_api', 'closed_on': '2026-11-30T21:34:00+00:00'},
]


def upgrade() -> None:
    bind = op.get_bind()
    # Rowcounts are logged, not asserted: a no-op is legitimate on a fresh DB
    # or a re-run, but every statement reports what it touched.
    for row in DISABLED:
        res = bind.execute(
            sa.text("UPDATE companies SET enabled = FALSE WHERE id = :id"),
            {'id': row['id']},
        )
        if res.rowcount == 0:
            logger.warning("deactivate: no companies row matched id=%s", row['id'])
        else:
            logger.info("deactivate: %s enabled=FALSE (%s)", row['id'], row['reason'])

    close_frozen = sa.text(
        "UPDATE job_listings j SET status = 'CLOSED', "
        "closed_on = CAST(:closed_on AS timestamptz) "
        "WHERE j.company = :id AND j.source_id = :source_id AND j.status = 'OPEN' "
        "AND NOT EXISTS ("
        "  SELECT 1 FROM job_freshness f"
        "  WHERE f.source_id = j.source_id AND f.id = j.id"
        "  AND f.last_seen_at >= CAST(:closed_on AS timestamptz))"
    )
    for row in FROZEN:
        res = bind.execute(
            close_frozen,
            {'id': row['id'], 'source_id': row['source_id'], 'closed_on': row['closed_on']},
        )
        logger.info(
            "close: %d frozen OPEN %s rows for %s (closed_on=%s)",
            res.rowcount, row['source_id'], row['id'], row['closed_on'],
        )


def downgrade() -> None:
    # The sentinel match keeps the re-open surgical: rows closed by a real
    # scrape stay CLOSED.
    bind = op.get_bind()
    reopen = sa.text(
        "UPDATE job_listings SET status = 'OPEN', closed_on = NULL "
        "WHERE company = :id AND source_id = :source_id AND status = 'CLOSED' "
        "AND closed_on = CAST(:closed_on AS timestamptz)"
    )
    for row in FROZEN:
        bind.execute(
            reopen,
            {'id': row['id'], 'source_id': row['source_id'], 'closed_on': row['closed_on']},
        )
    for row in DISABLED:
        bind.execute(
            sa.text("UPDATE companies SET enabled = TRUE WHERE id = :id"),
            {'id': row['id']},
        )
