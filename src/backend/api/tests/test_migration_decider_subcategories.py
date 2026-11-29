"""The `61cdca34a549` migration: 22 more subcategories + the reasoning backfill.

Two halves:

* PURE (no database): the frozen reasoning parser, the writer-rules mapping
  (`shippable`) and the backfill planner, against every line shape
  `labels.reasoning()` writes plus garbage.
* ROUND TRIP (its own throwaway database, like
  `test_migration_job_subcategories.py`): stamp the parent, upgrade, check the
  39 rows and what the backfill wrote and skipped, run the migration a second
  time (nothing changes), downgrade.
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
_PARENT = "ada19ecb6f55"
_REV = "61cdca34a549"


def _load(pattern: str):
    path = next((_SCRIPT_LOCATION / "versions").glob(pattern))
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MIG = _load("*decider_subcategories_for_every_category*.py")
OLD_SEED = _load("*seed_job_subcategories*.py")


# --- the dimension rows -------------------------------------------------------
def test_the_dimension_is_39_rows_and_22_are_new():
    slugs = [row[0] for row in MIG.SUBCATEGORY_ROWS]
    assert len(slugs) == len(set(slugs)) == 39
    old = {row[0] for row in OLD_SEED.ADDED_SUBCATEGORIES}
    assert set(slugs) - old == set(MIG.ADDED_SLUGS)
    assert len(MIG.ADDED_SLUGS) == 22
    per_parent = {}
    for slug, _label, _order, parent in MIG.SUBCATEGORY_ROWS:
        per_parent.setdefault(parent, set()).add(slug)
    assert {p: len(s) for p, s in per_parent.items()} == {
        "software_engineering": 19,
        "hardware_engineer": 8,
        "growth": 4,
        "business_ops": 8,
    }


def test_the_new_rows_are_exactly_what_the_rubric_decides():
    rubric = json.loads((_SRC_BACKEND / "api" / "data" / "decider_rubric.json").read_text())
    decided = {
        (slug, category)
        for category, q in rubric["subcategories"].items()
        for slug in q["criteria"]
        if slug != "none"
    }
    assert {(s, p) for s, _l, _o, p in MIG.SUBCATEGORY_ROWS} == decided


def test_labels_are_human_and_unique():
    labels = [row[1] for row in MIG.SUBCATEGORY_ROWS]
    assert len(labels) == len(set(labels))
    for label in labels:
        assert label[0].isupper() and "_" not in label
    by_slug = {row[0]: row[1] for row in MIG.SUBCATEGORY_ROWS}
    assert by_slug["program_project_mgmt"] == "Program & Project Management"
    # Kernel/compiler work has its own row now, so the old label would overlap.
    assert by_slug["embedded_systems"] == "Embedded Systems"
    assert by_slug["low_level_systems"] == "Low-Level Systems"


# --- the parser -----------------------------------------------------------------
P = MIG.parse_reasoning


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (
            "decider r3: category business_ops 0.98; level mid 0.31; "
            "subcategories program_project_mgmt 0.81 (shipped None)",
            ("business_ops", [("program_project_mgmt", 0.81)]),
        ),
        (
            "decider r3: category software_engineering 0.99; level senior 0.92; "
            "subcategories none",
            ("software_engineering", []),
        ),
        (
            "decider r3: category software_engineering 0.97; level mid 0.55; "
            "subcategories infrastructure_platform 0.61, low_level_systems 0.30 "
            "(shipped ['infrastructure_platform'])",
            (
                "software_engineering",
                [("infrastructure_platform", 0.61), ("low_level_systems", 0.30)],
            ),
        ),
        (
            "decider r3: category software_engineering 0.99; level mid 0.50; "
            "subcategories backend 0.71, ai_engineering 0.27",
            ("software_engineering", [("backend", 0.71), ("ai_engineering", 0.27)]),
        ),
        # `?` = Decider gave no probability.
        (
            "decider r3: category growth ?; level ? ?; subcategories product_marketing ?",
            None,  # a `?` LEVEL slug is not a slug: the line is not in the format
        ),
        (
            "decider r3: category growth ?; level mid ?; subcategories product_marketing ?",
            ("growth", [("product_marketing", None)]),
        ),
        # An unknown slug still PARSES; `shippable` is what drops it.
        (
            "decider r9: category hardware_engineer 0.90; level mid 0.40; "
            "subcategories optics 0.60 (shipped None)",
            ("hardware_engineer", [("optics", 0.60)]),
        ),
        (
            "decider r3: category product_manager 0.95; level senior 0.70; "
            "subcategories none (shipped [])",
            ("product_manager", []),
        ),
    ],
)
def test_parse_reasoning_reads_every_shape_the_labeller_writes(line, expected):
    assert P(line) == expected


@pytest.mark.parametrize(
    "line",
    [
        None,
        "",
        "old model",
        "because",
        "decider r3: category business_ops 0.98; level mid 0.31",
        "decider r3: category Business_Ops 0.98; level mid 0.31; subcategories none",
        "decider r3: category business_ops 0.98; level mid 0.31; subcategories sales",
        "decider r3: category business_ops 0.98; level mid 0.31; subcategories sales 0.8 extra",
        "v7: category business_ops; subcategories sales 0.8",
    ],
)
def test_garbage_does_not_parse(line):
    assert P(line) is None


def test_parse_matches_what_labels_reasoning_writes():
    """The parser reads the LIVE formatter's output, not just hand-typed lines."""
    from api.services.decider import labels as L

    label = L.DeciderLabel(
        category="business_ops", category_probs={"business_ops": 0.98},
        level="mid", level_probs={"mid": 0.31},
        subcategories=["sales", "recruiting"],
        subcategory_probs={"sales": 0.7, "recruiting": 0.29},
    )
    for shipped in (None, ["sales"], ["sales", "recruiting"]):
        assert P(L.reasoning(label, shipped, "r3")) == (
            "business_ops", [("sales", 0.7), ("recruiting", 0.29)]
        )


