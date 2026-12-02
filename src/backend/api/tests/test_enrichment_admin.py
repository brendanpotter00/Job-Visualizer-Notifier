"""Tests for the admin enrichment-oversight endpoints + GET /api/jobs/facets.

Named test_enrichment_admin (not test_admin_enrichment) deliberately: pytest
collects alphabetically, and any test_app-using file collected IMMEDIATELY
before test_enqueue_ashby_fan_out.py trips that file's pre-existing
order-coupled dedup flake (test_admin_router.py + it fails the same way when
run adjacently). Sorting after the test_enqueue_* files sidesteps it.

Reuses test_internal_enrichment's taxonomy seed + table isolation (imported
autouse fixture) and conftest's ``test_app``/``client`` (require_admin already
overridden with test claims; TestAdminEnrichmentGate below verifies the gate
itself the same way test_admin_router does).
"""

import json
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from .conftest import _insert_company, _insert_job, _make_job
from .test_internal_enrichment import _enrichment_isolation  # noqa: F401 — autouse fixture


def _seed_flagged_job(db_conn, job_id="q-1", source_id="src-a", *, status="OPEN",
                      company="google", confidence=0.4, corrected=False,
                      category=None, level=None, subcategories=None,
                      subcategory_source=None, subcategory_confidence=None):
    """Seed a needs-human row. By default the published facets are NULL (a row
    demoted under require_judge_pass). Pass ``category``/``level`` to seed a
    row that kept its proposal (the flag-off case)."""
    _insert_job(db_conn, _make_job({
        "id": job_id, "source_id": source_id, "status": status, "company": company,
        "details": json.dumps({"description_html": "<p>x</p>"}),
    }))
    cur = db_conn.cursor()
    cur.execute(
        "UPDATE job_listings SET enrichment_status='needs_human' "
        "WHERE source_id=%s AND id=%s",
        (source_id, job_id),
    )
    if category is not None or level is not None:
        cur.execute(
            "UPDATE job_listings SET enrichment_category=%s, enrichment_level=%s "
            "WHERE source_id=%s AND id=%s",
            (category, level, source_id, job_id),
        )
    if subcategories is not None or subcategory_source is not None:
        cur.execute(
            "UPDATE job_listings SET enrichment_subcategories = %s::text[], "
            "enrichment_subcategory_source = %s WHERE source_id=%s AND id=%s",
            (subcategories, subcategory_source, source_id, job_id),
        )
    cur.execute(
        "INSERT INTO job_enrichment (source_id, job_listing_id, clean_description, "
        "classify_confidence, classify_reasoning, judged, judge_passed, "
        "judge_confidence, judge_notes, needs_human, human_corrected_at, "
        "subcategory_confidence) "
        "VALUES (%s, %s, 'clean text', %s, 'because', true, false, 0.5, "
        "'ambiguous level', true, %s, %s)",
        (source_id, job_id, confidence,
         "2026-01-01T00:00:00Z" if corrected else None, subcategory_confidence),
    )
    db_conn.commit()


class TestAdminEnrichmentGate:
    def test_non_admin_gets_403(self, test_app, db_conn):
        from api.auth.dependencies import require_admin

        saved = test_app.dependency_overrides.pop(require_admin, None)
        try:
            client = TestClient(test_app)
            for path in (
                "/api/admin/enrichment/summary",
                "/api/admin/enrichment/jobs",
                "/api/admin/enrichment/jobs?category=business_ops&subcategory=sales",
            ):
                assert client.get(path).status_code in (401, 403), path
            assert client.post(
                "/api/admin/enrichment/jobs/s/j/correct", json={}
            ).status_code in (401, 403)
            assert client.post(
                "/api/admin/enrichment/jobs/s/j/reenrich"
            ).status_code in (401, 403)
        finally:
            if saved is not None:
                test_app.dependency_overrides[require_admin] = saved


class TestAdminSubcategoryReset:
    """POST /api/admin/enrichment/subcategories/reset — the scoped rollback."""

    RESET_URL = "/api/admin/enrichment/subcategories/reset"

    def _seed_one_per_source(self, db_conn):
        for i, src in enumerate(("backfill", "classify", "judge", "human", "rule")):
            _seed_flagged_job(db_conn, job_id=f"r-{src}", category="software_engineering",
                              subcategories=["backend"], subcategory_source=src)
        # A second backfill row so `matched` is not trivially 1.
        _seed_flagged_job(db_conn, job_id="r-backfill-2",
                          category="software_engineering",
                          subcategories=["frontend"], subcategory_source="backfill")

    def _count(self, db_conn, source):
        cur = db_conn.cursor()
        cur.execute(
            "SELECT COUNT(*) AS n FROM job_listings "
            "WHERE enrichment_subcategory_source = %s",
            (source,),
        )
        return cur.fetchone()["n"]

    def test_dry_run_is_the_default_and_changes_nothing(self, client, db_conn):
        """The destructive form needs an explicit false. Omitting the key must
        NOT run it for real."""
        self._seed_one_per_source(db_conn)
        resp = client.post(self.RESET_URL, json={"source": "backfill"})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["matched"] == 2
        assert body["applied"] == 0
        assert self._count(db_conn, "backfill") == 2

    def test_apply_requires_an_explicit_false(self, client, db_conn):
        self._seed_one_per_source(db_conn)
        resp = client.post(self.RESET_URL, json={"source": "backfill", "dryRun": False})
        assert resp.status_code == 200, resp.text
        assert resp.json() == {"source": "backfill", "matched": 2, "applied": 2}
        assert self._count(db_conn, "backfill") == 0

        cur = db_conn.cursor()
        cur.execute(
            "SELECT enrichment_subcategories AS s FROM job_listings "
            "WHERE source_id='src-a' AND id='r-backfill'"
        )
        # NULL, not '{}' — a reset row must RE-ENTER the backfill queue.
        assert cur.fetchone()["s"] is None

    def test_human_rows_are_never_matched_implicitly(self, client, db_conn):
        """An unscoped variant would destroy the only ground truth the eval gate
        has. Every other source is reachable; 'human' only when named."""
        self._seed_one_per_source(db_conn)
        for source in ("backfill", "classify", "judge", "rule"):
            client.post(self.RESET_URL, json={"source": source, "dryRun": False})
        assert self._count(db_conn, "human") == 1

    def test_human_is_reachable_when_passed_explicitly(self, client, db_conn):
        self._seed_one_per_source(db_conn)
        resp = client.post(self.RESET_URL, json={"source": "human", "dryRun": False})
        assert resp.json()["applied"] == 1
        assert self._count(db_conn, "human") == 0

    def _confidence(self, db_conn, job_id, source_id="src-a"):
        cur = db_conn.cursor()
        cur.execute(
            "SELECT subcategory_confidence AS c FROM job_enrichment "
            "WHERE source_id=%s AND job_listing_id=%s",
            (source_id, job_id),
        )
        return cur.fetchone()["c"]

    def test_apply_also_clears_the_audit_confidence(self, client, db_conn):
        """The array and the confidence describe the SAME decision.

        Withdrawing the label while leaving its score behind strands a
        confidence beside a NULL array — the disagreement §1.2 forbids, and one
        the NeedsHuman/Recent admin tables actually render.
        """
        _seed_flagged_job(db_conn, job_id="rc-hit", category="software_engineering",
                          subcategories=["backend"], subcategory_source="backfill",
                          subcategory_confidence=0.91)
        # An unmatched source must keep BOTH halves — the reset stays scoped.
        _seed_flagged_job(db_conn, job_id="rc-miss", category="software_engineering",
                          subcategories=["frontend"], subcategory_source="human",
                          subcategory_confidence=0.42)

        resp = client.post(self.RESET_URL, json={"source": "backfill", "dryRun": False})
        assert resp.status_code == 200, resp.text
        assert self._confidence(db_conn, "rc-hit") is None
        assert self._confidence(db_conn, "rc-miss") == 0.42

    def test_a_dry_run_does_not_clear_the_confidence_either(self, client, db_conn):
        """The audit UPDATE runs inside the same `if not dry_run` — a preview
        that silently wiped confidences would be the worst kind of surprise."""
        _seed_flagged_job(db_conn, job_id="rc-hit", category="software_engineering",
                          subcategories=["backend"], subcategory_source="backfill",
                          subcategory_confidence=0.91)
        resp = client.post(self.RESET_URL, json={"source": "backfill"})
        assert resp.status_code == 200, resp.text
        assert self._confidence(db_conn, "rc-hit") == 0.91

    def test_invalid_source_400s(self, client, db_conn):
        resp = client.post(self.RESET_URL, json={"source": "backfill_failed"})
        assert resp.status_code == 400
        assert "backfill_failed" in resp.json()["detail"]

    def test_unknown_key_422s(self, client, db_conn):
        resp = client.post(
            self.RESET_URL, json={"source": "backfill", "dryrun": False}
        )
        assert resp.status_code == 422


