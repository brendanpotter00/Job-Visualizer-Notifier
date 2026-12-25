"""rebuild search text without keyword tags

Revision ID: 8d7dbb735baa
Revises: 1bf2bb35c75b
Create Date: 2026-12-25 15:48:37.182644+00:00

Scaffolded by ``alembic revision`` (no schema change). The data ops below are
hand-added, the documented exception for data migrations (``61cdca34a549``).

WHAT IT DOES
------------
Keyword tags are gone from the product, on purpose. ``job_listings.search_text``
is the stored text a keyword search matches, and for jobs labelled before
December 2026 it still ends with the job's tags. This rewrites it as title, raw
location and company for every job that has rows in ``job_tags``, OPEN and CLOSED
(a closed job can be searched, and can reopen without its text being rebuilt).

Board fetches would fix their own jobs on the next round, but the script scrapers
write ``search_text`` only when they first see a job, so theirs would keep the
tags for good.

Nothing is deleted: ``job_tags`` and its rows stay as they are. A job whose
``search_text`` is NULL is left alone (search reads its columns directly).

LOCKS
-----
Batches of ``_BATCH`` jobs in an ``autocommit_block``, each its own short
transaction. Reads are never blocked. ``SKIP LOCKED`` means a batch never waits
for a row a scraper holds, so the two cannot deadlock; the skipped jobs are tried
again on the next pass. If some are still locked after ``_PASSES`` passes it
raises, the revision stays unapplied, and the next boot starts again. A second
run changes nothing.

DOWNGRADE: how to get the old text back
---------------------------------------
``downgrade()`` rebuilds the old text from ``job_tags``, which works for as long
as those rows exist. Order matters:

1. ``alembic downgrade 1bf2bb35c75b`` from code that has this file.
2. Deploy the previous code straight after.

The other way round the previous code does not start, because it cannot find this
revision. Between the two steps the running code takes the tags out again for the
open jobs its board fetches see; the previous code's next round puts them back.
"""
from __future__ import annotations

import json
import logging
import time
from typing import Any, Sequence, Union

from alembic import op
import sqlalchemy as sa


logger = logging.getLogger("alembic.runtime.migration")


# revision identifiers, used by Alembic.
revision: str = '8d7dbb735baa'
down_revision: Union[str, None] = '1bf2bb35c75b'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_BATCH = 500
_PASSES = 10

# Frozen copies of ``scripts.shared.database.SEARCH_TEXT_EXPR``, after and before
# the tags went. ``jl`` is ``job_listings``.
_WITHOUT_TAGS = """
lower(
  coalesce(jl.title, '')    || chr(10) ||
  coalesce(jl.location, '') || chr(10) ||
  coalesce(jl.company, '')  || chr(10)
)
"""
_WITH_TAGS = """
lower(
  coalesce(jl.title, '')    || chr(10) ||
  coalesce(jl.location, '') || chr(10) ||
  coalesce(jl.company, '')  || chr(10) ||
  coalesce((SELECT string_agg(t.tag, chr(10) ORDER BY t.tag) FROM job_tags t
             WHERE t.source_id = jl.source_id AND t.job_listing_id = jl.id), '')
)
"""

_TAGGED_JOBS_SQL = sa.text(
    "SELECT jl.source_id, jl.id FROM job_listings jl "
    "WHERE jl.search_text IS NOT NULL AND EXISTS ("
    "  SELECT 1 FROM job_tags t "
    "  WHERE t.source_id = jl.source_id AND t.job_listing_id = jl.id) "
    "ORDER BY jl.source_id, jl.id"
)


def _rebuild_sql(expression: str) -> Any:
    """One batch. A row per job that still exists, saying whether it was skipped
    (locked by someone else) and whether its text changed."""
    return sa.text(
        "WITH v AS ("
        "  SELECT * FROM jsonb_to_recordset(CAST(:payload AS jsonb)) "
        "  AS x(source_id text, id text)"
        "), free AS ("
        "  SELECT jl.source_id, jl.id FROM job_listings jl "
        "  JOIN v ON v.source_id = jl.source_id AND v.id = jl.id "
        "  FOR UPDATE OF jl SKIP LOCKED"
        "), upd AS ("
        f"  UPDATE job_listings jl SET search_text = {expression} "
        "  FROM free WHERE jl.source_id = free.source_id AND jl.id = free.id "
        "  AND jl.search_text IS NOT NULL "
        f"  AND jl.search_text IS DISTINCT FROM {expression} "
        "  RETURNING jl.source_id, jl.id"
        ") "
        "SELECT v.source_id, v.id, free.id IS NULL AS skipped, "
        "  upd.id IS NOT NULL AS rewritten "
        "FROM v "
        "JOIN job_listings jl ON jl.source_id = v.source_id AND jl.id = v.id "
        "LEFT JOIN free ON free.source_id = v.source_id AND free.id = v.id "
        "LEFT JOIN upd ON upd.source_id = v.source_id AND upd.id = v.id"
    )


def rebuild_search_text(bind: Any, expression: str) -> int:
    """Set ``search_text`` to ``expression`` for every job with stored tags.
    Returns how many changed. Each batch is its own statement; the caller decides
    the transaction (an ``autocommit_block`` below)."""
    statement = _rebuild_sql(expression)
    started = time.monotonic()
    pending = [
        {"source_id": r["source_id"], "id": r["id"]}
        for r in bind.execute(_TAGGED_JOBS_SQL).mappings()
    ]
    total, rewritten = len(pending), 0
    for attempt in range(1, _PASSES + 1):
        skipped: list[dict[str, str]] = []
        for start in range(0, len(pending), _BATCH):
            rows = bind.execute(
                statement, {"payload": json.dumps(pending[start:start + _BATCH])}
            ).mappings()
            for r in rows:
                rewritten += bool(r["rewritten"])
                if r["skipped"]:
                    skipped.append({"source_id": r["source_id"], "id": r["id"]})
        pending = skipped
        if not pending:
            break
        logger.info(
            "search text rebuild: %d job(s) were locked on pass %d", len(pending), attempt
        )
        if attempt < _PASSES:
            time.sleep(attempt)
    if pending:
        raise RuntimeError(
            f"search text rebuild: {len(pending)} job(s) still locked after "
            f"{_PASSES} passes; nothing is broken, run it again"
        )
    logger.info(
        "search text rebuild: %d of %d jobs with stored tags rewritten in %.1fs",
        rewritten, total, time.monotonic() - started,
    )
    return rewritten


def _run(expression: str) -> None:
    # `op.get_bind()` inside the block: Alembic swaps in an AUTOCOMMIT connection.
    with op.get_context().autocommit_block():
        bind = op.get_bind()
        bind.execute(sa.text("SET lock_timeout = '5s'"))
        try:
            rebuild_search_text(bind, expression)
        finally:
            bind.execute(sa.text("RESET lock_timeout"))


def upgrade() -> None:
    # ### commands auto generated by Alembic - please adjust! ###
    # (empty — no schema change; data only, see above)
    # ### end Alembic commands ###
    _run(_WITHOUT_TAGS)


def downgrade() -> None:
    # ### commands auto generated by Alembic - please adjust! ###
    # ### end Alembic commands ###
    _run(_WITH_TAGS)