# --- the writer rules -----------------------------------------------------------
@pytest.mark.parametrize(
    ("category", "subs", "expected"),
    [
        ("business_ops", [("sales", 0.8)], ["sales"]),
        ("business_ops", [], []),
        ("hardware_engineer", [("silicon_design", 0.6), ("silicon_verification", 0.3)],
         ["silicon_design", "silicon_verification"]),
        ("software_engineering", [("ai_research", 0.9)], ["ai_research"]),
        # A slug of another category or an unknown one: dropped as second,
        # and NULL (not evaluated) as primary.
        ("growth", [("product_marketing", 0.5), ("sales", 0.3)], ["product_marketing"]),
        ("growth", [("sales", 0.5)], None),
        ("hardware_engineer", [("optics", 0.6)], None),
        ("software_engineering", [("backend", 0.6), ("optics", 0.3)], ["backend"]),
        # full_stack suppresses its halves; at most two; deduped.
        ("software_engineering", [("frontend", 0.5), ("full_stack", 0.4)], ["full_stack"]),
        ("software_engineering", [("backend", 0.5), ("backend", 0.4)], ["backend"]),
        ("software_engineering", [("mobile", 0.4), ("security", 0.3), ("qa_testing", 0.3)],
         ["mobile", "security"]),
        # No subcategories for these categories at all.
        ("product_manager", [], None),
        ("data_scientist", [("ml_engineering", 0.5)], None),
        (None, [("sales", 0.5)], None),
    ],
)
def test_shippable_follows_the_writer(category, subs, expected):
    assert MIG.shippable(category, subs) == expected


def _row(job_id, category, reasoning, current=None):
    return {"source_id": "s", "id": job_id, "category": category,
            "current": current, "reasoning": reasoning}


