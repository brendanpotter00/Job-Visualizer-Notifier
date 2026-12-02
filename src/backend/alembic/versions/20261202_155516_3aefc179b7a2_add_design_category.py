"""add the design category and its two subcategories

Revision ID: 3aefc179b7a2
Revises: 8ac3f8bf0a74
Create Date: 2026-12-02 15:55:16.323324+00:00

Scaffolded by ``alembic revision`` (no schema change). The data ops below are
hand-added, the documented exception for data migrations (``61cdca34a549``,
``0b546c556b05``).

WHAT IT DOES
------------
Decider rubric r6 adds a 7th category, ``design``: people who design the
product without shipping production code. See
``docs/implementations/designCategory/``.

1. **The category.** Inserts ``design`` ("Design") into ``job_categories`` at
   ``sort_order`` 3, right after Product Manager. 3 has been free since
   ``2e6f81ad4b57`` retired ``project_manager``. ``ADDED_CATEGORIES`` is
   exported so the parity tests and ``tools/generate_taxonomy_artifact.py``
   add it to the base seed, the mirror of ``REMOVED_CATEGORIES``.
2. **The subcategories.** Adds ``product_design`` ("Product & UI Design") and
   ``ux_research`` ("UX Research") under ``design``. The order stays dense:
   category order, then alphabetical. Design's two rows take 27 and 28, so
   Growth moves to 29-32 and Business Ops to 33-41. ``SUBCATEGORY_ROWS`` is the
   FULL dimension after this revision (42 rows) and must equal
   ``enrichment_writer.SUBCATEGORIES_BY_CATEGORY`` (``TestTaxonomyParity``).
3. **No job rows change.** Nothing can be labelled ``design`` before this
   revision (``enrichment_category`` is a real FK onto ``job_categories``), and
   designers labelled under r5 keep those labels until something relabels
   them. Saved filters are untouched too.

LOCKS
-----
``SET LOCAL lock_timeout = '5s'`` first in both directions. Upgrade touches 43
dimension rows. Every statement is an upsert, so a second run changes nothing.

DOWNGRADE
---------
``design`` is an FK target, so its job rows have to let go of it first:
  * every job row labelled ``design`` goes back to the enrichment queue:
    ``enrichment_status``, ``enrichment_claimed_at``, the category, the
    subcategory array and its source become NULL (``subcategory_confidence``
    too). Level and tags stay. The next Decider run labels them with whatever
    rubric the downgraded code ships;
  * a human-corrected row is included, and its lock is lifted (as the admin
    re-enrich does): a human's "design" cannot be expressed without the
    category, and a locked row with a NULL category would never be labelled
    again. The count is logged;
  * saved filters drop ``design`` from ``category`` and the two slugs from
    ``subcategory``;
  * the two subcategory rows are deleted, Growth and Business Ops get their
    ``0b546c556b05`` order back, and the category row is deleted.
"""
from __future__ import annotations

import logging
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


logger = logging.getLogger("alembic.runtime.migration")


# revision identifiers, used by Alembic.
revision: str = '3aefc179b7a2'
down_revision: Union[str, None] = '8ac3f8bf0a74'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


DESIGN = "design"

# (slug, label, sort_order), the shape of 0fa33aca5bda's CATEGORY_SEED.
# Exported so the parity tests and tools/generate_taxonomy_artifact.py IMPORT it.
ADDED_CATEGORIES = [(DESIGN, "Design", 3)]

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
    # Design (2)
    ("product_design", "Product & UI Design", 27, DESIGN),
    ("ux_research", "UX Research", 28, DESIGN),
    # Growth (4)
    ("brand_content_comms", "Brand, Content & Comms", 29, "growth"),
    ("demand_gen_field", "Demand Gen & Field Marketing", 30, "growth"),
    ("performance_lifecycle", "Performance & Lifecycle Marketing", 31, "growth"),
    ("product_marketing", "Product Marketing", 32, "growth"),
    # Business Ops (9)
    ("accounting", "Accounting", 33, "business_ops"),
    ("customer_success_support", "Customer Success & Support", 34, "business_ops"),
    ("finance", "Finance", 35, "business_ops"),
    ("legal_compliance", "Legal & Compliance", 36, "business_ops"),
    ("program_project_mgmt", "Program & Project Management", 37, "business_ops"),
    ("recruiting", "Recruiting", 38, "business_ops"),
    ("sales", "Sales", 39, "business_ops"),
    ("solutions_engineering", "Solutions Engineering", 40, "business_ops"),
    ("supply_chain_procurement", "Supply Chain & Procurement", 41, "business_ops"),
]

ADDED_SLUGS = frozenset({"product_design", "ux_research"})
REMOVED_SLUGS: frozenset[str] = frozenset()

# The rows this revision moves, at the order 0b546c556b05 left them, for downgrade.
_PREVIOUS_ORDER = {
    "brand_content_comms": 27,
    "demand_gen_field": 28,
    "performance_lifecycle": 29,
    "product_marketing": 30,
    "accounting": 31,
    "customer_success_support": 32,
    "finance": 33,
    "legal_compliance": 34,
    "program_project_mgmt": 35,
    "recruiting": 36,
    "sales": 37,
    "solutions_engineering": 38,
    "supply_chain_procurement": 39,
}

