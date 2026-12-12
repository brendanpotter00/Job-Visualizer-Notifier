"""purge the five soft-disabled companies (unity3d, poke, console, yutori, accomplish)

Revision ID: 87e18dac1a0d
Revises: 0b546c556b05
Create Date: 2026-12-01 02:11:11.000000+00:00

Hand-written data migration (the documented exception to the autogenerate-only
rule). No schema change — DELETEs only.

Retiring a company used to mean ``enabled = FALSE``. The row, its jobs and
everything keyed on it stayed in the database forever, hidden by
``_HIDDEN_COMPANY_PREDICATE``. Retiring now means removing it. This migration
removes the five companies that were retired the old way:

  - ``unity3d``    (``a7c31d9e0b46``)
  - ``poke``       (``1d2d6c17acfc``)
  - ``console``    (``7e2c9a4b51df``)
  - ``yutori``     (``7e81b9662cf0``)
  - ``accomplish`` (``ada19ecb6f55``)

Their frontend entries, profiles and category memberships were already removed
when they were retired.

Safe because nothing has a foreign key onto ``companies.id``: every link is a
soft text id. So the purge has to find and delete each dependent row itself.
See ``purge_company`` for the order and why it is that order.

GUARDED: a company is purged only if its row still says ``enabled = FALSE`` and
``visibility = 'public'``. If one of the five was turned back on out of band,
it is skipped with a warning, not deleted.

Expected prod rowcounts: 5 ``companies`` rows, plus their job history. Logged,
not asserted — a no-op is legitimate on a fresh DB or a re-run.

IRREVERSIBLE. ``downgrade()`` only moves the revision pointer back. The deleted
rows are not restored. Take a backup first if the history matters.
"""
import logging
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


logger = logging.getLogger("alembic.runtime.migration")


revision: str = '87e18dac1a0d'
down_revision: Union[str, None] = '0b546c556b05'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


RETIRED_IDS = ['unity3d', 'poke', 'console', 'yutori', 'accomplish']


# One company's rows, in the only order that works. Mirrors
# ``custom_companies_service.purge_custom_company``, keyed on
# ``job_listings.company`` instead of a ``custom:<id>`` source_id, because a
# public company shares its source_id (``greenhouse_api`` etc.) with every
# other company on that ATS.
#
#  1. Cancel queued fetches first, so a worker cannot re-insert jobs for a
#     company that no longer has a row. A job with no ``companies`` row is
#     VISIBLE on the public reads (the hidden-company guard is an anti-join).
#  2. ``job_locations`` has no FK and is keyed by ``job_listing_id`` alone, so
#     it goes while the listings still exist, and only for ids no OTHER
#     company's listing uses.
#  3. ``job_tags`` / ``job_enrichment`` are keyed by (source_id, id) with no FK.
#  4. ``job_listings`` — ``job_freshness`` cascades off it.
#  5. Per-company state: ``scrape_runs`` (a leftover run is a false signal to
#     the health watch), users' saved company picks, category membership.
#  6. The ``companies`` row last, public rows only.
#
# ``job_apply_clicks`` is kept on purpose: a click is a historical fact and is
# designed to outlive its listing.
_CANCEL_QUEUED = sa.text(
    "UPDATE procrastinate_jobs SET status = 'cancelled' "
    "WHERE status = 'todo' AND args->>'company_id' = :id"
)
_PURGE = [
    ('job_locations', sa.text(
        "DELETE FROM job_locations jl "
        "WHERE jl.job_listing_id IN (SELECT id FROM job_listings WHERE company = :id) "
        "AND NOT EXISTS (SELECT 1 FROM job_listings o "
        "WHERE o.id = jl.job_listing_id AND o.company <> :id)"
    )),
    ('job_tags', sa.text(
        "DELETE FROM job_tags t USING job_listings j "
        "WHERE j.company = :id AND t.source_id = j.source_id AND t.job_listing_id = j.id"
    )),
    ('job_enrichment', sa.text(
        "DELETE FROM job_enrichment e USING job_listings j "
        "WHERE j.company = :id AND e.source_id = j.source_id AND e.job_listing_id = j.id"
    )),
    ('job_listings', sa.text("DELETE FROM job_listings WHERE company = :id")),
    ('scrape_runs', sa.text("DELETE FROM scrape_runs WHERE company = :id")),
    ('user_enabled_companies', sa.text(
        "DELETE FROM user_enabled_companies WHERE company_id = :id"
    )),
    ('company_category_members', sa.text(
        "DELETE FROM company_category_members WHERE company_id = :id"
    )),
    ('companies', sa.text(
        "DELETE FROM companies WHERE id = :id AND visibility = 'public'"
    )),
]


def purge_company(bind, company_id: str) -> None:
    has_queue = bind.execute(
        sa.text("SELECT to_regclass('procrastinate_jobs') IS NOT NULL")
    ).scalar()
    if has_queue:
        res = bind.execute(_CANCEL_QUEUED, {'id': company_id})
        logger.info("purge %s: cancelled %d queued job(s)", company_id, res.rowcount)
    for table, stmt in _PURGE:
        res = bind.execute(stmt, {'id': company_id})
        logger.info("purge %s: %d %s row(s)", company_id, res.rowcount, table)


def upgrade() -> None:
    bind = op.get_bind()
    for company_id in RETIRED_IDS:
        state = bind.execute(
            sa.text("SELECT enabled, visibility FROM companies WHERE id = :id"),
            {'id': company_id},
        ).first()
        if state is None:
            logger.warning("purge %s: no companies row — nothing to purge", company_id)
            continue
        if state.enabled or state.visibility != 'public':
            logger.warning(
                "purge %s: SKIPPED — enabled=%s visibility=%s, not a retired public row",
                company_id, state.enabled, state.visibility,
            )
            continue
        purge_company(bind, company_id)


def downgrade() -> None:
    logger.warning(
        "87e18dac1a0d downgrade: the purged companies and their jobs are NOT "
        "restored — this only moves the revision pointer back"
    )
