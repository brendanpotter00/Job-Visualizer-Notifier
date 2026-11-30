"""split finance_accounting into finance and accounting

Revision ID: 0b546c556b05
Revises: 61cdca34a549
Create Date: 2026-11-30 00:22:48.920652+00:00

Scaffolded by ``alembic revision`` (no schema change). The data ops below are
hand-added, the documented exception for data migrations (``61cdca34a549``).

WHAT IT DOES
------------
Decider rubric r4 splits Business Ops' ``finance_accounting`` into ``finance``
(FP&A, treasury, corporate development) and ``accounting`` (the books, tax,
audit, payroll). See ``docs/implementations/financeSplitManagerLevel/``.

1. **The dimension.** Adds ``finance`` and ``accounting``, deletes
   ``finance_accounting`` and renumbers Business Ops so the order stays dense:
   category order, then alphabetical. ``SUBCATEGORY_ROWS`` is the FULL dimension
   after this revision (40 rows) and must equal
   ``enrichment_writer.SUBCATEGORIES_BY_CATEGORY`` (``TestTaxonomyParity``).
2. **Jobs labelled ``finance_accounting``** (738 OPEN rows on prod, 2026-11-30,
   all Decider r3 labels): ``enrichment_subcategories``,
   ``enrichment_subcategory_source`` and ``job_enrichment.subcategory_confidence``
   become NULL, which means "not evaluated under the shipped list". Category and
   level stay. The relabel tier in ``enrich_pending`` labels these rows first.

   Human-owned rows are skipped (``source='human'`` or ``human_corrected_at``
   set; 0 on prod). Which half a human meant is unknown, and a guess would sit
   under a lock that nothing revisits. They keep ``finance_accounting`` and the
   count is logged, so an admin can re-pick them.
3. **Saved filters.** ``user_saved_filters.subcategory`` (jsonb) swaps
   ``finance_accounting`` for both ``finance`` and ``accounting``, so the filter
   still matches every job it used to (0 rows on prod).

LOCKS
-----
The dimension and the saved filters run in the migration transaction under
``SET LOCAL lock_timeout``. The job rows run in an ``autocommit_block`` in
batches of ``_BATCH``, each its own short transaction, retried on a lock timeout
or deadlock. Every step is idempotent, so a second run changes nothing.

DOWNGRADE
---------
Restores the ``finance_accounting`` row and the old Business Ops order, then:
  * job rows (human ones too) holding ``finance`` or ``accounting`` get
    ``finance_accounting`` instead. The old slug covers both, so this guesses
    nothing;
  * rows this upgrade cleared get their r3 array back from
    ``job_enrichment.classify_reasoning`` (the Decider line keeps its answer),
    the way ``61cdca34a549``'s backfill wrote it;
  * saved filters map both new slugs back to ``finance_accounting``.
"""
from __future__ import annotations

import json
import logging
import re
import time
from collections import Counter
from typing import Any, Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import exc as sa_exc


logger = logging.getLogger("alembic.runtime.migration")