class TestAdminEnrichmentCorrect:
    def test_correction_publishes_and_locks(self, client, db_conn):
        _seed_flagged_job(db_conn)
        resp = client.post(
            "/api/admin/enrichment/jobs/src-a/q-1/correct",
            json={"category": "growth", "level": "new_grad",
                  "tags": ["GTM", "sql "], "note": "actually growth"},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["category"] == "growth"
        assert body["level"] == "new_grad"
        assert body["tags"] == ["gtm", "sql"]           # normalized
        assert body["enrichmentStatus"] == "done"
        assert body["humanCorrectedBy"] == "test@example.com"
        assert body["humanDecision"] == "corrected"

        cur = db_conn.cursor()
        cur.execute(
            "SELECT needs_human, human_corrected_at, human_decision, judge_notes "
            "FROM job_enrichment WHERE source_id='src-a' AND job_listing_id='q-1'"
        )
        row = cur.fetchone()
        assert row["needs_human"] is False
        assert row["human_corrected_at"] is not None
        assert row["human_decision"] == "corrected"
        assert "[human] actually growth" in row["judge_notes"]

    # --- subcategories: the tri-state, and THE DATA-LOSS FIX -----------------

    def _subcats(self, db_conn, source_id="src-a", job_id="q-1"):
        cur = db_conn.cursor()
        cur.execute(
            "SELECT enrichment_subcategories AS subcats, "
            "enrichment_subcategory_source AS source, enrichment_level AS level "
            "FROM job_listings WHERE source_id=%s AND id=%s",
            (source_id, job_id),
        )
        return cur.fetchone()

    def test_level_only_correction_leaves_subcategories_intact(self, client, db_conn):
        """THE regression this step exists to prevent.

        A correction body that never mentions subcategories must not touch the
        column. Writing NULL here and THEN stamping human_corrected_at would lock
        the row with an empty array, so no backfill could ever repair it —
        silent, permanent, and invisible in the 200 response.

        Adding the field is not enough. THIS is the assertion.
        """
        _seed_flagged_job(db_conn, subcategories=["backend", "full_stack"],
                          subcategory_source="backfill")
        resp = client.post(
            "/api/admin/enrichment/jobs/src-a/q-1/correct",
            json={"level": "senior"},
        )
        assert resp.status_code == 200, resp.text

        row = self._subcats(db_conn)
        assert row["subcats"] == ["backend", "full_stack"], (
            "a level-only correction wiped enrichment_subcategories"
        )
        assert row["source"] == "backfill"
        assert row["level"] == "senior"

        cur = db_conn.cursor()
        cur.execute(
            "SELECT human_corrected_at FROM job_enrichment "
            "WHERE source_id='src-a' AND job_listing_id='q-1'"
        )
        assert cur.fetchone()["human_corrected_at"] is not None

    def test_swe_correction_without_the_key_leaves_subcategories_intact(
        self, client, db_conn
    ):
        """Same fix, on the path the admin UI actually takes (category IS sent)."""
        _seed_flagged_job(db_conn, subcategories=["backend"],
                          subcategory_source="classify")
        resp = client.post(
            "/api/admin/enrichment/jobs/src-a/q-1/correct",
            json={"category": "software_engineering", "level": "senior"},
        )
        assert resp.status_code == 200, resp.text
        row = self._subcats(db_conn)
        assert row["subcats"] == ["backend"]
        assert row["source"] == "classify"

    def test_explicit_null_requeues(self, client, db_conn):
        """`null` is an EXPLICIT re-queue — the column and its source both clear."""
        _seed_flagged_job(db_conn, subcategories=["backend"],
                          subcategory_source="classify")
        resp = client.post(
            "/api/admin/enrichment/jobs/src-a/q-1/correct",
            json={"category": "software_engineering", "subcategories": None},
        )
        assert resp.status_code == 200, resp.text
        row = self._subcats(db_conn)
        assert row["subcats"] is None
        assert row["source"] is None
        assert resp.json()["subcategories"] is None

    def test_explicit_empty_is_terminal(self, client, db_conn):
        """`[]` is "evaluated, no specialty applies" — TERMINAL, never re-queued."""
        _seed_flagged_job(db_conn, subcategories=["backend"],
                          subcategory_source="classify")
        resp = client.post(
            "/api/admin/enrichment/jobs/src-a/q-1/correct",
            json={"category": "software_engineering", "subcategories": []},
        )
        assert resp.status_code == 200, resp.text
        row = self._subcats(db_conn)
        assert row["subcats"] == []
        assert row["source"] == "human"
        assert resp.json()["subcategories"] == []

    def _confidence(self, db_conn, source_id="src-a", job_id="q-1"):
        cur = db_conn.cursor()
        cur.execute(
            "SELECT subcategory_confidence AS c FROM job_enrichment "
            "WHERE source_id=%s AND job_listing_id=%s",
            (source_id, job_id),
        )
        return cur.fetchone()["c"]

    def test_an_explicit_requeue_clears_the_stale_model_confidence(
        self, client, db_conn
    ):
        """§1.2: confidence MUST be null when the array is `[]` or null.

        A surviving score describes a producer's guess that no longer exists,
        and `enrichment_monitor`'s low-confidence query selects it straight
        into the admin table — so the admin sees `subcategories: null` beside
        a confident-looking number.
        """
        _seed_flagged_job(db_conn, subcategories=["backend"],
                          subcategory_source="classify", subcategory_confidence=0.88)
        resp = client.post(
            "/api/admin/enrichment/jobs/src-a/q-1/correct",
            json={"category": "software_engineering", "subcategories": None},
        )
        assert resp.status_code == 200, resp.text
        assert self._subcats(db_conn)["subcats"] is None
        assert self._confidence(db_conn) is None

    def test_recategorising_away_from_swe_clears_the_confidence_too(
        self, client, db_conn
    ):
        """The forced `'{}'` path (a category without subcategories). `[]` is
        terminal, so the score beside it has nothing left to score."""
        _seed_flagged_job(db_conn, subcategories=["backend"],
                          subcategory_source="classify", subcategory_confidence=0.88)
        resp = client.post(
            "/api/admin/enrichment/jobs/src-a/q-1/correct",
            json={"category": "product_manager", "level": "mid"},
        )
        assert resp.status_code == 200, resp.text
        assert self._subcats(db_conn)["subcats"] == []
        assert self._confidence(db_conn) is None

    def test_recategorising_to_another_parent_without_the_key_requeues(
        self, client, db_conn
    ):
        """Growth has its own subcategories: the stored SWE array does not fit
        it, and nobody evaluated Growth's, so the row goes back to NULL (not the
        terminal `'{}'`), source and confidence with it."""
        _seed_flagged_job(db_conn, category="software_engineering", level="mid",
                          subcategories=["backend"], subcategory_source="classify",
                          subcategory_confidence=0.88)
        resp = client.post(
            "/api/admin/enrichment/jobs/src-a/q-1/correct",
            json={"category": "growth", "level": "mid"},
        )
        assert resp.status_code == 200, resp.text
        row = self._subcats(db_conn)
        assert row["subcats"] is None
        assert row["source"] is None
        assert self._confidence(db_conn) is None

    def test_a_swe_empty_array_moved_to_another_parent_requeues(self, client, db_conn):
        """`'{}'` said "no SWE specialty" — not "no Business Ops specialty"."""
        _seed_flagged_job(db_conn, category="software_engineering", level="mid",
                          subcategories=[], subcategory_source="classify")
        resp = client.post(
            "/api/admin/enrichment/jobs/src-a/q-1/correct",
            json={"category": "business_ops", "level": "mid"},
        )
        assert resp.status_code == 200, resp.text
        assert self._subcats(db_conn)["subcats"] is None

    def test_an_unchanged_parent_without_the_key_leaves_its_array(self, client, db_conn):
        _seed_flagged_job(db_conn, category="business_ops", level="mid",
                          subcategories=["sales"], subcategory_source="classify")
        resp = client.post(
            "/api/admin/enrichment/jobs/src-a/q-1/correct",
            json={"category": "business_ops", "level": "senior"},
        )
        assert resp.status_code == 200, resp.text
        row = self._subcats(db_conn)
        assert row["subcats"] == ["sales"]
        assert row["source"] == "classify"

    @pytest.mark.parametrize(
        ("category", "subs"),
        [
            ("software_engineering", ["ai_research"]),
            ("hardware_engineer", ["silicon_design", "rf_wireless"]),
            ("growth", ["product_marketing"]),
            ("business_ops", ["sales", "recruiting"]),
        ],
    )
    def test_every_parent_takes_a_human_list(self, client, db_conn, category, subs):
        _seed_flagged_job(db_conn)
        resp = client.post(
            "/api/admin/enrichment/jobs/src-a/q-1/correct",
            json={"category": category, "subcategories": subs},
        )
        assert resp.status_code == 200, resp.text
        row = self._subcats(db_conn)
        assert row["subcats"] == subs
        assert row["source"] == "human"

    def test_a_slug_of_another_category_is_a_409(self, client, db_conn):
        _seed_flagged_job(db_conn)
        resp = client.post(
            "/api/admin/enrichment/jobs/src-a/q-1/correct",
            json={"category": "growth", "subcategories": ["sales"]},
        )
        assert resp.status_code == 409
        assert "sales" in resp.json()["detail"]

    def test_a_LEVEL_ONLY_correction_leaves_the_confidence_alone(
        self, client, db_conn
    ):
        """The mirror of the UNTOUCHED array rule. If the correction says
        nothing about subcategories, it must say nothing about their score
        either — clearing it would silently degrade the sort the admin queue
        offers on `subcategory_confidence`."""
        _seed_flagged_job(db_conn, subcategories=["backend"],
                          subcategory_source="classify", subcategory_confidence=0.88)
        resp = client.post(
            "/api/admin/enrichment/jobs/src-a/q-1/correct",
            json={"category": "software_engineering", "level": "senior"},
        )
        assert resp.status_code == 200, resp.text
        assert self._subcats(db_conn)["subcats"] == ["backend"]
        assert self._confidence(db_conn) == 0.88

    def test_subcategories_provided_is_false_for_absent_key(self):
        """Pin the _UNSET mechanism itself.

        Nobody should be able to "simplify" the handler's
        `'subcategories' in body.model_fields_set` into `is None` — at the
        service signature those two are the SAME VALUE, and collapsing them
        reintroduces the data loss above.
        """
        from api.models import AdminEnrichmentCorrectionRequest

        absent = AdminEnrichmentCorrectionRequest(level="senior")
        assert "subcategories" not in absent.model_fields_set
        assert absent.subcategories is None

        explicit = AdminEnrichmentCorrectionRequest(subcategories=None)
        assert "subcategories" in explicit.model_fields_set
        assert explicit.subcategories is None

    def test_ordered_dedupe_preserves_primary_first(self, client, db_conn):
        _seed_flagged_job(db_conn)
        resp = client.post(
            "/api/admin/enrichment/jobs/src-a/q-1/correct",
            json={"category": "software_engineering",
                  "subcategories": ["backend", "backend", "frontend"]},
        )
        assert resp.status_code == 200, resp.text
        # Order preserved and index 0 is still the primary — a set() here would
        # be a coin flip.
        assert self._subcats(db_conn)["subcats"] == ["backend", "frontend"]
        assert self._subcats(db_conn)["source"] == "human"

    def test_more_than_two_subcategories_409(self, client, db_conn):
        _seed_flagged_job(db_conn)
        resp = client.post(
            "/api/admin/enrichment/jobs/src-a/q-1/correct",
            json={"category": "software_engineering",
                  "subcategories": ["backend", "frontend", "mobile"]},
        )
        assert resp.status_code == 409, resp.text

    def test_unknown_subcategory_slug_409(self, client, db_conn):
        _seed_flagged_job(db_conn)
        resp = client.post(
            "/api/admin/enrichment/jobs/src-a/q-1/correct",
            json={"category": "software_engineering", "subcategories": ["ai_ml"]},
        )
        assert resp.status_code == 409
        assert "ai_ml" in resp.json()["detail"]

    def test_non_swe_with_subcategories_409(self, client, db_conn):
        _seed_flagged_job(db_conn)
        resp = client.post(
            "/api/admin/enrichment/jobs/src-a/q-1/correct",
            json={"category": "growth", "subcategories": ["backend"]},
        )
        assert resp.status_code == 409, resp.text

    def test_non_swe_forces_the_terminal_empty_array(self, client, db_conn):
        """Re-categorizing to a category WITHOUT subcategories ends the row's
        subcategory life."""
        _seed_flagged_job(db_conn, subcategories=["backend"],
                          subcategory_source="classify")
        resp = client.post(
            "/api/admin/enrichment/jobs/src-a/q-1/correct",
            json={"category": "data_scientist", "level": "mid"},
        )
        assert resp.status_code == 200, resp.text
        row = self._subcats(db_conn)
        assert row["subcats"] == []
        assert row["source"] == "human"

    def test_unknown_slug_409(self, client, db_conn):
        _seed_flagged_job(db_conn)
        resp = client.post(
            "/api/admin/enrichment/jobs/src-a/q-1/correct",
            json={"category": "underwater_basket_weaving"},
        )
        assert resp.status_code == 409
        assert "underwater_basket_weaving" in resp.json()["detail"]

    def test_unknown_job_404(self, client, db_conn):
        resp = client.post(
            "/api/admin/enrichment/jobs/ghost-src/ghost-id/correct", json={}
        )
        assert resp.status_code == 404

    def test_correction_without_audit_row_upserts(self, client, db_conn):
        """Correcting a never-enriched job still lands the lock + provenance."""
        _insert_job(db_conn, _make_job({
            "id": "bare-1", "source_id": "src-b",
            "details": json.dumps({"description_html": "<p>x</p>"}),
        }))
        resp = client.post(
            "/api/admin/enrichment/jobs/src-b/bare-1/correct",
            json={"category": "software_engineering", "level": "senior"},
        )
        assert resp.status_code == 200, resp.text
        cur = db_conn.cursor()
        cur.execute(
            "SELECT human_corrected_at FROM job_enrichment "
            "WHERE source_id='src-b' AND job_listing_id='bare-1'"
        )
        assert cur.fetchone()["human_corrected_at"] is not None

    def test_reenrich_unlocks_and_resets(self, client, db_conn):
        _seed_flagged_job(db_conn)
        client.post(
            "/api/admin/enrichment/jobs/src-a/q-1/correct",
            json={"category": "growth", "level": "mid", "tags": ["x"]},
        )
        resp = client.post("/api/admin/enrichment/jobs/src-a/q-1/reenrich")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["enrichmentStatus"] is None
        assert body["category"] is None and body["level"] is None

        cur = db_conn.cursor()
        cur.execute(
            "SELECT enrichment_status, enrichment_category FROM job_listings "
            "WHERE source_id='src-a' AND id='q-1'"
        )
        row = cur.fetchone()
        assert row["enrichment_status"] is None and row["enrichment_category"] is None
        cur.execute(
            "SELECT human_corrected_at, needs_human, human_decision FROM job_enrichment "
            "WHERE source_id='src-a' AND job_listing_id='q-1'"
        )
        row = cur.fetchone()
        assert row["human_corrected_at"] is None and row["needs_human"] is False
        assert row["human_decision"] is None       # re-enrich clears the human verdict
        cur.execute("SELECT count(*) AS n FROM job_tags WHERE job_listing_id='q-1'")
        assert cur.fetchone()["n"] == 0

    def test_reenrich_clears_the_WHOLE_subcategory_triple(self, client, db_conn):
        """⚠ THE ESCAPE HATCH HAS TO ACTUALLY OPEN.

        `request_reenrich` promises the row is "fully reopened" with the
        human-correction lock LIFTED. Leaving the subcategory triple behind
        breaks that three ways: (a) a NULL-category row keeps publishing
        subcategory labels to /api/jobs; (b) a surviving `source='human'` keeps
        marking the row human-labelled — on a row whose lock was just lifted,
        which is the ONLY way to undo a wrongly-written terminal `'{}'`; and (c) a
        stale confidence sits beside a NULL array.

        NULLing the array is also what re-enters the backfill queue: a NULL
        array IS the queue.
        """
        _seed_flagged_job(db_conn, category="software_engineering", level="senior",
                          subcategories=["backend"], subcategory_source="human",
                          subcategory_confidence=0.66)
        client.post(
            "/api/admin/enrichment/jobs/src-a/q-1/correct",
            json={"category": "software_engineering", "subcategories": ["backend"]},
        )
        # Re-score AFTER the correction: the correction legitimately clears the
        # confidence itself, so seeding it earlier would let this test pass
        # against a re-enrich that never touches the column. A backfill run
        # landing on a human-labelled row is exactly how this state arises.
        cur = db_conn.cursor()
        cur.execute(
            "UPDATE job_enrichment SET subcategory_confidence = 0.66 "
            "WHERE source_id='src-a' AND job_listing_id='q-1'"
        )
        db_conn.commit()

        resp = client.post("/api/admin/enrichment/jobs/src-a/q-1/reenrich")
        assert resp.status_code == 200, resp.text
        # Reported, not merely defaulted-to-null by the response model.
        assert resp.json()["subcategories"] is None

        cur = db_conn.cursor()
        cur.execute(
            "SELECT enrichment_subcategories AS s, enrichment_subcategory_source AS src "
            "FROM job_listings WHERE source_id='src-a' AND id='q-1'"
        )
        row = cur.fetchone()
        assert row["s"] is None, "a re-enriched row still carries subcategory labels"
        assert row["src"] is None, "the human lock survived an explicit re-enrich"
        cur.execute(
            "SELECT subcategory_confidence AS c FROM job_enrichment "
            "WHERE source_id='src-a' AND job_listing_id='q-1'"
        )
        assert cur.fetchone()["c"] is None


# --- Summary + labelled-jobs listing (the current labeller's output) ---------

DECIDER_STAMP = "pplx-decider-v1.3+r3.051c3afe4f"


def _reasoning(category="software_engineering", category_p="0.99",
               level="mid", level_p="0.29"):
    """A classify_reasoning line in the shape `decider.labels.reasoning()` writes."""
    return (
        f"decider r3: category {category} {category_p}; "
        f"level {level} {level_p}; subcategories none"
    )


def _seed_label(db_conn, job_id, *, source_id="src-a",
                category="software_engineering", level="mid", confidence=0.5,
                taxonomy_version=DECIDER_STAMP, status="OPEN",
                enrichment_status="done", corrected=False, reasoning=None,
                enriched_at="2026-11-01T00:00:00+00:00", subcategories=None,
                subcategory_confidence=None, tags=(), company="acme",
                first_seen_at="2026-10-01T00:00:00+00:00"):
    """One labelled job: the published facets on job_listings plus the
    job_enrichment audit row. Defaults describe a Decider label on an OPEN job."""
    _insert_job(db_conn, _make_job({
        "id": job_id, "source_id": source_id, "status": status,
        "title": f"Title {job_id}", "company": company,
        "url": f"https://example.com/{job_id}", "first_seen_at": first_seen_at,
    }))
    cur = db_conn.cursor()
    cur.execute(
        "UPDATE job_listings SET enrichment_status = %s, enrichment_category = %s, "
        "enrichment_level = %s, enrichment_subcategories = %s::text[] "
        "WHERE source_id = %s AND id = %s",
        (enrichment_status, category, level, subcategories, source_id, job_id),
    )
    cur.execute(
        "INSERT INTO job_enrichment (source_id, job_listing_id, classify_confidence, "
        "classify_reasoning, taxonomy_version, enriched_at, human_corrected_at, "
        "subcategory_confidence) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (
            source_id, job_id, confidence,
            reasoning if reasoning is not None else _reasoning(),
            taxonomy_version, enriched_at,
            "2026-11-02T00:00:00+00:00" if corrected else None,
            subcategory_confidence,
        ),
    )
    for tag in tags:
        cur.execute(
            "INSERT INTO job_tags (source_id, job_listing_id, tag) VALUES (%s, %s, %s)",
            (source_id, job_id, tag),
        )
    db_conn.commit()


