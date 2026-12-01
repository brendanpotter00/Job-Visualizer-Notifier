"""soft-disable a retired job board detected by scraper-health-watch on 2026-12-01

Revision ID: 9501de90b0e8
Revises: 0b546c556b05
Create Date: 2026-12-01 02:03:36

Hand-written data migration (the documented exception to the autogenerate-only
rule). No schema change — UPDATEs against ``companies`` / ``job_listings`` only,
so ``scripts/tests/integration/test_alembic_parity.py`` and ``db_models.py`` are
untouched.

Why
---
cursor (ashby/cursor): the Ashby posting API returns HTTP 404 for
``api.ashbyhq.com/posting-api/job-board/cursor`` since ~2026-12-01T00:02Z
(it served 85 jobs until 2026-11-30T23:31Z). cursor.com/careers now shows
"No open positions at this time." with no ATS links, under a site-wide banner
"Cursor is now Grok Build". No successor board was found on any supported ATS
(ashby/greenhouse/lever cursor+anysphere all 404; gem/anysphere 200 but []).
Affirmative "gone" evidence, so the company is soft-disabled (unity3d
precedent), not repointed.

Verified live API results at authoring time (2026-12-01)
----------------------------------------------------------
- https://api.ashbyhq.com/posting-api/job-board/cursor -> 404
- https://api.ashbyhq.com/posting-api/job-board/anysphere -> 404
- https://boards-api.greenhouse.io/v1/boards/cursor/jobs -> 404
- https://boards-api.greenhouse.io/v1/boards/anysphere/jobs -> 404
- https://api.lever.co/v0/postings/cursor?mode=json -> 404
- https://api.lever.co/v0/postings/anysphere?mode=json -> 404
- https://api.gem.com/job_board/v0/anysphere/job_posts/ -> 200, 0 jobs
- https://cursor.com/careers -> 200, "No open positions at this time." + "Grok Build" banner

New-provider ids land under a different ``source_id`` than the stale rows
(composite PK ``(source_id, id)``), so incoming rows can never collide with or
dedupe against the old ones. That is exactly why the stale rows must be closed
here rather than left to age out.

Chain position
--------------
Chains off the current single head ``0b546c556b05``. Frozen per-ATS seed
migrations are never edited — a provider change is a new event, expressed as a
new migration.

Expected prod rowcounts on first run (logged, not asserted)
-----------------------------------------------------------
- cursor: 1 companies row set enabled=FALSE. Its 85 OPEN ashby_api
  job_listings rows are NOT closed (unity3d precedent: listings untouched;
  the enabled=FALSE anti-join hides them from public reads).

- ``created_at`` is NOT touched (auto-enroll watermark).
- ``provider_config`` is NOT touched unless the new ATS requires one.
- ``closed_on`` uses the FIXED sentinel ``_BACKFILL_CLOSED_ON`` (never
  ``now()``) so ``downgrade()`` re-opens EXACTLY the rows this migration closed.
- The close-out is triple-scoped (company literal AND old source_id AND
  status='OPEN') so it cannot touch other companies, incoming rows, or
  already-closed rows.
- All operations are idempotent and safe to re-run.

The frontend counterpart (``companies.ts`` entries moved to the new ATS section;
soft-disabled companies' entries + ``COMPANY_IDS`` members removed) ships in the
same PR.
"""
import logging
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


logger = logging.getLogger("alembic.runtime.migration")


# revision identifiers, used by Alembic.
revision: str = '9501de90b0e8'
down_revision: Union[str, None] = '0b546c556b05'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# (id, ats/token before, ats/token after). old_source_id = '<old_ats>_api'.
REPOINTED = [
    # {'id': '...', 'old_ats': 'greenhouse', 'old_token': '...',
    #  'new_ats': 'ashby', 'new_token': '...', 'old_source_id': 'greenhouse_api'},
    
]
# Companies soft-disabled because the destination is unsupported/gone
# (unity3d precedent: row + history preserved, fully reversible).
DISABLED = [
    # {'id': '...', 'reason': '...'},
    {'id': 'cursor', 'reason': 'ashby/cursor 404; careers page: no open positions, "Cursor is now Grok Build"'},
]
# Fixed sentinel, NOT now(): downgrade() matches on it to re-open exactly the
# rows this migration closed. Must be later than every pre-existing closed_on
# for the affected companies — verify with a read-only MAX(closed_on) query.
_BACKFILL_CLOSED_ON = '2026-12-01T00:00:00+00:00'


def upgrade() -> None:
    bind = op.get_bind()
    repoint = sa.text(
        "UPDATE companies SET ats = :new_ats, board_token = :new_token WHERE id = :id"
    )
    close_stale = sa.text(
        "UPDATE job_listings SET status = 'CLOSED', "
        "closed_on = CAST(:closed_on AS timestamptz) "
        "WHERE company = :id AND source_id = :source_id AND status = 'OPEN'"
    )
    # Rowcounts are logged, not asserted: a no-op is legitimate (fresh DB or
    # re-run), but a SILENT no-op is how a drifted id ships as "migrated" while
    # the board stays dead — so every statement reports what it touched.
    for row in REPOINTED:
        res = bind.execute(
            repoint,
            {'id': row['id'], 'new_ats': row['new_ats'], 'new_token': row['new_token']},
        )
        if res.rowcount == 0:
            logger.warning(
                "repoint: no companies row matched id=%s — board NOT repointed",
                row['id'],
            )
        else:
            logger.info(
                "repoint: %s -> %s/%s (%d row)",
                row['id'], row['new_ats'], row['new_token'], res.rowcount,
            )
        closed = bind.execute(
            close_stale,
            {
                'id': row['id'],
                'source_id': row['old_source_id'],
                'closed_on': _BACKFILL_CLOSED_ON,
            },
        )
        logger.info(
            "backfill: closed %d stale %s rows for %s",
            closed.rowcount, row['old_source_id'], row['id'],
        )

    for row in DISABLED:
        disabled = bind.execute(
            sa.text("UPDATE companies SET enabled = FALSE WHERE id = :id"),
            {'id': row['id']},
        )
        if disabled.rowcount == 0:
            logger.warning(
                "deactivate: no companies row matched id=%s — still enabled",
                row['id'],
            )
        else:
            logger.info(
                "deactivate: %s enabled=FALSE (%s)", row['id'], row['reason']
            )


def downgrade() -> None:
    # Exact inverse, in reverse order. The closed_on sentinel match makes the
    # re-open surgical: rows closed by a real scrape stay CLOSED.
    bind = op.get_bind()
    for row in DISABLED:
        bind.execute(
            sa.text("UPDATE companies SET enabled = TRUE WHERE id = :id"),
            {'id': row['id']},
        )
    reopen = sa.text(
        "UPDATE job_listings SET status = 'OPEN', closed_on = NULL "
        "WHERE company = :id AND source_id = :source_id AND status = 'CLOSED' "
        "AND closed_on = CAST(:closed_on AS timestamptz)"
    )
    unrepoint = sa.text(
        "UPDATE companies SET ats = :old_ats, board_token = :old_token WHERE id = :id"
    )
    for row in REPOINTED:
        bind.execute(
            reopen,
            {
                'id': row['id'],
                'source_id': row['old_source_id'],
                'closed_on': _BACKFILL_CLOSED_ON,
            },
        )
        bind.execute(
            unrepoint,
            {'id': row['id'], 'old_ats': row['old_ats'], 'old_token': row['old_token']},
        )
