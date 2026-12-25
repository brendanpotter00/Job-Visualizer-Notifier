"""seed allen-control-systems company

Revision ID: 1bf2bb35c75b
Revises: 7ab151791fcc
Create Date: 2026-12-17 13:14:10.600372+00:00

Hand-written data migration (the documented exception to the autogenerate-only
rule). Adds one company to the ``companies`` table:

- ``allen-control-systems`` (ashby) — board_token ``allen-control-systems``

Chains off the current head ``7ab151791fcc`` so the alembic chain keeps a single head.
Single-company seeds land after the frozen per-ATS seed migrations, so the
per-ATS counts asserted in ``test_migration_companies.py`` are unaffected.

Source of truth for the frontend entry:
  src/frontend/src/config/companies.ts (``allen-control-systems`` row)
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '1bf2bb35c75b'
down_revision: Union[str, None] = '7ab151791fcc'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


SEED_ROWS = [
    {'id': 'allen-control-systems', 'display_name': 'Allen Control Systems', 'ats': 'ashby', 'board_token': 'allen-control-systems'},
]


def upgrade() -> None:
    bind = op.get_bind()
    insert_sql = sa.text(
        "INSERT INTO companies (id, display_name, ats, board_token) "
        "VALUES (:id, :display_name, :ats, :board_token) "
        "ON CONFLICT (id) DO NOTHING"
    )
    for row in SEED_ROWS:
        bind.execute(insert_sql, row)


def downgrade() -> None:
    op.execute("DELETE FROM companies WHERE id = 'allen-control-systems'")
