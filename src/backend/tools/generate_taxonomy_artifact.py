"""Regenerate ``src/backend/taxonomy.json`` — the ONE artifact both repos read.

    cd src/backend && ../../.venv/bin/python tools/generate_taxonomy_artifact.py

NOTE ON THE DIRECTORY NAME: this lives in `tools/`, not `scripts/`, deliberately.
`pyproject.toml` sets `pythonpath = [".", "../.."]` for pytest, so a
`src/backend/scripts/` directory becomes a NAMESPACE PACKAGE that shadows the
repo-root `scripts` package — and `services/database.py` does
`from scripts.shared.database import Connection`. The shadowing is order-dependent
and would fail intermittently rather than loudly.

WHY THE ARTIFACT EXISTS
-----------------------
Every taxonomy guard in this repo is INTRA-repo: code vs migration vs API. The
enricher has its own intra-repo guards. Nothing compared ACROSS the two — which
is exactly how the live drift survived: ``job_categories`` had 7 seeded rows,
``CATEGORY_SLUGS`` had 7, and the enricher's ``taxonomy.CATEGORIES`` had 6, for
months, with every test green on both sides.

This epic widens that surface from 6 slugs to 23. ``taxonomy.json`` is committed
so a consumer can assert set equality against it: the laptop enricher did until it
was removed (2026-11); the frontend's ``enrichmentFallbackParity.test.ts`` still does.

IT IS GENERATED, NOT HAND-TYPED. The inputs are the migration seeds and
``services/enrichment_writer.py``. Hand-editing it would make it a fourth
independent copy of the taxonomy — the precise failure it exists to prevent.

Subcategories (slug, label, sort order, parent) come from the newest seed's
``SUBCATEGORY_ROWS`` (``3aefc179b7a2``, the whole dimension), and must match
``enrichment_writer.SUBCATEGORIES_BY_CATEGORY`` slug-for-slug and
parent-for-parent; ``build_artifact`` raises otherwise.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

_SRC_BACKEND = Path(__file__).resolve().parents[1]
_REPO_ROOT = _SRC_BACKEND.parents[1]
for _p in (str(_SRC_BACKEND), str(_REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from api.services.enrichment_writer import (  # noqa: E402
    CATEGORY_SLUGS,
    LEVEL_SLUGS,
    SUBCATEGORY_PARENT_BY_SLUG,
    SUBCATEGORY_SOURCES,
)

ARTIFACT_PATH = _SRC_BACKEND / "taxonomy.json"


def _load_migration(pattern: str) -> Any:
    path = next((_SRC_BACKEND / "alembic" / "versions").glob(pattern))
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def build_artifact() -> dict[str, Any]:
    """Derive the artifact from the migrations + the code constants."""
    seed = _load_migration("*add_enrichment_tables*.py")
    intern = _load_migration("*add_intern_level*.py")
    retire = _load_migration("*retire_project_manager_category*.py")
    design = _load_migration("*add_design_category*.py")

    # Categories = the base seed, minus REMOVED_CATEGORIES, plus ADDED_CATEGORIES,
    # in sort order.
    removed = set(retire.REMOVED_CATEGORIES)
    categories = [
        {"slug": slug, "label": label, "sort_order": order, "parent_slug": None}
        for slug, label, order in list(seed.CATEGORY_SEED) + list(design.ADDED_CATEGORIES)
        if slug not in removed
    ]
    categories.sort(key=lambda row: row["sort_order"])

    reranked = dict(getattr(intern, "_RERANK", {}))
    levels = [
        {
            "slug": slug,
            "label": label,
            "sort_order": reranked.get(slug, rank),
            "parent_slug": parent,
        }
        for slug, label, rank, parent in list(seed.LEVEL_SEED) + list(intern.ADDED_LEVELS)
    ]
    levels.sort(key=lambda row: row["sort_order"])

    subcategory_seed = design  # the newest seed holds the whole dimension
    subcategories = [
        {"slug": slug, "label": label, "sort_order": order, "parent_slug": parent}
        for slug, label, order, parent in sorted(
            subcategory_seed.SUBCATEGORY_ROWS, key=lambda row: row[2]
        )
    ]

    # Fail here rather than emit a wrong artifact.
    assert {c["slug"] for c in categories} == set(CATEGORY_SLUGS)
    assert {level["slug"] for level in levels} == set(LEVEL_SLUGS)
    assert {s["slug"]: s["parent_slug"] for s in subcategories} == dict(
        SUBCATEGORY_PARENT_BY_SLUG
    )

    return {
        "categories": categories,
        "levels": levels,
        "subcategories": subcategories,
        "subcategory_sources": sorted(SUBCATEGORY_SOURCES),
    }


def main() -> None:
    ARTIFACT_PATH.write_text(json.dumps(build_artifact(), indent=2) + "\n")
    print(f"wrote {ARTIFACT_PATH}")


if __name__ == "__main__":
    main()