def _seed_mixed(db_conn):
    """Two low-confidence Decider labels among rows that must NOT count."""
    _seed_label(db_conn, "d-hi", confidence=0.95)
    _seed_label(db_conn, "d-lo", confidence=0.4)
    # 0.7 itself is NOT low; 0.69 is.
    _seed_label(db_conn, "d-at", category="business_ops", confidence=0.7)
    _seed_label(db_conn, "d-below", category="business_ops", confidence=0.69)
    # Human-corrected: still labelled, never low.
    _seed_label(db_conn, "d-fixed", confidence=0.3, corrected=True)
    # Not the current labeller, or not a published OPEN label: none count.
    _seed_label(db_conn, "x-qwen", confidence=0.2, taxonomy_version="v7+qwen3.abc")
    _seed_label(db_conn, "x-nostamp", confidence=0.2, taxonomy_version=None)
    _seed_label(db_conn, "x-closed", confidence=0.2, status="CLOSED")
    _seed_label(db_conn, "x-flagged", confidence=0.2, enrichment_status="needs_human")
    _seed_label(db_conn, "x-nocat", confidence=0.2, category=None, level=None)
    # An OPEN job nobody labelled: counts toward openTotal only.
    _insert_job(db_conn, _make_job({"id": "x-bare", "source_id": "src-a"}))


