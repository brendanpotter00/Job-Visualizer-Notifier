"""The `0b546c556b05` migration: `finance_accounting` becomes `finance` + `accounting`.

Two halves:

* PURE (no database): the 40-row dimension against the rubric and the previous
  seed, and the helpers that rewrite saved filters and parse an r3 line.
* ROUND TRIP (its own throwaway database, like
  `test_migration_decider_subcategories.py`): stamp the parent, upgrade, check
  the dimension, the job rows and the saved filters, run it a second time
  (nothing changes), downgrade, upgrade again.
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
_PARENT = "61cdca34a549"
_REV = "0b546c556b05"


def _load(pattern: str):
    path = next((_SCRIPT_LOCATION / "versions").glob(pattern))
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MIG = _load("*split_finance_accounting*.py")
PREVIOUS = _load("*decider_subcategories_for_every_category*.py")


# --- the dimension rows -------------------------------------------------------
def test_the_dimension_is_40_rows_with_nine_for_business_ops():
    slugs = [row[0] for row in MIG.SUBCATEGORY_ROWS]
    assert len(slugs) == len(set(slugs)) == 40
    per_parent: dict[str, int] = {}
    for _slug, _label, _order, parent in MIG.SUBCATEGORY_ROWS:
        per_parent[parent] = per_parent.get(parent, 0) + 1
    assert per_parent == {
        "software_engineering": 19,
        "hardware_engineer": 8,
        "growth": 4,
        "business_ops": 9,
    }


def test_the_rows_are_exactly_what_the_rubric_decides():
    rubric = json.loads((_SRC_BACKEND / "api" / "data" / "decider_rubric.json").read_text())
    decided = {
        (slug, category)
        for category, q in rubric["subcategories"].items()
        for slug in q["criteria"]
        if slug != "none"
    }
    assert {(s, p) for s, _l, _o, p in MIG.SUBCATEGORY_ROWS} == decided


def test_only_the_split_changes_from_the_previous_seed():
    before = {s: (label, p) for s, label, _o, p in PREVIOUS.SUBCATEGORY_ROWS}
    after = {s: (label, p) for s, label, _o, p in MIG.SUBCATEGORY_ROWS}
    assert set(before) - set(after) == MIG.REMOVED_SLUGS == {"finance_accounting"}
    assert set(after) - set(before) == MIG.ADDED_SLUGS == {"finance", "accounting"}
    assert after["finance"] == ("Finance", "business_ops")
    assert after["accounting"] == ("Accounting", "business_ops")
    for slug in set(before) & set(after):
        assert before[slug] == after[slug], slug
    # Rows before Business Ops keep their place; only Business Ops renumbers.
    assert [r for r in MIG.SUBCATEGORY_ROWS if r[3] != "business_ops"] == [
        r for r in PREVIOUS.SUBCATEGORY_ROWS if r[3] != "business_ops"
    ]
    assert MIG._RETIRED_ROW in PREVIOUS.SUBCATEGORY_ROWS
    assert MIG._PREVIOUS_BUSINESS_OPS_ORDER == {
        s: o for s, _l, o, p in PREVIOUS.SUBCATEGORY_ROWS if p == "business_ops"
    }


def test_the_order_is_dense_and_alphabetical_within_each_category():
    rows = sorted(MIG.SUBCATEGORY_ROWS, key=lambda row: row[2])
    assert [row[2] for row in rows] == list(range(40))
    business_ops = [row[0] for row in rows if row[3] == "business_ops"]
    assert business_ops == sorted(business_ops)
    assert business_ops[:3] == ["accounting", "customer_success_support", "finance"]


# --- the helpers ----------------------------------------------------------------
@pytest.mark.parametrize(
    ("before", "after"),
    [
        (["finance_accounting"], ["finance", "accounting"]),
        (["backend", "finance_accounting", "sales"], ["backend", "finance", "accounting", "sales"]),
        (["finance", "finance_accounting"], ["finance", "accounting"]),
        (["sales"], ["sales"]),
        ([], []),
    ],
)
def test_split_selection_keeps_every_job_the_filter_matched(before, after):
    assert MIG.split_selection(before) == after


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (["finance", "accounting"], ["finance_accounting"]),
        (["accounting"], ["finance_accounting"]),
        (["sales", "finance"], ["sales", "finance_accounting"]),
        (["backend", "finance", "sales", "accounting"], ["backend", "finance_accounting", "sales"]),
        (["sales"], ["sales"]),
    ],
)
def test_merge_selection_folds_both_halves_back(before, after):
    assert MIG.merge_selection(before) == after


REASON = "decider r3: category {cat} 0.95; level mid 0.40; subcategories {subs}"


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (REASON.format(cat="business_ops", subs="finance_accounting 0.81"),
         (["finance_accounting"], 0.81)),
        (REASON.format(cat="business_ops", subs="finance_accounting 0.81 (shipped None)"),
         (["finance_accounting"], 0.81)),
        (REASON.format(cat="business_ops", subs="sales 0.60, finance_accounting 0.30"),
         (["sales", "finance_accounting"], 0.60)),
        (REASON.format(cat="business_ops", subs="finance_accounting ?"),
         (["finance_accounting"], None)),
        # Nothing of finance_accounting would ship: not this migration's row.
        (REASON.format(cat="business_ops", subs="sales 0.90"), None),
        (REASON.format(cat="business_ops", subs="none"), None),
        (REASON.format(cat="business_ops", subs="optics 0.6, finance_accounting 0.3"), None),
        (REASON.format(cat="growth", subs="finance_accounting 0.5"), None),
        # An r4 line names the new slugs, never the old one.
        (REASON.format(cat="business_ops", subs="finance 0.7, accounting 0.3"), None),
        ("old model", None),
        (None, None),
    ],
)
def test_r3_business_ops_subcategories_restores_what_r3_stored(line, expected):
    assert MIG.r3_business_ops_subcategories(line) == expected


# --- the round trip ---------------------------------------------------------------
def _is_prod_like(url: str) -> bool:
    lowered = url.lower()
    return ".railway." in lowered or "prod" in lowered


R3_STAMP = "pplx-decider-v1.3+r3.051c3afe4f"
# r4 never reached prod; r5 (the split plus a tighter manager rule) does the relabel.
R5_STAMP = "pplx-decider-v1.3+r5.6bb5cf2092"
FA_LINE = REASON.format(cat="business_ops", subs="finance_accounting 0.80")
FA_SECOND_LINE = REASON.format(cat="business_ops", subs="sales 0.70, finance_accounting 0.30")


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
    for slug, label, order, parent in PREVIOUS.SUBCATEGORY_ROWS:
        cur.execute(
            "INSERT INTO job_subcategories (slug, label, parent_slug, sort_order) "
            "VALUES (%s, %s, %s, %s)",
            (slug, label, parent, order),
        )
    for user_id, subs in [
        ("u-fa", ["backend", "finance_accounting"]),
        ("u-sales", ["sales"]),
        ("u-none", []),
    ]:
        cur.execute(
            "INSERT INTO users (id, auth0_id, email, created_at, updated_at) "
            "VALUES (%s, %s, %s, now()::text, now()::text)",
            (user_id, f"auth0|{user_id}", f"{user_id}@example.test"),
        )
        cur.execute(
            "INSERT INTO user_saved_filters (user_id, subcategory) VALUES (%s, %s::jsonb)",
            (user_id, json.dumps(subs)),
        )
    conn.commit()

    def job(job_id, subs, reasoning, *, status="OPEN", source="classify", human=False,
            conf=None, category="business_ops"):
        _insert_job(conn, _make_job({
            "id": job_id, "source_id": "mig", "status": status,
            "enrichment_status": "done", "enrichment_category": category,
            "enrichment_level": None,
            "enrichment_subcategories": subs, "enrichment_subcategory_source": source,
        }))
        cur.execute(
            "INSERT INTO job_enrichment (source_id, job_listing_id, taxonomy_version, "
            "classify_reasoning, subcategory_confidence, human_corrected_at) "
            "VALUES ('mig', %s, %s, %s, %s, CASE WHEN %s THEN now() END)",
            (job_id, R3_STAMP, reasoning, conf, human),
        )
        conn.commit()

    job("fa", ["finance_accounting"], FA_LINE, conf=0.8)
    job("fa-second", ["sales", "finance_accounting"], FA_SECOND_LINE, conf=0.7)
    job("fa-closed", ["finance_accounting"], FA_LINE, status="CLOSED", conf=0.8)
    # A NULL source is not a human's: `= 'human'` alone would skip this row.
    job("fa-null-src", ["finance_accounting"], FA_LINE, source=None, conf=0.8)
    job("fa-human-src", ["finance_accounting"], FA_LINE, source="human")
    job("fa-human-fix", ["finance_accounting"], FA_LINE, human=True, conf=0.8)
    job("sales", ["sales"], REASON.format(cat="business_ops", subs="sales 0.90"), conf=0.9)
    job("swe", ["backend"], REASON.format(cat="software_engineering", subs="backend 0.70"),
        conf=0.7, category="software_engineering")


def _state(conn) -> dict:
    cur = conn.cursor()
    cur.execute(
        "SELECT jl.id, jl.enrichment_category AS cat, jl.enrichment_subcategories AS subs, "
        "jl.enrichment_subcategory_source AS src, je.subcategory_confidence AS conf "
        "FROM job_listings jl JOIN job_enrichment je "
        "ON je.source_id = jl.source_id AND je.job_listing_id = jl.id"
    )
    return {r["id"]: (r["subs"], r["src"], r["conf"]) for r in cur.fetchall()}


def _dimension(conn) -> list[tuple]:
    cur = conn.cursor()
    cur.execute(
        "SELECT slug, label, sort_order, parent_slug FROM job_subcategories ORDER BY sort_order"
    )
    return [(r["slug"], r["label"], r["sort_order"], r["parent_slug"]) for r in cur.fetchall()]


def _filters(conn) -> dict:
    cur = conn.cursor()
    cur.execute("SELECT user_id, subcategory FROM user_saved_filters")
    return {r["user_id"]: r["subcategory"] for r in cur.fetchall()}


def _categories(conn) -> dict:
    cur = conn.cursor()
    cur.execute("SELECT id, enrichment_category FROM job_listings")
    return {r["id"]: r["enrichment_category"] for r in cur.fetchall()}


UPGRADED = {
    # Cleared: "not evaluated under the shipped list"; the relabel tier redoes them.
    "fa": (None, None, None),
    "fa-second": (None, None, None),
    "fa-closed": (None, None, None),
    "fa-null-src": (None, None, None),
    # Human-owned: kept as the human left them.
    "fa-human-src": (["finance_accounting"], "human", None),
    "fa-human-fix": (["finance_accounting"], "classify", 0.8),
    # Not finance_accounting: untouched.
    "sales": (["sales"], "classify", 0.9),
    "swe": (["backend"], "classify", 0.7),
}


@pytest.mark.skipif(
    _is_prod_like(TEST_DB_URL),
    reason="refusing to run migration roundtrip against a prod-like TEST_DATABASE_URL",
)
def test_upgrade_downgrade_upgrade(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PYTEST_SCHEMA", raising=False)
    db = f"migrate_fa_split_{uuid.uuid4().hex[:8]}"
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

    try:
        engine = create_engine(url)
        Base.metadata.create_all(engine)
        engine.dispose()

        conn = connect()
        try:
            _seed_world(conn)
            categories = _categories(conn)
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
            assert _dimension(conn) == sorted(MIG.SUBCATEGORY_ROWS, key=lambda row: row[2])
            assert _state(conn) == UPGRADED
            assert _categories(conn) == categories  # category stays
            assert _filters(conn) == {
                "u-fa": ["backend", "finance", "accounting"],
                "u-sales": ["sales"],
                "u-none": [],
            }
        finally:
            conn.close()

        # SAFE TO RUN TWICE: the whole revision again changes nothing.
        command.stamp(cfg, _PARENT)
        command.upgrade(cfg, _REV)
        engine = create_engine(url)
        with engine.connect() as sa_conn:
            stats = MIG.clear_retired_subcategories(sa_conn)
        engine.dispose()
        assert stats["cleared"] == 0 and stats["human_kept"] == 2
        conn = connect()
        try:
            assert _state(conn) == UPGRADED
            assert _filters(conn)["u-fa"] == ["backend", "finance", "accounting"]
            # What the r5 relabel and an admin do next: new slugs land.
            cur = conn.cursor()
            cur.execute(
                "UPDATE job_listings SET enrichment_subcategories = '{finance,accounting}', "
                "enrichment_subcategory_source = 'classify' WHERE id = 'fa'"
            )
            cur.execute(
                "UPDATE job_enrichment SET taxonomy_version = %s, subcategory_confidence = 0.6, "
                "classify_reasoning = %s WHERE job_listing_id = 'fa'",
                (R5_STAMP, REASON.format(cat="business_ops", subs="finance 0.60, accounting 0.30")),
            )
            _insert_job(conn, _make_job({
                "id": "human-accounting", "source_id": "mig", "status": "OPEN",
                "enrichment_status": "done", "enrichment_category": "business_ops",
                "enrichment_subcategories": ["accounting"],
                "enrichment_subcategory_source": "human",
            }))
            cur.execute(
                "INSERT INTO job_enrichment (source_id, job_listing_id, taxonomy_version, "
                "human_corrected_at) VALUES ('mig', 'human-accounting', %s, now())",
                (R5_STAMP,),
            )
            conn.commit()
        finally:
            conn.close()

        command.downgrade(cfg, _PARENT)

        conn = connect()
        try:
            assert _dimension(conn) == sorted(PREVIOUS.SUBCATEGORY_ROWS, key=lambda row: row[2])
            assert _state(conn) == {
                # Relabelled by r5, folded back.
                "fa": (["finance_accounting"], "classify", 0.6),
                # Cleared by the upgrade, restored from the r3 line.
                "fa-second": (["sales", "finance_accounting"], "classify", 0.7),
                "fa-closed": (["finance_accounting"], "classify", 0.8),
                "fa-null-src": (["finance_accounting"], "classify", 0.8),
                "fa-human-src": (["finance_accounting"], "human", None),
                "fa-human-fix": (["finance_accounting"], "classify", 0.8),
                # A human's `accounting` is inside the old slug: folded back too.
                "human-accounting": (["finance_accounting"], "human", None),
                "sales": (["sales"], "classify", 0.9),
                "swe": (["backend"], "classify", 0.7),
            }
            assert _filters(conn) == {
                "u-fa": ["backend", "finance_accounting"],
                "u-sales": ["sales"],
                "u-none": [],
            }
        finally:
            conn.close()

        command.upgrade(cfg, _REV)

        conn = connect()
        try:
            assert _dimension(conn) == sorted(MIG.SUBCATEGORY_ROWS, key=lambda row: row[2])
            after = _state(conn)
            assert after["fa"] == (None, None, None)
            assert after["fa-second"] == (None, None, None)
            assert after["fa-closed"] == (None, None, None)
            assert after["fa-null-src"] == (None, None, None)
            assert after["fa-human-src"] == (["finance_accounting"], "human", None)
            assert after["human-accounting"] == (["finance_accounting"], "human", None)
            assert after["sales"] == (["sales"], "classify", 0.9)
            assert _filters(conn)["u-fa"] == ["backend", "finance", "accounting"]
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
