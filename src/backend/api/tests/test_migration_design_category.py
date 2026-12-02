"""The `3aefc179b7a2` migration: the `design` category and its two subcategories.

Two halves:

* PURE (no database): the 42-row dimension against the live rubric and the
  previous seed, and the category row against the rubric's category options.
* ROUND TRIP (its own throwaway database, like
  `test_migration_split_finance_accounting.py`): stamp the parent, upgrade,
  check the category and dimension rows, run it a second time (nothing
  changes), label some jobs `design`, downgrade (they go back to the queue and
  saved filters lose the slugs), upgrade again.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import uuid
from pathlib import Path

import psycopg2
import pytest
from psycopg2.extras import RealDictCursor

from .conftest import _insert_job, _make_job

_REPO_ROOT = Path(__file__).resolve().parents[4]
_ALEMBIC_INI = _REPO_ROOT / "alembic.ini"
_SCRIPT_LOCATION = _REPO_ROOT / "src" / "backend" / "alembic"
_SRC_BACKEND = _REPO_ROOT / "src" / "backend"
if str(_SRC_BACKEND) not in sys.path:
    sys.path.insert(0, str(_SRC_BACKEND))

TEST_DB_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/jobscraper"
)
_PARENT = "8ac3f8bf0a74"
_REV = "3aefc179b7a2"


def _load(pattern: str):
    path = next((_SCRIPT_LOCATION / "versions").glob(pattern))
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MIG = _load("*add_design_category*.py")
PREVIOUS = _load("*split_finance_accounting*.py")
BASE = _load("*0fa33aca5bda*.py")
RETIRE = _load("*retire_project_manager_category*.py")

_RUBRIC = json.loads((_SRC_BACKEND / "api" / "data" / "decider_rubric.json").read_text())

# The categories live before this revision (the base seed minus project_manager).
_LIVE_BEFORE = [
    row for row in BASE.CATEGORY_SEED if row[0] not in set(RETIRE.REMOVED_CATEGORIES)
]


# --- the rows -------------------------------------------------------------------
def test_the_category_is_design_at_the_retired_slot_3():
    assert MIG.ADDED_CATEGORIES == [("design", "Design", 3)]
    # 3 is free: nothing live sits there, and it lands right after Product Manager.
    assert 3 not in {order for _s, _l, order in _LIVE_BEFORE}
    assert ("product_manager", "Product Manager", 2) in _LIVE_BEFORE


def test_the_rubric_asks_exactly_the_live_categories():
    asked = set(_RUBRIC["shared"]["category"]["criteria"])
    live = {slug for slug, _l, _o in _LIVE_BEFORE} | {s for s, _l, _o in MIG.ADDED_CATEGORIES}
    assert asked == live


def test_the_rows_are_exactly_what_the_rubric_decides():
    decided = {
        (slug, category)
        for category, q in _RUBRIC["subcategories"].items()
        for slug in q["criteria"]
        if slug != "none"
    }
    assert {(s, p) for s, _l, _o, p in MIG.SUBCATEGORY_ROWS} == decided


def test_the_dimension_is_42_rows_with_two_for_design():
    slugs = [row[0] for row in MIG.SUBCATEGORY_ROWS]
    assert len(slugs) == len(set(slugs)) == 42
    per_parent: dict[str, int] = {}
    for _slug, _label, _order, parent in MIG.SUBCATEGORY_ROWS:
        per_parent[parent] = per_parent.get(parent, 0) + 1
    assert per_parent == {
        "software_engineering": 19,
        "hardware_engineer": 8,
        "design": 2,
        "growth": 4,
        "business_ops": 9,
    }


def test_only_the_design_rows_are_new_and_only_later_rows_move():
    before = {s: (label, p) for s, label, _o, p in PREVIOUS.SUBCATEGORY_ROWS}
    after = {s: (label, p) for s, label, _o, p in MIG.SUBCATEGORY_ROWS}
    assert set(before) - set(after) == MIG.REMOVED_SLUGS == set()
    assert set(after) - set(before) == MIG.ADDED_SLUGS == {"product_design", "ux_research"}
    assert after["product_design"] == ("Product & UI Design", "design")
    assert after["ux_research"] == ("UX Research", "design")
    for slug in set(before) & set(after):
        assert before[slug] == after[slug], slug

    old_order = {s: o for s, _l, o, _p in PREVIOUS.SUBCATEGORY_ROWS}
    new_order = {s: o for s, _l, o, _p in MIG.SUBCATEGORY_ROWS}
    # Software Engineering and Hardware keep their place; Growth and Business Ops
    # move down two, behind Design's two rows.
    for slug, parent in ((s, p) for s, _l, _o, p in PREVIOUS.SUBCATEGORY_ROWS):
        shift = 2 if parent in ("growth", "business_ops") else 0
        assert new_order[slug] == old_order[slug] + shift, slug
    # The downgrade puts exactly the moved rows back where they were.
    assert MIG._PREVIOUS_ORDER == {
        s: o for s, _l, o, p in PREVIOUS.SUBCATEGORY_ROWS if p in ("growth", "business_ops")
    }


def test_the_order_is_dense_and_grouped_by_the_new_category_order():
    category_order = {s: o for s, _l, o in _LIVE_BEFORE + MIG.ADDED_CATEGORIES}
    rows = sorted(MIG.SUBCATEGORY_ROWS, key=lambda row: row[2])
    assert [row[2] for row in rows] == list(range(42))
    assert rows == sorted(rows, key=lambda row: (category_order[row[3]], row[0]))
    assert [row[0] for row in rows[27:29]] == ["product_design", "ux_research"]


# --- the round trip ---------------------------------------------------------------
def _is_prod_like(url: str) -> bool:
    lowered = url.lower()
    return ".railway." in lowered or "prod" in lowered


def _seed_world(conn) -> None:
    """The world `8ac3f8bf0a74` leaves: six categories, the 40-row dimension,
    one labelled Growth job and two saved filters."""
    cur = conn.cursor()
    for slug, label, order in _LIVE_BEFORE:
        cur.execute(
            "INSERT INTO job_categories (slug, label, sort_order) VALUES (%s, %s, %s)",
            (slug, label, order),
        )
    for slug, label, order, parent in PREVIOUS.SUBCATEGORY_ROWS:
        cur.execute(
            "INSERT INTO job_subcategories (slug, label, parent_slug, sort_order) "
            "VALUES (%s, %s, %s, %s)",
            (slug, label, parent, order),
        )
    cur.execute(
        "INSERT INTO job_levels (slug, label, rank, parent_slug) VALUES ('mid', 'Mid', 3, NULL)"
    )
    for user_id in ("u-design", "u-growth"):
        cur.execute(
            "INSERT INTO users (id, auth0_id, email, created_at, updated_at) "
            "VALUES (%s, %s, %s, now()::text, now()::text)",
            (user_id, f"auth0|{user_id}", f"{user_id}@example.test"),
        )
        cur.execute(
            "INSERT INTO user_saved_filters (user_id, category, subcategory) "
            "VALUES (%s, %s::jsonb, %s::jsonb)",
            (user_id, json.dumps(["growth"]), json.dumps(["brand_content_comms"])),
        )
    conn.commit()
    _job(conn, "growth", "growth", ["brand_content_comms"], conf=0.9)


def _job(conn, job_id, category, subs, *, conf=None, human=False) -> None:
    _insert_job(conn, _make_job({
        "id": job_id, "source_id": "mig", "status": "OPEN",
        "enrichment_status": "done", "enrichment_category": category,
        "enrichment_level": "mid",
        "enrichment_subcategories": subs, "enrichment_subcategory_source": "classify",
    }))
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO job_enrichment (source_id, job_listing_id, taxonomy_version, "
        "subcategory_confidence, human_corrected_at, human_decision) "
        "VALUES ('mig', %s, 'pplx-decider-v1.3+r6.test', %s, "
        "CASE WHEN %s THEN now() END, CASE WHEN %s THEN 'corrected' END)",
        (job_id, conf, human, human),
    )
    conn.commit()


def _categories(conn) -> list[tuple]:
    cur = conn.cursor()
    cur.execute("SELECT slug, label, sort_order FROM job_categories ORDER BY sort_order")
    return [(r["slug"], r["label"], r["sort_order"]) for r in cur.fetchall()]


def _dimension(conn) -> list[tuple]:
    cur = conn.cursor()
    cur.execute(
        "SELECT slug, label, sort_order, parent_slug FROM job_subcategories ORDER BY sort_order"
    )
    return [(r["slug"], r["label"], r["sort_order"], r["parent_slug"]) for r in cur.fetchall()]


def _jobs(conn) -> dict:
    cur = conn.cursor()
    cur.execute(
        "SELECT jl.id, jl.enrichment_status AS status, jl.enrichment_category AS cat, "
        "jl.enrichment_level AS level, jl.enrichment_subcategories AS subs, "
        "jl.enrichment_subcategory_source AS src, je.subcategory_confidence AS conf, "
        "je.human_corrected_at IS NOT NULL AS locked "
        "FROM job_listings jl JOIN job_enrichment je "
        "ON je.source_id = jl.source_id AND je.job_listing_id = jl.id"
    )
    return {
        r["id"]: (r["status"], r["cat"], r["level"], r["subs"], r["src"], r["conf"], r["locked"])
        for r in cur.fetchall()
    }


def _filters(conn) -> dict:
    cur = conn.cursor()
    cur.execute("SELECT user_id, category, subcategory FROM user_saved_filters")
    return {r["user_id"]: (r["category"], r["subcategory"]) for r in cur.fetchall()}


GROWTH_JOB = ("done", "growth", "mid", ["brand_content_comms"], "classify", 0.9, False)


@pytest.mark.skipif(
    _is_prod_like(TEST_DB_URL),
    reason="refusing to run migration roundtrip against a prod-like TEST_DATABASE_URL",
)
def test_upgrade_downgrade_upgrade(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PYTEST_SCHEMA", raising=False)
    db = f"migrate_design_{uuid.uuid4().hex[:8]}"
    maintenance_url = TEST_DB_URL.rsplit("/", 1)[0] + "/postgres"
    maint = psycopg2.connect(maintenance_url)
    maint.autocommit = True
    maint.cursor().execute(f'CREATE DATABASE "{db}"')
    maint.close()
    url = TEST_DB_URL.rsplit("/", 1)[0] + f"/{db}"
    monkeypatch.setenv("DATABASE_URL", url)

    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine

    from api.db_models import Base

    def connect():
        return psycopg2.connect(url, cursor_factory=RealDictCursor)

    upgraded_categories = sorted(
        _LIVE_BEFORE + MIG.ADDED_CATEGORIES, key=lambda row: row[2]
    )

    try:
        engine = create_engine(url)
        Base.metadata.create_all(engine)
        engine.dispose()

        conn = connect()
        try:
            _seed_world(conn)
        finally:
            conn.close()

        cfg = Config(str(_ALEMBIC_INI))
        cfg.set_main_option("sqlalchemy.url", url)
        cfg.set_main_option("script_location", str(_SCRIPT_LOCATION))
        cfg.config_file_name = None
        command.stamp(cfg, _PARENT)
        command.upgrade(cfg, _REV)

        conn = connect()
        try:
            assert _categories(conn) == upgraded_categories
            assert ("design", "Design", 3) in _categories(conn)
            assert _dimension(conn) == sorted(MIG.SUBCATEGORY_ROWS, key=lambda row: row[2])
            # No job row or saved filter changes on the way up.
            assert _jobs(conn) == {"growth": GROWTH_JOB}
            assert _filters(conn)["u-growth"] == (["growth"], ["brand_content_comms"])
        finally:
            conn.close()

        # SAFE TO RUN TWICE: the whole revision again changes nothing.
        command.stamp(cfg, _PARENT)
        command.upgrade(cfg, _REV)
        conn = connect()
        try:
            assert _categories(conn) == upgraded_categories
            assert _dimension(conn) == sorted(MIG.SUBCATEGORY_ROWS, key=lambda row: row[2])

            # What r6 and an admin do next: design labels land (the FK accepts them).
            _job(conn, "designer", "design", ["product_design"], conf=0.8)
            _job(conn, "researcher", "design", ["ux_research"], conf=0.7, human=True)
            cur = conn.cursor()
            cur.execute(
                "UPDATE user_saved_filters SET category = %s::jsonb, subcategory = %s::jsonb "
                "WHERE user_id = 'u-design'",
                (
                    json.dumps(["design", "growth"]),
                    json.dumps(["product_design", "brand_content_comms", "ux_research"]),
                ),
            )
            conn.commit()
        finally:
            conn.close()

        command.downgrade(cfg, _PARENT)

        conn = connect()
        try:
            assert _categories(conn) == sorted(_LIVE_BEFORE, key=lambda row: row[2])
            assert _dimension(conn) == sorted(PREVIOUS.SUBCATEGORY_ROWS, key=lambda row: row[2])
            assert _jobs(conn) == {
                # Back in the queue, level kept; the human's lock lifted.
                "designer": (None, None, "mid", None, None, None, False),
                "researcher": (None, None, "mid", None, None, None, False),
                "growth": GROWTH_JOB,
            }
            assert _filters(conn) == {
                "u-design": (["growth"], ["brand_content_comms"]),
                "u-growth": (["growth"], ["brand_content_comms"]),
            }
        finally:
            conn.close()

        command.upgrade(cfg, _REV)

        conn = connect()
        try:
            assert _categories(conn) == upgraded_categories
            assert _dimension(conn) == sorted(MIG.SUBCATEGORY_ROWS, key=lambda row: row[2])
            assert _jobs(conn)["growth"] == GROWTH_JOB
        finally:
            conn.close()
    finally:
        maint = psycopg2.connect(maintenance_url)
        maint.autocommit = True
        cur = maint.cursor()
        cur.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = %s AND pid <> pg_backend_pid()",
            (db,),
        )
        cur.execute(f'DROP DATABASE IF EXISTS "{db}"')
        maint.close()