class TestDeciderReasoningParse:
    def test_reads_category_and_level(self):
        from api.services.enrichment_monitor import parse_decider_confidences

        assert parse_decider_confidences(_reasoning(category_p="0.99", level_p="0.29")) == (
            0.99, 0.29,
        )
        # A real prod line: subcategory tail and the "(shipped None)" note.
        line = (
            "decider r3: category business_ops 1.00; level senior 0.96; "
            "subcategories recruiting 0.99 (shipped None)"
        )
        assert parse_decider_confidences(line) == (1.0, 0.96)

    def test_question_mark_is_none(self):
        from api.services.enrichment_monitor import parse_decider_confidences

        assert parse_decider_confidences(_reasoning(category_p="?")) == (None, 0.29)
        assert parse_decider_confidences(_reasoning(level_p="?")) == (0.99, None)
        assert parse_decider_confidences(_reasoning(category_p="?", level_p="?")) == (
            None, None,
        )

    def test_anything_else_is_none(self):
        from api.services.enrichment_monitor import parse_decider_confidences

        for text in (None, "", "because", "category growth 0.9; level mid 0.8;",
                     "decider r3: category growth high; level mid 0.80;"):
            assert parse_decider_confidences(text) == (None, None), text

    def test_a_slug_never_reads_a_longer_slugs_probability(self):
        """`accounting` is the tail of the retired `finance_accounting`, which
        r3 lines still carry. (The pattern is Postgres ARE; Python's `re` reads
        it the same way.)"""
        import re

        from api.services.enrichment_monitor import subcategory_probability_pattern

        pattern = subcategory_probability_pattern("accounting")
        head = "decider r3: category business_ops 0.99; level mid 0.29; subcategories "
        r3 = head + "sales 0.90, finance_accounting 0.40"
        r4 = head.replace("r3", "r4") + "finance 0.90, accounting 0.40"
        assert re.search(pattern, r3) is None
        match = re.search(pattern, r4)
        assert match is not None and match.group(1) == "0.40"