# revision identifiers, used by Alembic.
revision: str = '0b546c556b05'
down_revision: Union[str, None] = '61cdca34a549'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# The whole dimension after this revision: (slug, label, sort_order, parent).
# Exported so the parity tests and tools/generate_taxonomy_artifact.py IMPORT it.
SUBCATEGORY_ROWS = [
    # Software Engineering (19)
    ("ai_engineering", "AI Engineering", 0, "software_engineering"),
    ("ai_research", "AI Research", 1, "software_engineering"),
    ("backend", "Backend", 2, "software_engineering"),
    ("data_engineering", "Data Engineering", 3, "software_engineering"),
    ("devops_sre", "DevOps & Site Reliability", 4, "software_engineering"),
    ("embedded_systems", "Embedded Systems", 5, "software_engineering"),
    ("forward_deployed", "Forward Deployed", 6, "software_engineering"),
    ("frontend", "Frontend", 7, "software_engineering"),
    ("full_stack", "Full Stack", 8, "software_engineering"),
    ("growth_engineering", "Growth Engineering", 9, "software_engineering"),
    ("infrastructure_platform", "Infrastructure & Platform", 10, "software_engineering"),
    ("low_level_systems", "Low-Level Systems", 11, "software_engineering"),
    ("ml_engineering", "Machine Learning", 12, "software_engineering"),
    ("mobile", "Mobile", 13, "software_engineering"),
    ("product_engineering", "Product Engineering", 14, "software_engineering"),
    ("qa_testing", "QA & Testing", 15, "software_engineering"),
    ("quantitative", "Quantitative & Trading Systems", 16, "software_engineering"),
    ("robotics_autonomy", "Robotics & Autonomy", 17, "software_engineering"),
    ("security", "Security", 18, "software_engineering"),
    # Hardware Engineer (8)
    ("electrical_hardware", "Electrical Hardware", 19, "hardware_engineer"),
    ("hardware_test", "Hardware Test & Reliability", 20, "hardware_engineer"),
    ("manufacturing_process", "Manufacturing & Process", 21, "hardware_engineer"),
    ("mechanical", "Mechanical Engineering", 22, "hardware_engineer"),
    ("rf_wireless", "RF & Wireless", 23, "hardware_engineer"),
    ("silicon_design", "Silicon Design", 24, "hardware_engineer"),
    ("silicon_verification", "Silicon Verification", 25, "hardware_engineer"),
    ("systems_engineering", "Systems Engineering", 26, "hardware_engineer"),
    # Growth (4)
    ("brand_content_comms", "Brand, Content & Comms", 27, "growth"),
    ("demand_gen_field", "Demand Gen & Field Marketing", 28, "growth"),
    ("performance_lifecycle", "Performance & Lifecycle Marketing", 29, "growth"),
    ("product_marketing", "Product Marketing", 30, "growth"),
    # Business Ops (9)
    ("accounting", "Accounting", 31, "business_ops"),
    ("customer_success_support", "Customer Success & Support", 32, "business_ops"),
    ("finance", "Finance", 33, "business_ops"),
    ("legal_compliance", "Legal & Compliance", 34, "business_ops"),
    ("program_project_mgmt", "Program & Project Management", 35, "business_ops"),
    ("recruiting", "Recruiting", 36, "business_ops"),
    ("sales", "Sales", 37, "business_ops"),
    ("solutions_engineering", "Solutions Engineering", 38, "business_ops"),
    ("supply_chain_procurement", "Supply Chain & Procurement", 39, "business_ops"),
]

RETIRED_SLUG = "finance_accounting"
# What the retired slug became, in the order a saved filter gets them.
SPLIT_INTO = ("finance", "accounting")
ADDED_SLUGS = frozenset(SPLIT_INTO)
REMOVED_SLUGS = frozenset({RETIRED_SLUG})

# The Business Ops rows as 61cdca34a549 left them, for downgrade.
_RETIRED_ROW = (RETIRED_SLUG, "Finance & Accounting", 32, "business_ops")
_PREVIOUS_BUSINESS_OPS_ORDER = {
    "customer_success_support": 31,
    RETIRED_SLUG: 32,
    "legal_compliance": 33,
    "program_project_mgmt": 34,
    "recruiting": 35,
    "sales": 36,
    "solutions_engineering": 37,
    "supply_chain_procurement": 38,
}

MAX_SUBCATEGORIES = 2
_DECIDER_PREFIX = "pplx-%"
_BATCH = 1000
_ATTEMPTS = 5

# Never a job's subcategories this revision may change. NULL-safe on purpose:
# ``= 'human'`` is NULL for a NULL source, and ``NOT (NULL OR false)`` would
# silently skip that row in both the clear and the human-kept count.
_HUMAN_OWNED_SQL = (
    "(jl.enrichment_subcategory_source IS NOT DISTINCT FROM 'human' OR EXISTS ("
    "  SELECT 1 FROM job_enrichment h "
    "  WHERE h.source_id = jl.source_id AND h.job_listing_id = jl.id "
    "  AND h.human_corrected_at IS NOT NULL))"
)


# --- pure helpers (unit-tested without a database) ------------------------------
def split_selection(slugs: list[str]) -> list[str]:
    """A saved filter's subcategories with ``finance_accounting`` replaced by
    both halves, order kept, no duplicates."""
    out: list[str] = []
    for slug in slugs:
        for s in SPLIT_INTO if slug == RETIRED_SLUG else (slug,):
            if s not in out:
                out.append(s)
    return out


def merge_selection(slugs: list[str]) -> list[str]:
    """The downgrade's inverse: either half becomes ``finance_accounting``,
    order kept, no duplicates. For a job row and for a saved filter."""
    out: list[str] = []
    for slug in slugs:
        s = RETIRED_SLUG if slug in ADDED_SLUGS else slug
        if s not in out:
            out.append(s)
    return out


