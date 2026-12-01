"""decider subcategories for every category

Revision ID: 61cdca34a549
Revises: ada19ecb6f55
Create Date: 2026-11-29 15:08:22.457695+00:00

Scaffolded by ``alembic revision --autogenerate``; the generated bodies came
back EMPTY (no schema drift). The data ops below are hand-added, the documented
exception for data migrations (``5a7d3e9c1b46``, ``ada19ecb6f55``).

WHAT IT DOES
------------
1. **Seeds the 22 subcategories the Decider already decides but we did not
   ship**: two more for Software Engineering (``ai_research``,
   ``low_level_systems``) and the first for Hardware (8), Growth (4) and
   Business Ops (8). ``SUBCATEGORY_ROWS`` is the FULL dimension after this
   revision (39 rows), and it must equal
   ``enrichment_writer.SUBCATEGORIES_BY_CATEGORY`` (``TestTaxonomyParity``).
   Two existing rows change too:
     * every row's ``sort_order`` becomes one dense order — category order
       (SWE, Hardware, Growth, Business Ops), then label-alphabetical within the
       category (which is also slug-alphabetical) — so the two new SWE slugs
       slot in alphabetically and ``ORDER BY sort_order`` groups by category;
     * ``embedded_systems`` is relabelled "Embedded & Low-Level Systems" ->
       "Embedded Systems": compilers, kernels and GPU work now has its own
       "Low-Level Systems" row, and the old label would claim it.
2. **Backfills subcategories for the Decider-labelled OPEN jobs, for free.**
   The Decider has always answered every category's subcategory question, but
   the writer kept only Software Engineering's shipped slugs; the full answer
   survives in ``job_enrichment.classify_reasoning`` (``labels.reasoning()``):

       decider r3: category business_ops 0.98; level mid 0.31; subcategories program_project_mgmt 0.81 (shipped None)

   This parses that line (no API call) and writes the shippable list the way
   the writer would today: only slugs of the row's category, primary first,
   deduped, ``full_stack`` suppressing ``frontend``/``backend``, at most two;
   ``none`` is ``'{}'`` for a category that has subcategories. Source
   ``'classify'``; ``subcategory_confidence`` is the primary's probability (NULL
   when the line has ``?`` or the list is empty).

   Skipped: rows not labelled by the Decider (``taxonomy_version`` not
   ``pplx-…`` — the relabel tier in ``enrich_pending`` handles those), rows not
   OPEN/``done``, human-corrected rows, ``source='human'`` arrays, lines that do
   not parse, lines whose category is not the row's, and categories with no
   subcategories (Product Manager, Data Scientist stay NULL, as the writer
   leaves them). It never clears a value: it only writes a computed list that
   differs from what is stored, so a second run changes nothing.

   Expected on prod (read-only counts, 2026-11-29): ~10,610 Decider rows, all
   parse. ~7,474 written: Business Ops 4,385, Hardware 2,421, Growth 234 (879
   of those three are ``'{}'``, the Decider's ``none``), SWE 434 (367 whose
   primary is ``ai_research``/``low_level_systems``, 67 that gain a second
   slug). 2,615 SWE rows already match; 521 PM/DS rows stay NULL.

WHY A MIGRATION AND NOT A POST-DEPLOY SCRIPT
--------------------------------------------
The owner asked for it to run by itself on deploy, and it is small (~10k short
UPDATEs, no rewrite of a large table — not the 2026-04-18 volume case). It is
self-contained on purpose: the parser and the slug map are frozen here, not
imported from ``api.*``, so a later change to the live code cannot change what
this revision did.

LOCKS
-----
Seeding runs in the migration transaction under ``SET LOCAL lock_timeout``. The
backfill runs in an ``autocommit_block`` in batches of ``_BATCH`` rows, each its
own short transaction, so it never holds 10k row locks for the whole boot while
the previous container is still writing. A batch that hits a lock timeout or a
deadlock is retried; a batch that keeps failing raises (the boot fails loudly,
and because every committed batch is idempotent, the next boot carries on).

DOWNGRADE
---------
Clears the subcategories this taxonomy introduced (any non-``human`` array on a
non-SWE row, or holding one of the two new SWE slugs), deletes the 22 rows, and
restores the 17 SWE rows' previous ``sort_order`` and the ``embedded_systems``
label.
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
revision: str = '61cdca34a549'
down_revision: Union[str, None] = 'ada19ecb6f55'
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
    # Business Ops (8)
    ("customer_success_support", "Customer Success & Support", 31, "business_ops"),
    ("finance_accounting", "Finance & Accounting", 32, "business_ops"),
    ("legal_compliance", "Legal & Compliance", 33, "business_ops"),
    ("program_project_mgmt", "Program & Project Management", 34, "business_ops"),
    ("recruiting", "Recruiting", 35, "business_ops"),
    ("sales", "Sales", 36, "business_ops"),
    ("solutions_engineering", "Solutions Engineering", 37, "business_ops"),
    ("supply_chain_procurement", "Supply Chain & Procurement", 38, "business_ops"),
]

# The 22 rows this revision INSERTS (the other 17 came from 5a7d3e9c1b46).
ADDED_SLUGS = frozenset(
    {
        "ai_research", "low_level_systems",
        "electrical_hardware", "hardware_test", "manufacturing_process", "mechanical",
        "rf_wireless", "silicon_design", "silicon_verification", "systems_engineering",
        "brand_content_comms", "demand_gen_field", "performance_lifecycle",
        "product_marketing",
        "customer_success_support", "finance_accounting", "legal_compliance",
        "program_project_mgmt", "recruiting", "sales", "solutions_engineering",
        "supply_chain_procurement",
    }
)

# Labels as 5a7d3e9c1b46 seeded them, for downgrade.
_PREVIOUS_LABELS = {"embedded_systems": "Embedded & Low-Level Systems"}

# Frozen slug map, derived from the rows above.
SUBCATEGORIES_BY_CATEGORY: dict[str, frozenset[str]] = {}
for _slug, _label, _order, _parent in SUBCATEGORY_ROWS:
    SUBCATEGORIES_BY_CATEGORY[_parent] = SUBCATEGORIES_BY_CATEGORY.get(
        _parent, frozenset()
    ) | {_slug}

MAX_SUBCATEGORIES = 2
_FULL_STACK_HALVES = ("frontend", "backend")
_DECIDER_PREFIX = "pplx-%"
_BATCH = 1000
_ATTEMPTS = 5

# `labels.reasoning()`'s line. A probability is `{:.2f}` or `?`; the optional
# tail names what was shipped at the time (`None` or a list repr).
_PROB = r"(?:\d+(?:\.\d+)?|\?)"
_REASONING_RE = re.compile(
    rf"^decider \S+: category (?P<category>[a-z_]+) {_PROB}; "
    rf"level [a-z_]+ {_PROB}; "
    rf"subcategories (?P<subs>none|[a-z_]+ {_PROB}(?:, [a-z_]+ {_PROB})*)"
    r"(?: \(shipped (?:None|\[[^\]]*\])\))?$"
)


def parse_reasoning(line: str | None) -> tuple[str, list[tuple[str, float | None]]] | None:
    """``(category, [(slug, probability), ...])`` from a Decider reasoning line,
    primary first; ``[]`` for ``subcategories none``. ``None`` when the line is
    not in that format."""
    match = _REASONING_RE.match(line or "")
    if match is None:
        return None
    subs: list[tuple[str, float | None]] = []
    if match["subs"] != "none":
        for part in match["subs"].split(", "):
            slug, prob = part.split(" ")
            subs.append((slug, None if prob == "?" else float(prob)))
    return match["category"], subs


def shippable(category: str | None, subs: list[tuple[str, float | None]]) -> list[str] | None:
    """What the writer would store for this answer today: ``None`` for a
    category without subcategories or a primary it does not ship; else the
    category's slugs, primary first, deduped, ``full_stack`` suppressing its
    halves, at most two (possibly ``[]``)."""
    allowed = SUBCATEGORIES_BY_CATEGORY.get(category or "", frozenset())
    if not allowed:
        return None
    if not subs:
        return []
    if subs[0][0] not in allowed:
        return None
    out: list[str] = []
    for slug, _p in subs:
        if slug in allowed and slug not in out:
            out.append(slug)
    if "full_stack" in out:
        out = [s for s in out if s not in _FULL_STACK_HALVES]
    return out[:MAX_SUBCATEGORIES]


def plan_backfill(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], Counter[str]]:
    """The writes for the candidate rows, and counts for the log. Pure, so it is
    unit-tested without a database."""
    stats: Counter[str] = Counter()
    writes: list[dict[str, Any]] = []
    for row in rows:
        parsed = parse_reasoning(row["reasoning"])
        if parsed is None:
            stats["unparsed"] += 1
            continue
        category, subs = parsed
        if category != row["category"]:
            stats["category_mismatch"] += 1
            continue
        target = shippable(category, subs)
        if target is None:
            stats["no_subcategories"] += 1
            continue
        current = list(row["current"]) if row["current"] is not None else None
        if current == target:
            stats["unchanged"] += 1
            continue
        conf = dict(subs).get(target[0]) if target else None
        writes.append({
            "source_id": row["source_id"],
            "id": row["id"],
            "category": category,
            "subs": target,
            "conf": conf,
        })
        stats[f"write:{category}"] += 1
        for slug in target:
            stats[f"slug:{slug}"] += 1
    return writes, stats


_CANDIDATES_SQL = sa.text(
    "SELECT jl.source_id, jl.id, jl.enrichment_category AS category, "
    "jl.enrichment_subcategories AS current, je.classify_reasoning AS reasoning "
    "FROM job_listings jl "
    "JOIN job_enrichment je ON je.source_id = jl.source_id AND je.job_listing_id = jl.id "
    "WHERE jl.status = 'OPEN' AND jl.enrichment_status = 'done' "
    "AND je.taxonomy_version LIKE :prefix "
    "AND je.human_corrected_at IS NULL "
    "AND jl.enrichment_subcategory_source IS DISTINCT FROM 'human' "
    "ORDER BY jl.source_id, jl.id"
)

# One batch: re-checks the guards under the row lock (the previous container is
# still running), writes the array + source, then the primary's confidence.
_WRITE_SQL = sa.text(
    "WITH v AS ("
    "  SELECT * FROM jsonb_to_recordset(CAST(:payload AS jsonb)) "
    "  AS x(source_id text, id text, category text, subs jsonb, conf float8)"
    "), upd AS ("
    "  UPDATE job_listings jl SET "
    "    enrichment_subcategories = ARRAY("
    "      SELECT e FROM jsonb_array_elements_text(v.subs) WITH ORDINALITY AS t(e, n) "
    "      ORDER BY n), "
    "    enrichment_subcategory_source = 'classify' "
    "  FROM v "
    "  WHERE jl.source_id = v.source_id AND jl.id = v.id "
    "  AND jl.status = 'OPEN' AND jl.enrichment_status = 'done' "
    "  AND jl.enrichment_category = v.category "
    "  AND jl.enrichment_subcategory_source IS DISTINCT FROM 'human' "
    "  AND NOT EXISTS (SELECT 1 FROM job_enrichment h "
    "    WHERE h.source_id = jl.source_id AND h.job_listing_id = jl.id "
    "    AND h.human_corrected_at IS NOT NULL) "
    "  RETURNING jl.source_id, jl.id, v.conf"
    ") "
    "UPDATE job_enrichment je SET subcategory_confidence = upd.conf "
    "FROM upd WHERE je.source_id = upd.source_id AND je.job_listing_id = upd.id"
)


def _write_batch(bind: Any, batch: list[dict[str, Any]]) -> int:
    payload = json.dumps(batch)
    for attempt in range(1, _ATTEMPTS + 1):
        try:
            return int(bind.execute(_WRITE_SQL, {"payload": payload}).rowcount)
        except sa_exc.OperationalError as exc:  # lock timeout / deadlock
            if attempt == _ATTEMPTS:
                raise
            logger.warning(
                "subcategory backfill: batch retry %d/%d after %s",
                attempt, _ATTEMPTS, type(exc.orig).__name__,
            )
            time.sleep(attempt)
    return 0  # unreachable


def backfill_from_reasoning(bind: Any) -> Counter[str]:
    """Plan and write the backfill. Each batch is its own statement; the caller
    decides the transaction (an ``autocommit_block`` in ``upgrade``)."""
    rows = [dict(r) for r in bind.execute(_CANDIDATES_SQL, {"prefix": _DECIDER_PREFIX}).mappings()]
    writes, stats = plan_backfill(rows)
    stats["candidates"] = len(rows)
    for start in range(0, len(writes), _BATCH):
        stats["written"] += _write_batch(bind, writes[start:start + _BATCH])
    logger.info("subcategory backfill from classify_reasoning: %s", dict(sorted(stats.items())))
    return stats


def upgrade() -> None:
    # ### commands auto generated by Alembic - please adjust! ###
    # (empty — no schema change; dimension rows + a data backfill, see above)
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

    # Commits the seed, then runs each backfill batch as its own transaction.
    # `op.get_bind()` again: inside the block Alembic swaps in an AUTOCOMMIT
    # connection, and the one fetched above is not it.
    with op.get_context().autocommit_block():
        auto = op.get_bind()
        auto.execute(sa.text("SET lock_timeout = '5s'"))
        try:
            backfill_from_reasoning(auto)
        finally:
            auto.execute(sa.text("RESET lock_timeout"))


def downgrade() -> None:
    # ### commands auto generated by Alembic - please adjust! ###
    # ### end Alembic commands ###
    op.execute("SET LOCAL lock_timeout = '5s'")
    bind = op.get_bind()
    new_swe = sorted(s for s in ADDED_SLUGS if s in SUBCATEGORIES_BY_CATEGORY["software_engineering"])
    # The rows only this taxonomy could produce: a non-SWE row with an array,
    # or a SWE row holding one of the two new slugs. Human arrays are kept.
    # The confidence goes first: it is selected through the array it scores.
    bind.execute(
        sa.text(
            "UPDATE job_enrichment je SET subcategory_confidence = NULL "
            "FROM job_listings jl "
            "WHERE jl.source_id = je.source_id AND jl.id = je.job_listing_id "
            "AND jl.enrichment_subcategories IS NOT NULL "
            "AND jl.enrichment_subcategory_source IS DISTINCT FROM 'human' "
            "AND (jl.enrichment_category IS DISTINCT FROM 'software_engineering' "
            "     OR jl.enrichment_subcategories && CAST(:new_swe AS text[]))"
        ),
        {"new_swe": new_swe},
    )
    bind.execute(
        sa.text(
            "UPDATE job_listings SET enrichment_subcategories = NULL, "
            "enrichment_subcategory_source = NULL "
            "WHERE enrichment_subcategories IS NOT NULL "
            "AND enrichment_subcategory_source IS DISTINCT FROM 'human' "
            "AND (enrichment_category IS DISTINCT FROM 'software_engineering' "
            "     OR enrichment_subcategories && CAST(:new_swe AS text[]))"
        ),
        {"new_swe": new_swe},
    )
    bind.execute(
        sa.text("DELETE FROM job_subcategories WHERE slug = ANY(CAST(:slugs AS text[]))"),
        {"slugs": sorted(ADDED_SLUGS)},
    )
    previous = sorted(SUBCATEGORIES_BY_CATEGORY["software_engineering"] - ADDED_SLUGS)
    for order, slug in enumerate(previous):
        bind.execute(
            sa.text("UPDATE job_subcategories SET sort_order = :o WHERE slug = :s"),
            {"o": order, "s": slug},
        )
    for slug, label in _PREVIOUS_LABELS.items():
        bind.execute(
            sa.text("UPDATE job_subcategories SET label = :l WHERE slug = :s"),
            {"l": label, "s": slug},
        )