def _no_subs(**counts):
    """The summary keys of a category with no subcategories."""
    return {"subcategories": [], "noSubcategory": None, **counts}


class TestAdminEnrichmentSummary:
    URL = "/api/admin/enrichment/summary"

    def test_counts_only_open_decider_labels(self, client, db_conn):
        _seed_mixed(db_conn)
        resp = client.get(self.URL)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert {k: v for k, v in body.items() if k != "categories"} == {
            "openTotal": 10,       # every OPEN row; x-closed is the one left out
            "labelled": 5,         # d-hi, d-lo, d-at, d-below, d-fixed
            "lowConfidence": 2,    # d-lo, d-below
            "threshold": 0.7,
        }
        assert [(c["slug"], c["labelled"], c["lowConfidence"]) for c in body["categories"]] == [
            ("software_engineering", 3, 1),
            ("business_ops", 2, 1),
        ]

    def test_categories_tie_break_on_slug(self, client, db_conn):
        _seed_label(db_conn, "c-1", category="growth", confidence=0.9)
        _seed_label(db_conn, "c-2", category="data_scientist", confidence=0.9)
        _seed_label(db_conn, "c-3", confidence=0.9)
        _seed_label(db_conn, "c-4", confidence=0.9)
        slugs = [c["slug"] for c in client.get(self.URL).json()["categories"]]
        assert slugs == ["software_engineering", "data_scientist", "growth"]

    def test_empty(self, client, db_conn):
        assert client.get(self.URL).json() == {
            "openTotal": 0, "labelled": 0, "lowConfidence": 0,
            "threshold": 0.7, "categories": [],
        }

    def test_subcategory_counts_with_the_none_bucket(self, client, db_conn):
        """Each subcategory counts its jobs wherever the slug sits in the
        array, so a two-slug job counts twice; NULL and `{}` both land in the
        none bucket; only the current model's OPEN labels count."""
        ops = "business_ops"
        _seed_label(db_conn, "s-1", category=ops, subcategories=["sales"], confidence=0.9)
        _seed_label(db_conn, "s-2", category=ops, subcategories=["sales"], confidence=0.4)
        _seed_label(db_conn, "s-3", category=ops, confidence=0.3,
                    subcategories=["accounting", "sales"])
        _seed_label(db_conn, "s-4", category=ops, subcategories=["accounting"],
                    confidence=0.95)
        _seed_label(db_conn, "s-null", category=ops, subcategories=None, confidence=0.5)
        _seed_label(db_conn, "s-empty", category=ops, subcategories=[], confidence=0.9)
        # Corrected: labelled, never low.
        _seed_label(db_conn, "s-fixed", category=ops, subcategories=["sales"],
                    confidence=0.1, corrected=True)
        # Not counted at all.
        _seed_label(db_conn, "x-old", category=ops, subcategories=["sales"],
                    confidence=0.1, taxonomy_version="v7+qwen3.abc")
        _seed_label(db_conn, "x-closed", category=ops, subcategories=["sales"],
                    confidence=0.1, status="CLOSED")
        # A category without subcategories, and one whose jobs all have one.
        _seed_label(db_conn, "pm-1", category="product_manager", confidence=0.4)
        _seed_label(db_conn, "g-1", category="growth", subcategories=["product_marketing"],
                    confidence=0.6)

        cats = {c["slug"]: c for c in client.get(self.URL).json()["categories"]}
        assert cats["business_ops"] == {
            "slug": "business_ops", "labelled": 7, "lowConfidence": 3,
            "subcategories": [
                {"slug": "sales", "labelled": 4, "lowConfidence": 2},
                {"slug": "accounting", "labelled": 2, "lowConfidence": 1},
            ],
            "noSubcategory": {"labelled": 2, "lowConfidence": 1},
        }
        assert cats["product_manager"] == _no_subs(
            slug="product_manager", labelled=1, lowConfidence=1,
        )
        assert cats["growth"] == {
            "slug": "growth", "labelled": 1, "lowConfidence": 1,
            "subcategories": [{"slug": "product_marketing", "labelled": 1, "lowConfidence": 1}],
            # Has subcategories, so the bucket is there even at zero.
            "noSubcategory": {"labelled": 0, "lowConfidence": 0},
        }

    def test_subcategories_tie_break_on_slug(self, client, db_conn):
        for i, slug in enumerate(("sales", "recruiting", "legal_compliance", "sales")):
            _seed_label(db_conn, f"t-{i}", category="business_ops", subcategories=[slug])
        subs = client.get(self.URL).json()["categories"][0]["subcategories"]
        assert [s["slug"] for s in subs] == ["sales", "legal_compliance", "recruiting"]


