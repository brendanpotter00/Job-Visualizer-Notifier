"""SCHEMA-15: the cross-repo taxonomy artifact, and the JVN half of the check.

WHY THIS FILE EXISTS
--------------------
Every other taxonomy guard in this repo is INTRA-repo — code vs migration
(`TestTaxonomyParity`), code vs API (`test_facets_catalog`), code vs itself
(`test_taxonomy_constants`). The enricher has its own intra-repo guards. Nothing
compared ACROSS the two repos, which is exactly how the live drift survived:
`job_categories` had 7 seeded rows, `CATEGORY_SLUGS` had 7, and the enricher's
`taxonomy.CATEGORIES` had 6, for months, with every test green on both sides.

`src/backend/taxonomy.json` is the ONE artifact both repos read. This file is the
JVN half: it asserts FOUR-WAY equality in one place —

    taxonomy.json  ==  enrichment_writer's slug sets
                   ==  the migration seeds
                   ==  what get_facets actually returns

so editing ANY ONE of the four alone fails here. The enricher half that
vendored this file went with the laptop enricher (2026-11); the frontend's
`enrichmentFallbackParity.test.ts` still reads it.

Runs in the existing `backend` CI job (`cd src/backend && pytest`) with no
workflow change.

The subcategory arm against the DATABASE is full equality (slug, label, order,
parent): the dimension is seeded in prod, and the module fixture seeds the
post-migration table.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from api.services.enrichment_monitor import get_facets
from api.services.enrichment_writer import (
    CATEGORY_SLUGS,
    LEVEL_SLUGS,
    SUBCATEGORY_PARENT_BY_SLUG,
    SUBCATEGORY_SLUGS,
    SUBCATEGORY_SOURCES,
)

from .test_internal_enrichment import _enrichment_isolation  # noqa: F401 — autouse

_SRC_BACKEND = Path(__file__).resolve().parents[2]
_ARTIFACT = _SRC_BACKEND / "taxonomy.json"


@pytest.fixture(scope="module")
def artifact() -> dict:
    assert _ARTIFACT.exists(), (
        f"{_ARTIFACT} is missing. Regenerate it with "
        "`cd src/backend && python tools/generate_taxonomy_artifact.py` — it is "
        "GENERATED from the migrations + enrichment_writer, never hand-typed."
    )
    return json.loads(_ARTIFACT.read_text())


def _slugs(rows: list[dict]) -> set[str]:
    return {row["slug"] for row in rows}


class TestArtifactMatchesCode:
    """Arm 1: taxonomy.json == the code constants."""

    def test_categories(self, artifact):
        assert _slugs(artifact["categories"]) == set(CATEGORY_SLUGS)

    def test_levels(self, artifact):
        assert _slugs(artifact["levels"]) == set(LEVEL_SLUGS)

    def test_subcategories(self, artifact):
        assert _slugs(artifact["subcategories"]) == set(SUBCATEGORY_SLUGS)

    def test_subcategory_parents(self, artifact):
        assert {r["slug"]: r["parent_slug"] for r in artifact["subcategories"]} == dict(
            SUBCATEGORY_PARENT_BY_SLUG
        )

    def test_subcategory_sources(self, artifact):
        """⚠ THE ONE ENUM WITH NO OTHER PARITY TEST ANYWHERE.

        `subcategory_source` is also the column a SCOPED ROLLBACK keys on — if
        the two repos disagree about its values, an admin reset for 'backfill'
        silently matches zero rows while reporting success.
        """
        assert set(artifact["subcategory_sources"]) == set(SUBCATEGORY_SOURCES)
        assert artifact["subcategory_sources"] == sorted(SUBCATEGORY_SOURCES)


class TestArtifactMatchesMigrations:
    """Arm 2: taxonomy.json == the migration seeds (minus REMOVED_CATEGORIES,
    plus ADDED_CATEGORIES)."""

    def test_categories_match_the_seed_minus_removals_plus_additions(self, artifact):
        from .test_internal_enrichment import _load_enrichment_migration

        seed = _load_enrichment_migration()
        retire = _load_enrichment_migration("*retire_project_manager_category*.py")
        design = _load_enrichment_migration("*add_design_category*.py")
        expected = {slug for slug, _label, _order in seed.CATEGORY_SEED}
        expected -= set(retire.REMOVED_CATEGORIES)
        expected |= {slug for slug, _label, _order in design.ADDED_CATEGORIES}
        assert _slugs(artifact["categories"]) == expected

    def test_levels_match_the_seed_plus_additions(self, artifact):
        from .test_internal_enrichment import _load_enrichment_migration

        seed = _load_enrichment_migration()
        intern = _load_enrichment_migration("*add_intern_level*.py")
        expected = {slug for slug, _l, _r, _p in seed.LEVEL_SEED}
        expected |= {slug for slug, _l, _r, _p in intern.ADDED_LEVELS}
        assert _slugs(artifact["levels"]) == expected

    def test_category_labels_and_order_match_the_seed(self, artifact):
        from .test_internal_enrichment import _load_enrichment_migration

        seed = _load_enrichment_migration()
        design = _load_enrichment_migration("*add_design_category*.py")
        seeded = {
            slug: (label, order)
            for slug, label, order in list(seed.CATEGORY_SEED) + list(design.ADDED_CATEGORIES)
        }
        for row in artifact["categories"]:
            assert (row["label"], row["sort_order"]) == seeded[row["slug"]]
        # In display order, Design right after Product Manager.
        assert [row["slug"] for row in artifact["categories"]] == [
            "software_engineering", "hardware_engineer", "product_manager", "design",
            "data_scientist", "growth", "business_ops",
        ]


class TestArtifactMatchesTheApi:
    """Arm 3: taxonomy.json == what get_facets actually serves."""

    def test_categories_and_levels(self, artifact, db_conn):
        facets = get_facets(db_conn)
        assert _slugs(facets["categories"]) == _slugs(artifact["categories"])
        assert _slugs(facets["levels"]) == _slugs(artifact["levels"])

    def test_subcategories_are_equal_with_parents_and_order(self, artifact, db_conn):
        """What get_facets serves (the fixture seeds the post-migration table)
        equals the artifact row for row, parents and order included."""
        facets = get_facets(db_conn)
        served = [
            (r["slug"], r["label"], r["sort_order"], r["parent_slug"])
            for r in facets["subcategories"]
        ]
        assert served == [
            (r["slug"], r["label"], r["sort_order"], r["parent_slug"])
            for r in sorted(artifact["subcategories"], key=lambda r: r["sort_order"])
        ]


class TestArtifactShape:
    def test_every_row_has_the_four_keys(self, artifact):
        for facet in ("categories", "levels", "subcategories"):
            for row in artifact[facet]:
                assert set(row) == {"slug", "label", "sort_order", "parent_slug"}
                assert isinstance(row["label"], str) and row["label"]

    def test_every_subcategory_parent_is_a_category(self, artifact):
        parents = {row["parent_slug"] for row in artifact["subcategories"]}
        assert parents == {
            "software_engineering", "hardware_engineer", "design", "growth", "business_ops"
        }
        assert parents <= _slugs(artifact["categories"])

    def test_categories_carry_no_parent(self, artifact):
        assert {row["parent_slug"] for row in artifact["categories"]} == {None}

    def test_subcategory_sort_order_is_dense_and_grouped_by_category(self, artifact):
        """One dense order: category order, then alphabetical within it."""
        category_order = {r["slug"]: r["sort_order"] for r in artifact["categories"]}
        rows = sorted(artifact["subcategories"], key=lambda r: r["sort_order"])
        assert [r["sort_order"] for r in rows] == list(range(42))
        assert rows == sorted(
            rows, key=lambda r: (category_order[r["parent_slug"]], r["slug"])
        )

    def test_the_three_dimensions_are_pairwise_disjoint(self, artifact):
        cats = _slugs(artifact["categories"])
        levels = _slugs(artifact["levels"])
        subs = _slugs(artifact["subcategories"])
        assert cats.isdisjoint(levels)
        assert cats.isdisjoint(subs)
        assert levels.isdisjoint(subs)


def test_the_artifact_is_reproducible_from_its_inputs():
    """⚠ THE ONE THAT MAKES THE OTHERS HONEST.

    The committed file must be byte-reconstructible from the migrations + the
    code constants. Without this, someone could hand-edit `taxonomy.json` into
    agreement and the four-way check would pass while the artifact had become a
    fourth independent copy of the taxonomy — the exact thing it exists to
    prevent.
    """
    import importlib.util

    generator_path = _SRC_BACKEND / "tools" / "generate_taxonomy_artifact.py"
    spec = importlib.util.spec_from_file_location("gen_taxonomy", generator_path)
    assert spec is not None and spec.loader is not None
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)

    expected = json.dumps(gen.build_artifact(), indent=2) + "\n"
    assert _ARTIFACT.read_text() == expected, (
        "taxonomy.json is out of date or was hand-edited. Regenerate it: "
        "cd src/backend && python tools/generate_taxonomy_artifact.py"
    )
