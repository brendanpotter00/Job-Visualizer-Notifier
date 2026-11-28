"""retire accomplish (Ashby board removed; never posted a job)

Revision ID: ada19ecb6f55
Revises: c05510cf06fe
Create Date: 2026-11-28 16:23:30.000000+00:00

Hand-written data migration (the documented exception to the autogenerate-only
rule). No schema change — a single UPDATE against ``companies``.

RETIRE ``accomplish`` (Accomplish). Seeded in ``af83a3507179`` on 2026-10-22
with a live but empty Ashby board. It never listed a job.

Why, verified live 2026-11-28:
  - ``https://api.ashbyhq.com/posting-api/job-board/accomplish`` → HTTP 404.
  - Ashby board GraphQL (``organizationHostedJobsPageName='accomplish'``)
    → ``{"data":{"jobBoard":null}}``.
  - No board on any other supported ATS. accomplish.ai says "Coming Soon".

Soft-disable, not delete: the unity3d / console / yutori precedent
(``a7c31d9e0b46``, ``7e2c9a4b51df``, ``7e81b9662cf0``). ``enabled = FALSE``
drops it from the worker fan-out and hides it from public reads. ``ats`` /
``board_token`` are not touched, so ``downgrade()`` restores it as-is if
Accomplish starts hiring.

Expected prod rowcounts (logged, not asserted):
  - 1 ``companies`` row deactivated
  - 0 ``job_listings`` rows (it never had any)

Frontend counterpart in the same PR: ``accomplish`` removed from
``companies.ts`` + ``COMPANY_IDS``, its logos, its curated profile, and its
company-category membership.
"""
import logging
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


logger = logging.getLogger("alembic.runtime.migration")


revision: str = 'ada19ecb6f55'
down_revision: Union[str, None] = 'c05510cf06fe'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


COMPANY_ID = 'accomplish'


def upgrade() -> None:
    bind = op.get_bind()
    # Logged, not asserted: a no-op is legitimate on a re-run.
    res = bind.execute(
        sa.text("UPDATE companies SET enabled = FALSE WHERE id = :id"),
        {'id': COMPANY_ID},
    )
    if res.rowcount == 0:
        logger.warning("deactivate: no companies row matched id=%s", COMPANY_ID)
    else:
        logger.info("deactivate: %s enabled=FALSE (Ashby board 404)", COMPANY_ID)


def downgrade() -> None:
    bind = op.get_bind()
    bind.execute(
        sa.text("UPDATE companies SET enabled = TRUE WHERE id = :id"),
        {'id': COMPANY_ID},
    )