def _ids(body):
    return [r["jobListingId"] for r in body["rows"]]


class TestAdminEnrichmentJobs:
    URL = "/api/admin/enrichment/jobs"

    def test_lists_every_decider_label_by_default(self, client, db_conn):
        _seed_mixed(db_conn)
        resp = client.get(self.URL)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        # Least sure first; the corrected row is listed (it is labelled).
        assert _ids(body) == ["d-fixed", "d-lo", "d-below", "d-at", "d-hi"]
        assert body["total"] == 5
        assert (body["limit"], body["offset"], body["threshold"]) == (25, 0, 0.7)

    def test_low_only(self, client, db_conn):
        _seed_mixed(db_conn)
        body = client.get(self.URL, params={"lowOnly": "true"}).json()
        assert _ids(body) == ["d-lo", "d-below"]
        assert body["total"] == 2
        body = client.get(self.URL, params={"lowOnly": "false"}).json()
        assert body["total"] == 5

    def test_row_shape(self, client, db_conn):
        _seed_label(
            db_conn, "r-1", category="software_engineering", level="senior",
            confidence=0.29, reasoning=_reasoning(category_p="0.99", level_p="0.29"),
            subcategories=["backend", "full_stack"], subcategory_confidence=0.81,
            tags=["python", "go"], first_seen_at="2026-11-12T16:10:31+00:00",
        )
        row = client.get(self.URL).json()["rows"][0]
        assert row == {
            "sourceId": "src-a",
            "jobListingId": "r-1",
            "title": "Title r-1",
            "company": "acme",
            "url": "https://example.com/r-1",
            "category": "software_engineering",
            "level": "senior",
            "subcategories": ["backend", "full_stack"],   # order kept, primary first
            "subcategoryConfidence": 0.81,
            "shownSubcategory": "backend",                # the primary
            "shownSubcategoryConfidence": 0.81,
            "tags": ["go", "python"],
            "classifyConfidence": 0.29,
            "categoryConfidence": 0.99,
            "levelConfidence": 0.29,
            "classifyReasoning": _reasoning(category_p="0.99", level_p="0.29"),
            "enrichedAt": row["enrichedAt"],
            "humanCorrectedAt": None,
            "firstSeenAt": row["firstSeenAt"],
        }
        assert datetime.fromisoformat(row["enrichedAt"]) == datetime(
            2026, 11, 1, tzinfo=timezone.utc
        )
        assert datetime.fromisoformat(row["firstSeenAt"]) == datetime(
            2026, 11, 12, 16, 10, 31, tzinfo=timezone.utc
        )

    def test_corrected_rows_say_so(self, client, db_conn):
        _seed_label(db_conn, "c-1", confidence=0.3, corrected=True)
        row = client.get(self.URL).json()["rows"][0]
        assert datetime.fromisoformat(row["humanCorrectedAt"]) == datetime(
            2026, 11, 2, tzinfo=timezone.utc
        )

    def test_null_subcategories_stay_null_and_empty_stays_empty(self, client, db_conn):
        _seed_label(db_conn, "s-null", confidence=0.1)
        _seed_label(db_conn, "s-empty", confidence=0.2, subcategories=[],
                    subcategory_confidence=0.4)
        rows = {r["jobListingId"]: r for r in client.get(self.URL).json()["rows"]}
        assert rows["s-null"]["subcategories"] is None
        assert rows["s-empty"]["subcategories"] == []
        # Nothing to show for either, even with a stale stored number.
        for r in rows.values():
            assert (r["shownSubcategory"], r["shownSubcategoryConfidence"]) == (None, None)

    def test_company_is_the_display_name_with_the_id_as_fallback(self, client, db_conn):
        """A custom board's id is `u-…`, which tells the admin nothing. The
        owner's rename wins, then the derived name, then the raw id when there
        is no companies row at all."""
        _insert_company(db_conn, "u-4pbocf3o0k")
        _insert_company(db_conn, "u-renamed")
        cur = db_conn.cursor()
        cur.execute("UPDATE companies SET display_name = 'Oracle' WHERE id = 'u-4pbocf3o0k'")
        cur.execute(
            "UPDATE companies SET display_name = 'Derived', "
            "user_display_name = 'My Name' WHERE id = 'u-renamed'"
        )
        db_conn.commit()
        _seed_label(db_conn, "n-1", confidence=0.1, company="u-4pbocf3o0k")
        _seed_label(db_conn, "n-2", confidence=0.2, company="u-renamed")
        _seed_label(db_conn, "n-3", confidence=0.3, company="no-row-co")
        rows = client.get(self.URL).json()["rows"]
        assert [r["company"] for r in rows] == ["Oracle", "My Name", "no-row-co"]

    def test_unparseable_reasoning_gives_null_confidences(self, client, db_conn):
        _seed_label(db_conn, "u-1", confidence=0.4, reasoning="because")
        row = client.get(self.URL).json()["rows"][0]
        assert row["categoryConfidence"] is None
        assert row["levelConfidence"] is None
        assert row["classifyReasoning"] == "because"

    def test_category_filter(self, client, db_conn):
        _seed_mixed(db_conn)
        _seed_label(db_conn, "b-2", category="business_ops", confidence=0.1)
        body = client.get(self.URL, params={"category": "business_ops"}).json()
        assert _ids(body) == ["b-2", "d-below", "d-at"]
        assert body["total"] == 3
        body = client.get(
            self.URL, params={"category": "business_ops", "lowOnly": "true"}
        ).json()
        assert (_ids(body), body["total"]) == (["b-2", "d-below"], 2)
        # Well-formed but unknown: an empty page, not an error.
        body = client.get(self.URL, params={"category": "astronaut"}).json()
        assert (body["rows"], body["total"]) == ([], 0)

    def _seed_ops(self, db_conn):
        """Business Ops jobs where Accounting is the primary, the
        second slug, absent, or listed without a parseable number."""
        ops = "business_ops"

        def line(subs):
            return f"decider r3: category business_ops 0.95; level mid 0.90; subcategories {subs}"

        _seed_label(db_conn, "ac-primary", category=ops, confidence=0.9,
                    subcategories=["accounting"], subcategory_confidence=0.85,
                    reasoning=line("accounting 0.85"))
        # Second slug: shows ITS 0.40, not the primary's 0.90.
        _seed_label(db_conn, "ac-second", category=ops, confidence=0.6,
                    subcategories=["sales", "accounting"], subcategory_confidence=0.9,
                    reasoning=line("sales 0.90, accounting 0.40"))
        # Listed after a `?` item and before a shipped note.
        _seed_label(db_conn, "ac-third", category=ops, confidence=0.5,
                    subcategories=["recruiting", "accounting"],
                    subcategory_confidence=None,
                    reasoning=line("recruiting ?, accounting 0.62 (shipped ['recruiting'])"))
        # The slug only appears in the shipped note / with `?` / not at all.
        _seed_label(db_conn, "ac-note", category=ops, confidence=0.4,
                    subcategories=["accounting"], subcategory_confidence=0.7,
                    reasoning=line("sales 0.70 (shipped ['accounting'])"))
        _seed_label(db_conn, "ac-qmark", category=ops, confidence=0.3,
                    subcategories=["accounting"],
                    reasoning=line("accounting ?"))
        _seed_label(db_conn, "ac-garbage", category=ops, confidence=0.2,
                    subcategories=["accounting"], reasoning="because")
        # Other Business Ops rows: a sales-only job and two with none.
        _seed_label(db_conn, "sales-only", category=ops, confidence=0.1,
                    subcategories=["sales"], subcategory_confidence=0.5,
                    reasoning=line("sales 0.50"))
        _seed_label(db_conn, "none-null", category=ops, confidence=0.35)
        _seed_label(db_conn, "none-empty", category=ops, confidence=0.75, subcategories=[])

    def _get(self, client, **params):
        resp = client.get(self.URL, params=params)
        assert resp.status_code == 200, resp.text
        return resp.json()

    def test_subcategory_filter_matches_either_slot(self, client, db_conn):
        self._seed_ops(db_conn)
        body = self._get(client, category="business_ops", subcategory="accounting")
        assert set(_ids(body)) == {"ac-primary", "ac-second", "ac-third", "ac-note",
                                   "ac-qmark", "ac-garbage"}
        assert body["total"] == 6
        assert {r["shownSubcategory"] for r in body["rows"]} == {"accounting"}

    def test_selected_subcategory_shows_its_own_probability(self, client, db_conn):
        self._seed_ops(db_conn)
        rows = {
            r["jobListingId"]: r["shownSubcategoryConfidence"]
            for r in self._get(
                client, category="business_ops", subcategory="accounting"
            )["rows"]
        }
        assert rows == {
            "ac-primary": 0.85, "ac-second": 0.4, "ac-third": 0.62,
            # Not in the list, `?`, garbage: NULL, never the primary's number.
            "ac-note": None, "ac-qmark": None, "ac-garbage": None,
        }

    def test_subcategory_sort_both_ways_nulls_last(self, client, db_conn):
        self._seed_ops(db_conn)
        sel = {"category": "business_ops", "subcategory": "accounting",
               "sort": "subcategory"}
        up = _ids(self._get(client, **sel, dir="asc"))
        down = _ids(self._get(client, **sel, dir="desc"))
        assert up[:3] == ["ac-second", "ac-third", "ac-primary"]
        assert down[:3] == ["ac-primary", "ac-third", "ac-second"]
        # NULLs last both ways, tied, so newest posted first then the key.
        assert up[3:] == down[3:] == ["ac-garbage", "ac-note", "ac-qmark"]

    def test_subcategory_sort_without_a_selection_uses_the_primary(self, client, db_conn):
        self._seed_ops(db_conn)
        body = self._get(client, category="business_ops", sort="subcategory", dir="desc")
        ids = _ids(body)
        # Stored primary confidences: ac-second 0.9, ac-primary 0.85,
        # ac-note 0.7, sales-only 0.5; the rest have none.
        assert ids[:4] == ["ac-second", "ac-primary", "ac-note", "sales-only"]
        assert set(ids[4:]) == {"ac-third", "ac-qmark", "ac-garbage", "none-null",
                                "none-empty"}
        shown = {r["jobListingId"]: r["shownSubcategory"] for r in body["rows"]}
        assert (shown["ac-second"], shown["none-null"]) == ("sales", None)

    def test_no_subcategory(self, client, db_conn):
        self._seed_ops(db_conn)
        body = self._get(client, category="business_ops", noSubcategory="true")
        assert _ids(body) == ["none-null", "none-empty"]
        body = self._get(client, category="business_ops", noSubcategory="true",
                         lowOnly="true")
        assert _ids(body) == ["none-null"]

    def test_score_sort_both_ways(self, client, db_conn):
        _seed_label(db_conn, "o-60", confidence=0.6)
        _seed_label(db_conn, "o-10", confidence=0.1)
        _seed_label(db_conn, "o-50-old", confidence=0.5,
                    first_seen_at="2026-09-01T00:00:00+00:00")
        _seed_label(db_conn, "o-50-new", confidence=0.5,
                    first_seen_at="2026-11-20T00:00:00+00:00")
        _seed_label(db_conn, "o-none", confidence=None)
        assert _ids(self._get(client)) == _ids(self._get(client, sort="score", dir="asc"))
        assert _ids(self._get(client, sort="score", dir="asc")) == [
            "o-10", "o-50-new", "o-50-old", "o-60", "o-none",
        ]
        assert _ids(self._get(client, sort="score", dir="desc")) == [
            "o-60", "o-50-new", "o-50-old", "o-10", "o-none",
        ]

    def test_posted_sort_both_ways(self, client, db_conn):
        _seed_label(db_conn, "p-mid", first_seen_at="2026-10-15T00:00:00+00:00")
        _seed_label(db_conn, "p-new", first_seen_at="2026-11-20T00:00:00+00:00")
        _seed_label(db_conn, "p-old", first_seen_at="2026-09-01T00:00:00+00:00")
        _seed_label(db_conn, "p-tie-b", source_id="src-b",
                    first_seen_at="2026-10-15T00:00:00+00:00")
        assert _ids(self._get(client, sort="posted", dir="desc")) == [
            "p-new", "p-tie-b", "p-mid", "p-old",
        ]
        assert _ids(self._get(client, sort="posted", dir="asc")) == [
            "p-old", "p-mid", "p-tie-b", "p-new",
        ]

    @pytest.mark.parametrize("sort", ["score", "subcategory", "posted"])
    @pytest.mark.parametrize("direction", ["asc", "desc"])
    def test_paging_over_ties_is_stable(self, client, db_conn, sort, direction):
        """Every title-only label is exactly 0.5 and many jobs share a posted
        date. Without the primary-key tail, OFFSET paging over ties repeats
        some rows and hides others."""
        keys = [("src-b", "t-1"), ("src-a", "t-3"), ("src-a", "t-1"),
                ("src-b", "t-0"), ("src-a", "t-2")]
        for source_id, job_id in keys:
            _seed_label(db_conn, job_id, source_id=source_id, confidence=0.5)
        seen = []
        for offset in (0, 2, 4):
            body = self._get(client, sort=sort, dir=direction, limit=2, offset=offset)
            assert body["total"] == 5
            seen.extend((r["sourceId"], r["jobListingId"]) for r in body["rows"])
        assert sorted(seen) == sorted(keys)
        one_page = self._get(client, sort=sort, dir=direction, limit=5)
        assert seen == [(r["sourceId"], r["jobListingId"]) for r in one_page["rows"]]

    def test_bad_params_422(self, client, db_conn):
        for params in (
            {"category": "Business-Ops"}, {"category": "a" * 41},
            {"category": "drop table"}, {"limit": 0}, {"limit": 101},
            {"offset": -1}, {"sort": "title"}, {"sort": "first_seen_at desc"},
            {"dir": "up"}, {"dir": "desc; drop table job_listings"},
            {"lowOnly": "maybe"}, {"subcategory": "Sales"},
        ):
            assert client.get(self.URL, params=params).status_code == 422, params

    def test_impossible_selections_422(self, client, db_conn):
        for params in (
            # A subcategory needs its own category.
            {"subcategory": "sales"},
            {"category": "software_engineering", "subcategory": "sales"},
            {"category": "business_ops", "subcategory": "astronaut"},
            {"category": "astronaut", "subcategory": "sales"},
            # "No subcategory" needs a category that has them.
            {"noSubcategory": "true"},
            {"category": "product_manager", "noSubcategory": "true"},
            # Not both.
            {"category": "business_ops", "subcategory": "sales", "noSubcategory": "true"},
        ):
            resp = client.get(self.URL, params=params)
            assert resp.status_code == 422, params
            assert isinstance(resp.json()["detail"], str), params

    def test_the_old_low_confidence_route_is_gone(self, client, db_conn):
        assert client.get("/api/admin/enrichment/low-confidence").status_code == 404


