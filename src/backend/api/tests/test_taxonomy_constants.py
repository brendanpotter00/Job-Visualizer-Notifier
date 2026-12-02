"""SCHEMA-3a: freeze the subcategory taxonomy constants (all five categories).

`services/enrichment_writer.py` is the CODE ARBITER for the three facet
dimensions — the migration seed, the frontend fallback constant and the
Decider rubric's options all have to agree with it. These are pure-constant
assertions: no DB, no app, no migration, so they run in the bare
`cd src/backend && pytest` step and fail on the branch that introduces the typo
rather than at seed time.

The sorted-list assertion is the load-bearing one. A count check alone passes a
rename; a set check alone passes a reordering of the seed's sort_order.
"""

from __future__ import annotations

from api.services.enrichment_writer import (
    CATEGORY_SLUGS,
    DEFAULT_SUBCATEGORY_SOURCE,
    LEVEL_SLUGS,
    MAX_SUBCATEGORIES,
    SUBCATEGORIES_BY_CATEGORY,
    SUBCATEGORY_FILTER_EXPANSION,
    SUBCATEGORY_PARENT_BY_SLUG,
    SUBCATEGORY_SLUGS,
    SUBCATEGORY_SOURCES,
    subcategories_for,
)

# The canonical 42, per category, sorted. Duplicated here ON PURPOSE — a test
# that derives its expectation from the code under test asserts nothing. The
# slugs added with the Decider rubrics r3, r4 (r4 split Business Ops'
# `finance_accounting` into `finance` and `accounting`) and r6 (the `design`
# category) are typed out by hand, NOT read from the map, because the
# independence is the whole assertion.
EXPECTED_SUBCATEGORIES = {
    "software_engineering": [
        "ai_engineering",
        "ai_research",
        "backend",
        "data_engineering",
        "devops_sre",
        "embedded_systems",
        "forward_deployed",
        "frontend",
        "full_stack",
        "growth_engineering",
        "infrastructure_platform",
        "low_level_systems",
        "ml_engineering",
        "mobile",
        "product_engineering",
        "qa_testing",
        "quantitative",
        "robotics_autonomy",
        "security",
    ],
    "hardware_engineer": [
        "electrical_hardware",
        "hardware_test",
        "manufacturing_process",
        "mechanical",
        "rf_wireless",
        "silicon_design",
        "silicon_verification",
        "systems_engineering",
    ],
    "design": [
        "product_design",
        "ux_research",
    ],
    "growth": [
        "brand_content_comms",
        "demand_gen_field",
        "performance_lifecycle",
        "product_marketing",
    ],
    "business_ops": [
        "accounting",
        "customer_success_support",
        "finance",
        "legal_compliance",
        "program_project_mgmt",
        "recruiting",
        "sales",
        "solutions_engineering",
        "supply_chain_procurement",
    ],
}


def test_there_are_exactly_forty_two_subcategories() -> None:
    assert len(SUBCATEGORY_SLUGS) == 42
    assert {c: len(s) for c, s in SUBCATEGORIES_BY_CATEGORY.items()} == {
        "software_engineering": 19,
        "hardware_engineer": 8,
        "design": 2,
        "growth": 4,
        "business_ops": 9,
    }


def test_the_map_matches_the_canonical_lists_exactly() -> None:
    """Freezes every category's enum against a typo, a rename and a move."""
    assert {c: sorted(s) for c, s in SUBCATEGORIES_BY_CATEGORY.items()} == EXPECTED_SUBCATEGORIES


def test_a_slug_belongs_to_exactly_one_category() -> None:
    """`job_subcategories.slug` is the PK, so a slug names its parent."""
    seen: list[str] = [s for slugs in SUBCATEGORIES_BY_CATEGORY.values() for s in slugs]
    assert len(seen) == len(set(seen)) == len(SUBCATEGORY_SLUGS)
    for category, slugs in SUBCATEGORIES_BY_CATEGORY.items():
        for slug in slugs:
            assert SUBCATEGORY_PARENT_BY_SLUG[slug] == category


def test_subcategories_are_disjoint_from_the_other_two_dimensions() -> None:
    """The arrow never runs backwards: no slug means two different things."""
    assert SUBCATEGORY_SLUGS.isdisjoint(CATEGORY_SLUGS)
    assert SUBCATEGORY_SLUGS.isdisjoint(LEVEL_SLUGS)


def test_every_parent_is_a_real_category_and_two_have_none() -> None:
    assert set(SUBCATEGORIES_BY_CATEGORY) <= CATEGORY_SLUGS
    assert CATEGORY_SLUGS - set(SUBCATEGORIES_BY_CATEGORY) == {
        "product_manager",
        "data_scientist",
    }


def test_subcategories_for_is_empty_for_a_category_without_any() -> None:
    assert subcategories_for("product_manager") == frozenset()
    assert subcategories_for(None) == frozenset()
    assert subcategories_for("not_a_category") == frozenset()
    assert subcategories_for("business_ops") == SUBCATEGORIES_BY_CATEGORY["business_ops"]
    assert subcategories_for("design") == frozenset({"product_design", "ux_research"})


def test_max_subcategories_is_two() -> None:
    assert MAX_SUBCATEGORIES == 2


def test_filter_expansion_has_exactly_two_keys_and_both_reach_full_stack() -> None:
    """One-way: selecting Full Stack stays exact, so it is not a key."""
    assert set(SUBCATEGORY_FILTER_EXPANSION) == {"frontend", "backend"}
    for selected, expanded in SUBCATEGORY_FILTER_EXPANSION.items():
        assert selected in expanded
        assert "full_stack" in expanded
    assert "full_stack" not in SUBCATEGORY_FILTER_EXPANSION


def test_every_expansion_slug_is_a_real_subcategory() -> None:
    for expanded in SUBCATEGORY_FILTER_EXPANSION.values():
        assert set(expanded) <= SUBCATEGORIES_BY_CATEGORY["software_engineering"]


def test_subcategory_sources_are_exactly_the_five() -> None:
    """`backfill_failed` is deliberately absent — a failed row stays NULL."""
    assert SUBCATEGORY_SOURCES == {"rule", "classify", "backfill", "judge", "human"}
    assert DEFAULT_SUBCATEGORY_SOURCE in SUBCATEGORY_SOURCES
