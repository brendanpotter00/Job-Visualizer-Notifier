"""seed cowboy-space company

Revision ID: 15f57657c3ad
Revises: 11f1c1760d88
Create Date: 2027-01-01 13:38:56.404031+00:00

Hand-written data migration (the documented exception to the autogenerate-only
rule). Adds one company to the ``companies`` table:

- ``cowboy-space`` (ashby) — board_token ``cowboyspace``

Chains off the current head ``11f1c1760d88`` so the alembic chain keeps a single head.

Source of truth for the frontend entry:
  src/frontend/src/config/companies.ts (``cowboy-space`` row)
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '15f57657c3ad'
down_revision: Union[str, None] = '11f1c1760d88'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


SEED_ROWS = [
    {'id': 'cowboy-space', 'display_name': 'Cowboy Space', 'ats': 'ashby', 'board_token': 'cowboyspace'},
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
    op.execute("DELETE FROM companies WHERE id = 'cowboy-space'")