class TestPublicSettings:
    """GET /api/jobs/settings — the unauthenticated reveal-flag read."""

    URL = "/api/jobs/settings"

    def test_unauthenticated_get_returns_the_default_on_an_empty_table(self, client):
        resp = client.get(self.URL)
        assert resp.status_code == 200, resp.text
        assert resp.json() == {"sweSubcategoriesEnabled": False}

    def test_reflects_a_directly_inserted_row(self, client, db_conn):
        cur = db_conn.cursor()
        cur.execute("TRUNCATE app_settings")
        cur.execute(
            "INSERT INTO app_settings (key, value) VALUES "
            "('swe_subcategories_enabled', 'true'::jsonb)"
        )
        db_conn.commit()
        try:
            assert client.get(self.URL).json() == {"sweSubcategoriesEnabled": True}
        finally:
            cur.execute("TRUNCATE app_settings")
            db_conn.commit()

    def test_a_read_failure_returns_false_NOT_a_500(self, client, db_conn):
        """FAIL CLOSED. This endpoint is unauthenticated and on the critical
        path for every visitor; a 500 mid-deploy would break the page. Hidden is
        the right failure direction for a reveal flag — the alternative is
        revealing a filter that returns nothing."""
        cur = db_conn.cursor()
        cur.execute("DROP TABLE IF EXISTS app_settings")
        db_conn.commit()
        try:
            resp = client.get(self.URL)
            assert resp.status_code == 200, resp.text
            assert resp.json() == {"sweSubcategoriesEnabled": False}
        finally:
            cur.execute(
                "CREATE TABLE IF NOT EXISTS app_settings ("
                "  key TEXT PRIMARY KEY,"
                "  value JSONB NOT NULL,"
                "  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
                "  updated_by TEXT)"
            )
            db_conn.commit()

    def test_the_response_names_its_fields_and_leaks_nothing_else(self, client):
        """A hard boundary: the model names one field rather than dumping the
        settings table, so an admin-only setting added later cannot leak by
        being appended to one dict."""
        assert set(client.get(self.URL).json()) == {"sweSubcategoriesEnabled"}