# `labels.reasoning()`'s line, as 61cdca34a549 froze it. A probability is
# `{:.2f}` or `?`; the optional tail names what was shipped at the time.
_PROB = r"(?:\d+(?:\.\d+)?|\?)"
_REASONING_RE = re.compile(
    rf"^decider \S+: category (?P<category>[a-z_]+) {_PROB}; "
    rf"level [a-z_]+ {_PROB}; "
    rf"subcategories (?P<subs>none|[a-z_]+ {_PROB}(?:, [a-z_]+ {_PROB})*)"
    r"(?: \(shipped (?:None|\[[^\]]*\])\))?$"
)


def r3_business_ops_subcategories(line: str | None) -> tuple[list[str], float | None] | None:
    """What 61cdca34a549's backfill (and the r3 writer) stored for a Business Ops
    Decider line that answered ``finance_accounting``: the Business Ops slugs of
    the answer, primary first, at most two, and the primary's probability.
    ``None`` for any other line: not Business Ops, no ``finance_accounting`` in
    what would ship, a primary the r3 list did not ship, or not the format."""
    match = _REASONING_RE.match(line or "")
    if match is None or match["category"] != "business_ops" or match["subs"] == "none":
        return None
    allowed = set(_PREVIOUS_BUSINESS_OPS_ORDER)
    subs: list[tuple[str, float | None]] = []
    for part in match["subs"].split(", "):
        slug, prob = part.split(" ")
        subs.append((slug, None if prob == "?" else float(prob)))
    if subs[0][0] not in allowed:
        return None
    out: list[str] = []
    for slug, _p in subs:
        if slug in allowed and slug not in out:
            out.append(slug)
    out = out[:MAX_SUBCATEGORIES]
    if RETIRED_SLUG not in out:
        return None
    return out, subs[0][1]


# --- the job rows ---------------------------------------------------------------
_CLEAR_CANDIDATES_SQL = sa.text(
    "SELECT jl.source_id, jl.id FROM job_listings jl "
    "WHERE jl.enrichment_subcategories @> CAST(:retired AS text[]) "
    f"AND NOT {_HUMAN_OWNED_SQL} "
    "ORDER BY jl.source_id, jl.id"
)
_HUMAN_KEPT_SQL = sa.text(
    "SELECT count(*) AS n FROM job_listings jl "
    "WHERE jl.enrichment_subcategories @> CAST(:retired AS text[]) "
    f"AND {_HUMAN_OWNED_SQL}"
)

# One batch: re-checks the guards under the row lock (the previous container is
# still running), clears the array and its source, then the confidence.
_CLEAR_SQL = sa.text(
    "WITH v AS ("
    "  SELECT * FROM jsonb_to_recordset(CAST(:payload AS jsonb)) "
    "  AS x(source_id text, id text)"
    "), upd AS ("
    "  UPDATE job_listings jl SET enrichment_subcategories = NULL, "
    "    enrichment_subcategory_source = NULL "
    "  FROM v WHERE jl.source_id = v.source_id AND jl.id = v.id "
    "  AND jl.enrichment_subcategories @> CAST(:retired AS text[]) "
    f"  AND NOT {_HUMAN_OWNED_SQL} "
    "  RETURNING jl.source_id, jl.id"
    "), conf AS ("
    "  UPDATE job_enrichment je SET subcategory_confidence = NULL "
    "  FROM upd WHERE je.source_id = upd.source_id AND je.job_listing_id = upd.id "
    "  RETURNING 1"
    ") "
    "SELECT (SELECT count(*) FROM upd) AS listings, (SELECT count(*) FROM conf) AS confidences"
)

_MERGE_CANDIDATES_SQL = sa.text(
    "SELECT source_id, id, enrichment_subcategories AS current FROM job_listings "
    "WHERE enrichment_subcategories && CAST(:added AS text[]) "
    "ORDER BY source_id, id"
)
_MERGE_SQL = sa.text(
    "WITH v AS ("
    "  SELECT * FROM jsonb_to_recordset(CAST(:payload AS jsonb)) "
    "  AS x(source_id text, id text, subs jsonb)"
    ") "
    "UPDATE job_listings jl SET enrichment_subcategories = ARRAY("
    "  SELECT e FROM jsonb_array_elements_text(v.subs) WITH ORDINALITY AS t(e, n) "
    "  ORDER BY n) "
    "FROM v WHERE jl.source_id = v.source_id AND jl.id = v.id "
    "AND jl.enrichment_subcategories && CAST(:added AS text[])"
)