def test_plan_writes_only_what_changes_with_the_primary_confidence():
    rows = [
        _row("bo", "business_ops", "decider r3: category business_ops 0.98; level mid 0.31; "
             "subcategories program_project_mgmt 0.81 (shipped None)"),
        _row("bo-none", "business_ops",
             "decider r3: category business_ops 0.9; level mid 0.3; subcategories none"),
        _row("pm", "product_manager",
             "decider r3: category product_manager 0.9; level mid 0.3; subcategories none"),
        _row("swe-same", "software_engineering",
             "decider r3: category software_engineering 0.9; level mid 0.3; "
             "subcategories backend 0.70", current=["backend"]),
        _row("swe-second", "software_engineering",
             "decider r3: category software_engineering 0.9; level mid 0.3; "
             "subcategories backend 0.70, ai_research 0.28 (shipped ['backend'])",
             current=["backend"]),
        _row("mismatch", "growth",
             "decider r3: category business_ops 0.9; level mid 0.3; subcategories sales 0.9"),
        _row("garbage", "business_ops", "old model"),
        _row("q", "growth",
             "decider r3: category growth ?; level mid ?; subcategories product_marketing ?"),
    ]
    writes, stats = MIG.plan_backfill(rows)
    assert {w["id"]: (w["subs"], w["conf"]) for w in writes} == {
        "bo": (["program_project_mgmt"], 0.81),
        "bo-none": ([], None),
        "swe-second": (["backend", "ai_research"], 0.70),
        "q": (["product_marketing"], None),
    }
    assert stats["unchanged"] == 1
    assert stats["no_subcategories"] == 1
    assert stats["category_mismatch"] == 1
    assert stats["unparsed"] == 1


# --- the round trip ---------------------------------------------------------------
def _is_prod_like(url: str) -> bool:
    lowered = url.lower()
    return ".railway." in lowered or "prod" in lowered


REASON = "decider r3: category {cat} 0.95; level mid 0.40; subcategories {subs}"
DECIDER_STAMP = "pplx-decider-v1.3+r3.051c3afe4f"


def _seed_world(conn) -> None:
    cur = conn.cursor()
    for slug, label, order in [
        ("software_engineering", "Software Engineering", 0),
        ("hardware_engineer", "Hardware Engineer", 1),
        ("product_manager", "Product Manager", 2),
        ("data_scientist", "Data Scientist", 4),
        ("growth", "Growth", 5),
        ("business_ops", "Business Ops", 6),
    ]:
        cur.execute(
            "INSERT INTO job_categories (slug, label, sort_order) VALUES (%s, %s, %s)",
            (slug, label, order),
        )
    for slug, label, order, parent in OLD_SEED.ADDED_SUBCATEGORIES:
        cur.execute(
            "INSERT INTO job_subcategories (slug, label, parent_slug, sort_order) "
            "VALUES (%s, %s, %s, %s)",
            (slug, label, parent, order),
        )
    conn.commit()

    def job(job_id, category, reasoning, *, stamp=DECIDER_STAMP, status="OPEN",
            current=None, source=None, human=False, conf=None):
        _insert_job(conn, _make_job({
            "id": job_id, "source_id": "mig", "status": status,
            "enrichment_status": "done", "enrichment_category": category,
            "enrichment_level": None,
            "enrichment_subcategories": current, "enrichment_subcategory_source": source,
        }))
        cur.execute(
            "INSERT INTO job_enrichment (source_id, job_listing_id, taxonomy_version, "
            "classify_reasoning, subcategory_confidence, human_corrected_at) "
            "VALUES ('mig', %s, %s, %s, %s, CASE WHEN %s THEN now() END)",
            (job_id, stamp, reasoning, conf, human),
        )
        conn.commit()

    sales = REASON.format(cat="business_ops", subs="sales 0.81 (shipped None)")
    job("w-sales", "business_ops", sales)
    job("w-none", "hardware_engineer", REASON.format(cat="hardware_engineer", subs="none"))
    job("w-second", "software_engineering",
        REASON.format(cat="software_engineering",
                      subs="ml_engineering 0.60, ai_research 0.30 "
                           "(shipped ['ml_engineering'])"),
        current=["ml_engineering"], source="classify", conf=0.6)
    job("w-research", "software_engineering",
        REASON.format(cat="software_engineering", subs="ai_research 0.90 (shipped None)"))
    job("same", "software_engineering",
        REASON.format(cat="software_engineering", subs="backend 0.70"),
        current=["backend"], source="classify", conf=0.7)
    job("pm", "product_manager", REASON.format(cat="product_manager", subs="none"))
    job("human", "business_ops", sales, human=True)
    job("human-subs", "business_ops", sales, current=["recruiting"], source="human")
    job("old-model", "business_ops", sales, stamp="v7+abc")
    job("closed", "business_ops", sales, status="CLOSED")
    job("garbage", "business_ops", "old model")