_UPSERT_SUBCATEGORY = sa.text(
    "INSERT INTO job_subcategories (slug, label, parent_slug, sort_order) "
    "VALUES (:slug, :label, :parent, :sort_order) "
    "ON CONFLICT (slug) DO UPDATE SET label = EXCLUDED.label, "
    "parent_slug = EXCLUDED.parent_slug, sort_order = EXCLUDED.sort_order"
)


def upgrade() -> None:
    # ### commands auto generated by Alembic - please adjust! ###
    # (empty — no schema change; dimension rows only, see above)
    # ### end Alembic commands ###
    op.execute("SET LOCAL lock_timeout = '5s'")
    bind = op.get_bind()
    # The category first: job_subcategories.parent_slug is a real FK onto it.
    for slug, label, sort_order in ADDED_CATEGORIES:
        bind.execute(
            sa.text(
                "INSERT INTO job_categories (slug, label, sort_order) "
                "VALUES (:slug, :label, :sort_order) "
                "ON CONFLICT (slug) DO UPDATE SET label = EXCLUDED.label, "
                "sort_order = EXCLUDED.sort_order"
            ),
            {"slug": slug, "label": label, "sort_order": sort_order},
        )
    for slug, label, sort_order, parent in SUBCATEGORY_ROWS:
        bind.execute(
            _UPSERT_SUBCATEGORY,
            {"slug": slug, "label": label, "parent": parent, "sort_order": sort_order},
        )


def downgrade() -> None:
    # ### commands auto generated by Alembic - please adjust! ###
    # ### end Alembic commands ###
    op.execute("SET LOCAL lock_timeout = '5s'")
    bind = op.get_bind()
    removed_slugs = sorted(ADDED_SLUGS)

    # 1. Job rows: back to the queue, human locks lifted (see the docstring).
    humans = bind.execute(
        sa.text(
            "SELECT count(*) FROM job_listings jl JOIN job_enrichment je "
            "ON je.source_id = jl.source_id AND je.job_listing_id = jl.id "
            "WHERE jl.enrichment_category = :design AND je.human_corrected_at IS NOT NULL"
        ),
        {"design": DESIGN},
    ).scalar_one()
    bind.execute(
        sa.text(
            "UPDATE job_enrichment je SET subcategory_confidence = NULL, "
            "needs_human = false, human_corrected_at = NULL, human_corrected_by = NULL, "
            "human_decision = NULL "
            "FROM job_listings jl "
            "WHERE je.source_id = jl.source_id AND je.job_listing_id = jl.id "
            "AND jl.enrichment_category = :design"
        ),
        {"design": DESIGN},
    )
    requeued = bind.execute(
        sa.text(
            "UPDATE job_listings SET enrichment_status = NULL, enrichment_claimed_at = NULL, "
            "enrichment_category = NULL, enrichment_subcategories = NULL, "
            "enrichment_subcategory_source = NULL "
            "WHERE enrichment_category = :design"
        ),
        {"design": DESIGN},
    ).rowcount
    remaining = bind.execute(
        sa.text("SELECT count(*) FROM job_listings WHERE enrichment_category = :design"),
        {"design": DESIGN},
    ).scalar_one()
    assert remaining == 0, (
        f"{remaining} job_listings rows still reference {DESIGN!r}; refusing to "
        "DELETE the FK target."
    )
    if humans:
        logger.warning(
            "design category downgrade: lifted the lock on %d human-corrected row(s) "
            "labelled %r; they are back in the enrichment queue", humans, DESIGN,
        )
    logger.info("design category downgrade: %d job row(s) re-queued", requeued)

    # 2. Saved filters (JSONB, no FK: nothing would error, the filter would
    #    just match nothing forever).
    bind.execute(
        sa.text(
            "UPDATE user_saved_filters SET category = category - :design "
            "WHERE category ? :design"
        ),
        {"design": DESIGN},
    )
    bind.execute(
        sa.text(
            "UPDATE user_saved_filters SET subcategory = subcategory - CAST(:slugs AS text[]) "
            "WHERE subcategory ?| CAST(:slugs AS text[])"
        ),
        {"slugs": removed_slugs},
    )

    # 3. The dimension, children before the parent they FK onto.
    bind.execute(
        sa.text("DELETE FROM job_subcategories WHERE slug = ANY(CAST(:slugs AS text[]))"),
        {"slugs": removed_slugs},
    )
    for slug, order in _PREVIOUS_ORDER.items():
        bind.execute(
            sa.text("UPDATE job_subcategories SET sort_order = :o WHERE slug = :s"),
            {"o": order, "s": slug},
        )
    bind.execute(
        sa.text("DELETE FROM job_categories WHERE slug = ANY(CAST(:slugs AS text[]))"),
        {"slugs": [slug for slug, _label, _order in ADDED_CATEGORIES]},
    )
