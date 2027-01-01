"""seed ironsite company

Revision ID: 30a2a5e5abab
Revises: 15f57657c3ad
Create Date: 2027-01-01 22:37:10.766611+00:00

Hand-written data migration (the documented exception to the autogenerate-only
rule). Adds one company to the ``companies`` table:

- ``ironsite`` (ashby) — board_token ``ironsite``

Chains off the current head ``15f57657c3ad`` so the alembic chain keeps a single head.

Source of truth for the frontend entry:
  src/frontend/src/config/companies.ts (``ironsite`` row)
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '30a2a5e5abab'
down_revision: Union[str, None] = '15f57657c3ad'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


SEED_ROWS = [
    {'id': 'ironsite', 'display_name': 'Ironsite', 'ats': 'ashby', 'board_token': 'ironsite'},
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
    op.execute("DELETE FROM companies WHERE id = 'ironsite'")