def _state(conn) -> dict:
    cur = conn.cursor()
    cur.execute(
        "SELECT jl.id, jl.enrichment_subcategories AS subs, "
        "jl.enrichment_subcategory_source AS src, je.subcategory_confidence AS conf "
        "FROM job_listings jl JOIN job_enrichment je "
        "ON je.source_id = jl.source_id AND je.job_listing_id = jl.id"
    )
    return {r["id"]: (r["subs"], r["src"], r["conf"]) for r in cur.fetchall()}


@pytest.mark.skipif(
    _is_prod_like(TEST_DB_URL),
    reason="refusing to run migration roundtrip against a prod-like TEST_DATABASE_URL",
)
def test_upgrade_seeds_backfills_is_idempotent_and_downgrades(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PYTEST_SCHEMA", raising=False)
    db = f"migrate_decider_subcats_{uuid.uuid4().hex[:8]}"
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

    try:
        engine = create_engine(url)
        Base.metadata.create_all(engine)
        engine.dispose()

        conn = psycopg2.connect(url, cursor_factory=RealDictCursor)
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

        conn = psycopg2.connect(url, cursor_factory=RealDictCursor)
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT slug, label, sort_order, parent_slug FROM job_subcategories "
                "ORDER BY sort_order"
            )
            assert [
                (r["slug"], r["label"], r["sort_order"], r["parent_slug"])
                for r in cur.fetchall()
            ] == sorted(MIG.SUBCATEGORY_ROWS, key=lambda row: row[2])

            after = _state(conn)
            assert after["w-sales"] == (["sales"], "classify", 0.81)
            assert after["w-none"] == ([], "classify", None)
            assert after["w-second"] == (["ml_engineering", "ai_research"], "classify", 0.6)
            assert after["w-research"] == (["ai_research"], "classify", 0.9)
            # Skipped, untouched.
            assert after["same"] == (["backend"], "classify", 0.7)
            assert after["pm"] == (None, None, None)
            assert after["human"] == (None, None, None)
            assert after["human-subs"] == (["recruiting"], "human", None)
            assert after["old-model"] == (None, None, None)
            assert after["closed"] == (None, None, None)
            assert after["garbage"] == (None, None, None)
        finally:
            conn.close()

        # SAFE TO RUN TWICE: run the whole revision again; nothing changes.
        command.stamp(cfg, _PARENT)
        command.upgrade(cfg, _REV)
        engine = create_engine(url)
        with engine.connect() as sa_conn:
            stats = MIG.backfill_from_reasoning(sa_conn)
        engine.dispose()
        assert stats["written"] == 0
        conn = psycopg2.connect(url, cursor_factory=RealDictCursor)
        try:
            assert _state(conn) == after
        finally:
            conn.close()

        command.downgrade(cfg, _PARENT)

        conn = psycopg2.connect(url, cursor_factory=RealDictCursor)
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT slug, label, sort_order, parent_slug FROM job_subcategories "
                "ORDER BY sort_order"
            )
            assert [
                (r["slug"], r["label"], r["sort_order"], r["parent_slug"])
                for r in cur.fetchall()
            ] == [tuple(row) for row in OLD_SEED.ADDED_SUBCATEGORIES]
            down = _state(conn)
            # What only the new taxonomy could produce is gone; the rest stays.
            assert down["w-sales"] == (None, None, None)
            assert down["w-none"] == (None, None, None)
            assert down["w-research"] == (None, None, None)
            assert down["w-second"] == (None, None, None)
            assert down["same"] == (["backend"], "classify", 0.7)
            assert down["human-subs"] == (["recruiting"], "human", None)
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