_RESTORE_CANDIDATES_SQL = sa.text(
    "SELECT jl.source_id, jl.id, je.classify_reasoning AS reasoning "
    "FROM job_listings jl "
    "JOIN job_enrichment je ON je.source_id = jl.source_id AND je.job_listing_id = jl.id "
    "WHERE jl.enrichment_subcategories IS NULL "
    "AND jl.enrichment_subcategory_source IS NULL "
    "AND jl.enrichment_category = 'business_ops' "
    "AND je.human_corrected_at IS NULL "
    "AND je.taxonomy_version LIKE :prefix "
    "AND je.classify_reasoning LIKE :mention "
    "ORDER BY jl.source_id, jl.id"
)
_RESTORE_SQL = sa.text(
    "WITH v AS ("
    "  SELECT * FROM jsonb_to_recordset(CAST(:payload AS jsonb)) "
    "  AS x(source_id text, id text, subs jsonb, conf float8)"
    "), upd AS ("
    "  UPDATE job_listings jl SET enrichment_subcategories = ARRAY("
    "      SELECT e FROM jsonb_array_elements_text(v.subs) WITH ORDINALITY AS t(e, n) "
    "      ORDER BY n), "
    "    enrichment_subcategory_source = 'classify' "
    "  FROM v WHERE jl.source_id = v.source_id AND jl.id = v.id "
    "  AND jl.enrichment_subcategories IS NULL "
    "  AND jl.enrichment_subcategory_source IS NULL "
    "  AND jl.enrichment_category = 'business_ops' "
    "  RETURNING jl.source_id, jl.id, v.conf"
    ") "
    "UPDATE job_enrichment je SET subcategory_confidence = upd.conf "
    "FROM upd WHERE je.source_id = upd.source_id AND je.job_listing_id = upd.id "
    "AND je.human_corrected_at IS NULL"
)


def _execute_batch(bind: Any, statement: Any, params: dict[str, Any]) -> Any:
    for attempt in range(1, _ATTEMPTS + 1):
        try:
            return bind.execute(statement, params)
        except sa_exc.OperationalError as exc:  # lock timeout / deadlock
            if attempt == _ATTEMPTS:
                raise
            logger.warning(
                "finance/accounting split: batch retry %d/%d after %s",
                attempt, _ATTEMPTS, type(exc.orig).__name__,
            )
            time.sleep(attempt)
    return None  # unreachable


def clear_retired_subcategories(bind: Any) -> Counter[str]:
    """Upgrade: NULL the subcategories of every non-human row holding
    ``finance_accounting``. Each batch is its own statement; the caller decides
    the transaction (an ``autocommit_block`` in ``upgrade``)."""
    stats: Counter[str] = Counter()
    keys = [
        {"source_id": r["source_id"], "id": r["id"]}
        for r in bind.execute(_CLEAR_CANDIDATES_SQL, {"retired": [RETIRED_SLUG]}).mappings()
    ]
    stats["candidates"] = len(keys)
    for start in range(0, len(keys), _BATCH):
        row = _execute_batch(bind, _CLEAR_SQL, {
            "payload": json.dumps(keys[start:start + _BATCH]), "retired": [RETIRED_SLUG],
        }).mappings().one()
        stats["cleared"] += int(row["listings"])
        stats["confidence_cleared"] += int(row["confidences"])
    kept = bind.execute(_HUMAN_KEPT_SQL, {"retired": [RETIRED_SLUG]}).scalar_one()
    stats["human_kept"] = int(kept)
    if kept:
        logger.warning(
            "finance/accounting split: %d human-owned row(s) still hold %r; "
            "re-pick them on /admin/enrichment", kept, RETIRED_SLUG,
        )
    logger.info("finance/accounting split, job rows: %s", dict(sorted(stats.items())))
    return stats


def merge_split_subcategories(bind: Any) -> Counter[str]:
    """Downgrade: map ``finance``/``accounting`` back onto ``finance_accounting``
    (human rows too: the old slug covers both), then restore the rows the
    upgrade cleared from their r3 reasoning line."""
    stats: Counter[str] = Counter()
    merges = [
        {"source_id": r["source_id"], "id": r["id"], "subs": merge_selection(list(r["current"]))}
        for r in bind.execute(_MERGE_CANDIDATES_SQL, {"added": sorted(ADDED_SLUGS)}).mappings()
    ]
    for start in range(0, len(merges), _BATCH):
        stats["merged"] += int(_execute_batch(bind, _MERGE_SQL, {
            "payload": json.dumps(merges[start:start + _BATCH]), "added": sorted(ADDED_SLUGS),
        }).rowcount)

    restores: list[dict[str, Any]] = []
    for r in bind.execute(
        _RESTORE_CANDIDATES_SQL,
        {"prefix": _DECIDER_PREFIX, "mention": f"%{RETIRED_SLUG}%"},
    ).mappings():
        restored = r3_business_ops_subcategories(r["reasoning"])
        if restored is not None:
            restores.append({
                "source_id": r["source_id"], "id": r["id"],
                "subs": restored[0], "conf": restored[1],
            })
    for start in range(0, len(restores), _BATCH):
        _execute_batch(bind, _RESTORE_SQL, {"payload": json.dumps(restores[start:start + _BATCH])})
    stats["restored"] = len(restores)
    logger.info("finance/accounting split downgrade, job rows: %s", dict(sorted(stats.items())))
    return stats