class TestJobFacets:
    def test_facets_catalog(self, client):
        resp = client.get("/api/jobs/facets")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        cats = [c["slug"] for c in body["categories"]]
        # No `project_manager`: it was retired by
        # `retire_project_manager_category` — it had been seeded here and listed
        # in CATEGORY_SLUGS while being ABSENT from the enricher's own taxonomy.
        # `design` (added by `add_design_category`) sits in its old slot, 3.
        assert cats == [
            "software_engineering", "hardware_engineer", "product_manager",
            "design", "data_scientist", "growth", "business_ops",
        ]
        labels = {c["slug"]: c["label"] for c in body["categories"]}
        assert labels["design"] == "Design"
        levels = {l["slug"]: l for l in body["levels"]}
        assert levels["new_grad"]["parentSlug"] == "entry"
        assert levels["entry"]["parentSlug"] is None
        # intern is standalone (its own filter), never a child of another tier
        assert levels["intern"]["parentSlug"] is None
        # rank ordering: intern first (rank 0), then new_grad (the intern
        # migration renumbered the six pre-existing tiers +1)
        assert [l["slug"] for l in body["levels"]][0] == "intern"

    def test_facets_catalog_carries_the_third_dimension(self, client):
        """PHASE 2: `subcategories` is populated, not `[]`.

        The prod equivalent is
        `curl .../api/jobs/facets | jq '[.subcategories|length,(.categories|length)]'`
        returning `[42, 7]`.
        """
        body = client.get("/api/jobs/facets").json()

        assert set(body) >= {"categories", "levels", "subcategories"}
        subs = body["subcategories"]
        assert len(subs) == 42
        assert len(body["categories"]) == 7
        assert "project_manager" not in [c["slug"] for c in body["categories"]]

        # `parentSlug` on THIS dimension is a GROUPING edge — the category each
        # row belongs to — and must never be fed to the client's LEVEL
        # expansion builder, where the same field name means something else.
        # Ordered by sort_order, contiguous 0..41, grouped by category.
        assert [s["sortOrder"] for s in subs] == list(range(42))
        parents = [s["parentSlug"] for s in subs]
        assert parents == (
            ["software_engineering"] * 19 + ["hardware_engineer"] * 8
            + ["design"] * 2 + ["growth"] * 4 + ["business_ops"] * 9
        )
        design = [(s["slug"], s["label"]) for s in subs if s["parentSlug"] == "design"]
        assert design == [("product_design", "Product & UI Design"), ("ux_research", "UX Research")]
        swe = [s["slug"] for s in subs if s["parentSlug"] == "software_engineering"]
        assert swe == sorted(swe)
        assert subs[2]["slug"] == "backend"
        assert subs[2]["label"] == "Backend"
        by_slug = {s["slug"]: s["label"] for s in subs}
        assert by_slug["program_project_mgmt"] == "Program & Project Management"
        assert by_slug["embedded_systems"] == "Embedded Systems"
        assert (by_slug["finance"], by_slug["accounting"]) == ("Finance", "Accounting")
        assert "finance_accounting" not in by_slug