# --- saved filters -----------------------------------------------------------------
def _rewrite_saved_filters(bind: Any, needles: list[str], rewrite: Any) -> int:
    rows = bind.execute(
        sa.text(
            "SELECT user_id, subcategory FROM user_saved_filters "
            "WHERE subcategory ?| CAST(:needles AS text[])"
        ),
        {"needles": needles},
    ).mappings().all()
    for row in rows:
        bind.execute(
            sa.text(
                "UPDATE user_saved_filters SET subcategory = CAST(:subs AS jsonb) "
                "WHERE user_id = :user_id"
            ),
            {"subs": json.dumps(rewrite(list(row["subcategory"]))), "user_id": row["user_id"]},
        )
    return len(rows)


def upgrade() -> None:
    # ### commands auto generated by Alembic - please adjust! ###
    # (empty — no schema change; dimension rows + data, see above)
    # ### end Alembic commands ###
    op.execute("SET LOCAL lock_timeout = '5s'")
    bind = op.get_bind()
    upsert = sa.text(
        "INSERT INTO job_subcategories (slug, label, parent_slug, sort_order) "
        "VALUES (:slug, :label, :parent, :sort_order) "
        "ON CONFLICT (slug) DO UPDATE SET label = EXCLUDED.label, "
        "parent_slug = EXCLUDED.parent_slug, sort_order = EXCLUDED.sort_order"
    )
    for slug, label, sort_order, parent in SUBCATEGORY_ROWS:
        bind.execute(
            upsert, {"slug": slug, "label": label, "parent": parent, "sort_order": sort_order}
        )
    # No FK points at the dimension (the job column is an array), so the row
    # can go before the job rows are cleared.
    bind.execute(
        sa.text("DELETE FROM job_subcategories WHERE slug = ANY(CAST(:slugs AS text[]))"),
        {"slugs": sorted(REMOVED_SLUGS)},
    )
    filters = _rewrite_saved_filters(bind, [RETIRED_SLUG], split_selection)
    logger.info("finance/accounting split: %d saved filter(s) rewritten", filters)

    # Commits the above, then runs each job batch as its own transaction.
    # `op.get_bind()` again: inside the block Alembic swaps in an AUTOCOMMIT
    # connection, and the one fetched above is not it.
    with op.get_context().autocommit_block():
        auto = op.get_bind()
        auto.execute(sa.text("SET lock_timeout = '5s'"))
        try:
            clear_retired_subcategories(auto)
        finally:
            auto.execute(sa.text("RESET lock_timeout"))


def downgrade() -> None:
    # ### commands auto generated by Alembic - please adjust! ###
    # ### end Alembic commands ###
    op.execute("SET LOCAL lock_timeout = '5s'")
    bind = op.get_bind()
    slug, label, sort_order, parent = _RETIRED_ROW
    bind.execute(
        sa.text(
            "INSERT INTO job_subcategories (slug, label, parent_slug, sort_order) "
            "VALUES (:slug, :label, :parent, :sort_order) "
            "ON CONFLICT (slug) DO UPDATE SET label = EXCLUDED.label, "
            "parent_slug = EXCLUDED.parent_slug, sort_order = EXCLUDED.sort_order"
        ),
        {"slug": slug, "label": label, "parent": parent, "sort_order": sort_order},
    )
    for s, order in _PREVIOUS_BUSINESS_OPS_ORDER.items():
        bind.execute(
            sa.text("UPDATE job_subcategories SET sort_order = :o WHERE slug = :s"),
            {"o": order, "s": s},
        )
    bind.execute(
        sa.text("DELETE FROM job_subcategories WHERE slug = ANY(CAST(:slugs AS text[]))"),
        {"slugs": sorted(ADDED_SLUGS)},
    )
    _rewrite_saved_filters(bind, sorted(ADDED_SLUGS), merge_selection)

    with op.get_context().autocommit_block():
        auto = op.get_bind()
        auto.execute(sa.text("SET lock_timeout = '5s'"))
        try:
            merge_split_subcategories(auto)
        finally:
            auto.execute(sa.text("RESET lock_timeout"))
