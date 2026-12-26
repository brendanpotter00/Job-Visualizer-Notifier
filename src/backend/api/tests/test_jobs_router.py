"""Tests for GET /api/jobs and GET /api/jobs/{source_id}/{id} endpoints."""

import json

import pytest
from psycopg2.extras import RealDictCursor

from scripts.shared.constants import SourceId

from .conftest import _make_job, _insert_job


def _insert_location(conn, *, id, canonical_name, kind="city", city=None,
                     region=None, country=None, remote_scope=None) -> None:
    """Insert a canonical ``locations`` row with an explicit id."""
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO locations"
        " (id, canonical_name, kind, city, region, country, remote_scope)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (id, canonical_name, kind, city, region, country, remote_scope),
    )
    conn.commit()


def _link_job_location(conn, *, job_listing_id, normalized_location_id,
                       is_primary=False) -> None:
    """Link a job to a canonical location via the ``job_locations`` join."""
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO job_locations"
        " (job_listing_id, normalized_location_id, is_primary)"
        " VALUES (%s, %s, %s)",
        (job_listing_id, normalized_location_id, is_primary),
    )
    conn.commit()


@pytest.fixture(autouse=True)
def seed_jobs(db_conn):
    """Seed the 4 default test jobs used by most tests.

    `source_id` is set explicitly per company (google_scraper vs apple_scraper)
    so the seeded rows match the source they pretend to belong to. The default
    in `_make_job` is `google_scraper`, which would silently misfile apple rows
    if we relied on it — a future apple-route test addressing these ids would
    silently look in the wrong source namespace.
    """
    jobs = [
        _make_job({"id": "google-123", "title": "Software Engineer", "company": "google",
                    "source_id": SourceId.GOOGLE,
                    "location": "Mountain View, CA", "status": "OPEN",
                    "last_seen_at": "2025-01-15T10:00:00Z"}),
        _make_job({"id": "google-456", "title": "Data Scientist", "company": "google",
                    "source_id": SourceId.GOOGLE,
                    "location": "New York, NY", "status": "CLOSED",
                    "last_seen_at": "2025-01-12T10:00:00Z"}),
        _make_job({"id": "apple-789", "title": "Machine Learning Engineer", "company": "apple",
                    "source_id": SourceId.APPLE,
                    "location": "Cupertino, CA", "status": "OPEN",
                    "last_seen_at": "2025-01-16T10:00:00Z"}),
        _make_job({"id": "apple-101", "title": "iOS Developer", "company": "apple",
                    "source_id": SourceId.APPLE,
                    "location": "Austin, TX", "status": "OPEN",
                    "last_seen_at": "2025-01-14T10:00:00Z"}),
    ]
    for job in jobs:
        _insert_job(db_conn, job)


def test_get_jobs_filters_by_company(client):
    resp = client.get("/api/jobs", params={"company": "google"})
    jobs = resp.json()
    assert len(jobs) == 2
    assert all(j["company"] == "google" for j in jobs)


def test_get_jobs_applies_limit(client):
    resp = client.get("/api/jobs", params={"limit": 2})
    assert len(resp.json()) == 2


def test_get_jobs_applies_offset(client):
    resp = client.get("/api/jobs", params={"offset": 2})
    assert len(resp.json()) == 2


def test_get_jobs_orders_by_last_seen_at_descending(client):
    resp = client.get("/api/jobs")
    jobs = resp.json()
    last_seen_values = [j["lastSeenAt"] for j in jobs]
    assert last_seen_values == sorted(last_seen_values, reverse=True)


def test_get_job_by_id(client):
    resp = client.get(f"/api/jobs/{SourceId.GOOGLE}/google-123")
    assert resp.status_code == 200
    job = resp.json()
    assert job["id"] == "google-123"
    assert job["title"] == "Software Engineer"
    assert job["company"] == "google"


def _parse_iso(value: str):
    from datetime import datetime
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def test_read_path_reflects_sidecar_not_stale_job_listings(client, db_conn):
    """Units 3+4: both /api/jobs and /api/jobs/{id} source last_seen_at /
    consecutive_misses from the job_freshness sidecar (via JOIN).

    Before Unit 4 this test diverged the two tables and asserted the read
    followed the sidecar. The contract migration (18fe9c20a8fd) dropped the
    job_listings copies, so there is nothing left to diverge *from* — the
    remaining guard is that a sidecar-only advance (the shape the Unit-2 write
    path produces) reaches the response, while the untouched job_listings
    timestamps stay where they were seeded.
    """
    _insert_job(db_conn, _make_job({
        "id": "sidecar-read-1", "company": "google", "source_id": SourceId.GOOGLE,
        "status": "OPEN", "first_seen_at": "2025-01-01T00:00:00Z",
        "last_seen_at": "2025-01-01T00:00:00Z",
    }))
    cur = db_conn.cursor()
    # Sidecar advances (as the Unit-2 write path would); job_listings is not
    # touched — it no longer carries these two columns at all.
    cur.execute(
        "UPDATE job_freshness SET last_seen_at = %s, consecutive_misses = %s "
        "WHERE source_id = %s AND id = %s",
        ("2025-06-30T12:00:00Z", 7, SourceId.GOOGLE, "sidecar-read-1"),
    )
    db_conn.commit()

    listed = next(j for j in client.get("/api/jobs").json() if j["id"] == "sidecar-read-1")
    assert _parse_iso(listed["firstSeenAt"]) == _parse_iso("2025-01-01T00:00:00Z")
    assert _parse_iso(listed["lastSeenAt"]) == _parse_iso("2025-06-30T12:00:00Z")
    assert listed["consecutiveMisses"] == 7

    detail = client.get(f"/api/jobs/{SourceId.GOOGLE}/sidecar-read-1").json()
    assert _parse_iso(detail["lastSeenAt"]) == _parse_iso("2025-06-30T12:00:00Z")
    assert detail["consecutiveMisses"] == 7


def test_get_job_disambiguates_same_id_across_source_ids(client, db_conn):
    """Two jobs that share an `id` but differ in `source_id` must be
    addressable independently via /api/jobs/{source_id}/{id}. Catches a
    regression that drops `source_id = %s` from the WHERE clause — that
    bug would return the same row for both URLs.
    """
    shared_id = "collide-42"
    _insert_job(db_conn, _make_job({
        "id": shared_id,
        "source_id": SourceId.GOOGLE,
        "title": "Google Role",
        "company": "google",
    }))
    _insert_job(db_conn, _make_job({
        "id": shared_id,
        "source_id": SourceId.GREENHOUSE,
        "title": "Greenhouse Role",
        "company": "stripe",
    }))

    google_resp = client.get(f"/api/jobs/{SourceId.GOOGLE}/{shared_id}")
    assert google_resp.status_code == 200
    google_job = google_resp.json()
    assert google_job["id"] == shared_id
    assert google_job["title"] == "Google Role"
    assert google_job["company"] == "google"

    greenhouse_resp = client.get(f"/api/jobs/{SourceId.GREENHOUSE}/{shared_id}")
    assert greenhouse_resp.status_code == 200
    greenhouse_job = greenhouse_resp.json()
    assert greenhouse_job["id"] == shared_id
    assert greenhouse_job["title"] == "Greenhouse Role"
    assert greenhouse_job["company"] == "stripe"


def test_get_job_returns_404_when_source_id_mismatches_real_id(client, db_conn):
    """A real `id` looked up under the wrong `source_id` must 404 — proves
    the WHERE clause uses both columns.
    """
    real_id = "real-id-7"
    _insert_job(db_conn, _make_job({
        "id": real_id,
        "source_id": SourceId.GOOGLE,
        "title": "Real Google Role",
        "company": "google",
    }))

    # Confirm the row IS reachable under its real source_id (guards against
    # the test passing just because of a typo / missing seed).
    ok = client.get(f"/api/jobs/{SourceId.GOOGLE}/{real_id}")
    assert ok.status_code == 200

    mismatch = client.get(f"/api/jobs/{SourceId.GREENHOUSE}/{real_id}")
    assert mismatch.status_code == 404


def test_get_jobs_filters_by_status_open(client):
    resp = client.get("/api/jobs", params={"status": "OPEN"})
    jobs = resp.json()
    assert len(jobs) == 3
    assert all(j["status"] == "OPEN" for j in jobs)


# -- Batched `companies` query param (Recent Jobs page) --


def test_get_jobs_companies_returns_jobs_for_each_listed_company(client):
    resp = client.get("/api/jobs", params={"companies": "google,apple"})
    assert resp.status_code == 200
    jobs = resp.json()
    assert len(jobs) == 4
    assert {j["company"] for j in jobs} == {"google", "apple"}


def test_get_jobs_companies_combines_with_status(client):
    resp = client.get("/api/jobs", params={"companies": "google,apple", "status": "OPEN"})
    jobs = resp.json()
    assert len(jobs) == 3
    assert all(j["status"] == "OPEN" for j in jobs)
    assert {j["company"] for j in jobs} == {"google", "apple"}


def test_get_jobs_companies_unknown_id_returns_subset(client):
    resp = client.get("/api/jobs", params={"companies": "google,nonexistent"})
    assert resp.status_code == 200
    jobs = resp.json()
    assert {j["company"] for j in jobs} == {"google"}


def test_get_jobs_companies_rejects_empty_value(client):
    resp = client.get("/api/jobs", params={"companies": ""})
    assert resp.status_code in (400, 422)


def test_get_jobs_companies_rejects_empty_id_in_list(client):
    resp = client.get("/api/jobs", params={"companies": "google,,apple"})
    assert resp.status_code == 400


def test_get_jobs_rejects_both_company_and_companies(client):
    resp = client.get(
        "/api/jobs", params={"company": "google", "companies": "google,apple"}
    )
    assert resp.status_code == 400


def test_get_jobs_companies_rejects_too_many_ids(client):
    # 151 distinct ids (one over the 150 cap)
    ids = ",".join(f"co{i}" for i in range(151))
    resp = client.get("/api/jobs", params={"companies": ids})
    assert resp.status_code == 400


def test_get_jobs_companies_rejects_invalid_id_pattern(client):
    resp = client.get("/api/jobs", params={"companies": "google,bad id"})
    assert resp.status_code == 400


# -- List endpoint returns trimmed details --


def test_list_endpoint_returns_trimmed_details(client, db_conn):
    """List endpoint strips large JSONB blobs, keeping only frontend-needed fields."""
    _insert_job(db_conn, _make_job({
        "id": "trim-test",
        "details": json.dumps({
            "experience_level": "Senior",
            "is_remote_eligible": True,
            "about_the_job": "A" * 5000,
            "minimum_qualifications": "B" * 5000,
        }),
        "ai_metadata": json.dumps({"scores": [1, 2, 3]}),
    }))
    resp = client.get("/api/jobs", params={"company": "google"})
    # Find our specific job (seed_jobs also inserts google jobs)
    job = next(j for j in resp.json() if j["id"] == "trim-test")
    details = json.loads(job["details"])
    assert details["experience_level"] == "Senior"
    assert details["is_remote_eligible"] is True
    assert "about_the_job" not in details
    assert "minimum_qualifications" not in details
    assert json.loads(job["aiMetadata"]) == {}


def test_detail_endpoint_returns_full_details(client, db_conn):
    """Detail endpoint still returns the full JSONB blobs."""
    full_details = {
        "experience_level": "Senior",
        "about_the_job": "Full description here",
    }
    _insert_job(db_conn, _make_job({
        "id": "detail-full-test",
        "details": json.dumps(full_details),
    }))
    resp = client.get(f"/api/jobs/{SourceId.GOOGLE}/detail-full-test")
    details = json.loads(resp.json()["details"])
    assert details["experience_level"] == "Senior"
    assert details["about_the_job"] == "Full description here"


def test_get_jobs_returns_iso8601_datetime_strings(client, db_conn):
    """After migrations 0003/0004, DB columns are timestamptz; Pydantic must
    serialize them as ISO 8601 strings matching the frontend BackendJobListing
    contract.
    """
    import re
    from datetime import datetime

    # Seed an extra job that populates the nullable timestamp fields so the
    # regex loop also exercises postedOn and closedOn (which are NULL on the
    # default seed fixture's rows).
    _insert_job(db_conn, _make_job({
        "id": "iso-fields-job",
        "status": "CLOSED",
        "posted_on": "2025-01-05T12:00:00Z",
        "closed_on": "2025-01-20T18:30:00Z",
        "last_seen_at": "2025-01-20T18:30:00Z",
    }))

    resp = client.get("/api/jobs")
    assert resp.status_code == 200
    jobs = resp.json()
    assert len(jobs) > 0

    # Conservative ISO 8601 regex: YYYY-MM-DDTHH:MM:SS with optional
    # microseconds and either a named offset or 'Z'.
    iso_re = re.compile(
        r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?([+-]\d{2}:\d{2}|Z)$"
    )

    saw_posted_on = False
    saw_closed_on = False
    for job in jobs:
        for field in ("createdAt", "firstSeenAt", "lastSeenAt"):
            value = job[field]
            assert isinstance(value, str), f"{field} must be str, got {type(value)}"
            assert iso_re.match(value), f"{field}={value!r} is not ISO 8601"
            # And it must round-trip via fromisoformat.
            datetime.fromisoformat(value)
        # postedOn / closedOn are nullable; check shape only when populated.
        for field in ("postedOn", "closedOn"):
            value = job.get(field)
            if value is None:
                continue
            assert isinstance(value, str), f"{field} must be str, got {type(value)}"
            assert iso_re.match(value), f"{field}={value!r} is not ISO 8601"
            datetime.fromisoformat(value)
            if field == "postedOn":
                saw_posted_on = True
            else:
                saw_closed_on = True

    # Guardrail: the seeded job above should have exercised both fields.
    assert saw_posted_on, "expected at least one job with non-null postedOn"
    assert saw_closed_on, "expected at least one job with non-null closedOn"


# -- Normalized location tags (job_locations join) --


def test_get_jobs_includes_normalized_location_tags(client, db_conn):
    """A multi-location job exposes all its canonical tags, primary first.

    This is the contract the Recent Jobs location filter relies on: one job ->
    N location tags, so selecting "Austin, TX, US" matches a job that is also
    tagged Atlanta.
    """
    _insert_location(db_conn, id=9001, canonical_name="Austin, TX, US",
                     city="Austin", region="TX", country="US")
    _insert_location(db_conn, id=9002, canonical_name="Atlanta, GA, US",
                     city="Atlanta", region="GA", country="US")
    _insert_job(db_conn, _make_job({
        "id": "multi-loc-1", "company": "google", "source_id": SourceId.GOOGLE,
        "location": "Austin, TX, USA; Atlanta, GA, USA",
    }))
    # Insert non-primary first to prove ordering is by is_primary, not insert order.
    _link_job_location(db_conn, job_listing_id="multi-loc-1",
                       normalized_location_id=9002, is_primary=False)
    _link_job_location(db_conn, job_listing_id="multi-loc-1",
                       normalized_location_id=9001, is_primary=True)

    resp = client.get("/api/jobs", params={"company": "google"})
    assert resp.status_code == 200
    job = next(j for j in resp.json() if j["id"] == "multi-loc-1")

    tags = job["locations"]
    assert [t["canonicalName"] for t in tags] == ["Austin, TX, US", "Atlanta, GA, US"]
    assert tags[0]["isPrimary"] is True
    assert tags[1]["isPrimary"] is False
    assert tags[0]["kind"] == "city"
    assert tags[0]["city"] == "Austin"
    assert tags[0]["region"] == "TX"
    assert tags[0]["country"] == "US"
    assert tags[0]["remoteScope"] is None


def test_get_jobs_returns_empty_locations_for_unnormalized_job(client):
    """A job with no job_locations rows (unnormalized) returns locations: []."""
    resp = client.get("/api/jobs", params={"company": "apple"})
    # apple-101 (Austin, TX) is seeded with no normalized tags.
    job = next(j for j in resp.json() if j["id"] == "apple-101")
    assert job["locations"] == []


def test_get_job_by_id_includes_location_tags(client, db_conn):
    """The detail endpoint also surfaces the canonical location tags."""
    _insert_location(db_conn, id=9100, canonical_name="Remote (US)",
                     kind="remote", country="US", remote_scope="us")
    _insert_job(db_conn, _make_job({
        "id": "detail-loc-1", "company": "google", "source_id": SourceId.GOOGLE,
        "location": "Remote - US",
    }))
    _link_job_location(db_conn, job_listing_id="detail-loc-1",
                       normalized_location_id=9100, is_primary=True)

    resp = client.get(f"/api/jobs/{SourceId.GOOGLE}/detail-loc-1")
    assert resp.status_code == 200
    tags = resp.json()["locations"]
    assert len(tags) == 1
    assert tags[0]["canonicalName"] == "Remote (US)"
    assert tags[0]["kind"] == "remote"
    assert tags[0]["city"] is None
    assert tags[0]["remoteScope"] == "us"


# --- soft-deactivated ("hidden") companies -----------------------------------
#
# `companies.enabled = FALSE` is the soft-deactivation switch. It already gated
# the worker fan-out, GET /api/companies and auto-enroll, but NOT /api/jobs —
# which reads job_listings with no reference to `companies`, so a retired
# company's rows were still served publicly. `_HIDDEN_COMPANY_PREDICATE`
# (services/database.py) closes that on the list + detail reads.
#
# Local copy of the companies-row helper: test_companies_router.py has an
# equivalent `_insert_company`, but the two modules do not share helpers today
# and the shared conftest deliberately only owns job/user/run seeding.


def _insert_company(conn, company_id, *, enabled=True, ats="greenhouse"):
    """Insert a `companies` row (the deactivation switch lives here)."""
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO companies (id, display_name, ats, board_token, enabled)"
        " VALUES (%s, %s, %s, %s, %s)",
        (company_id, company_id.title(), ats, company_id, enabled),
    )
    conn.commit()


def test_company_id_with_a_dot_is_accepted(client, db_conn):
    """Ids like happyrobot.ai are real; ``..`` shapes are still refused."""
    _insert_company(db_conn, "happyrobot.ai")
    _insert_job(db_conn, _make_job({
        "id": "robot-1", "company": "happyrobot.ai", "source_id": SourceId.ASHBY,
        "status": "OPEN",
    }))

    resp = client.get("/api/jobs", params={"company": "happyrobot.ai", "status": "OPEN"})
    assert resp.status_code == 200
    assert [job["id"] for job in resp.json()] == ["robot-1"]

    assert client.get("/api/jobs", params={"company": "../x"}).status_code == 422


def test_disabled_company_jobs_are_hidden_from_companies_batch(client, db_conn):
    """The batched ?companies= path drops the deactivated id, keeps the rest."""
    _insert_company(db_conn, "retired", enabled=False)
    _insert_job(db_conn, _make_job({
        "id": "retired-2", "company": "retired", "source_id": SourceId.GREENHOUSE,
    }))

    resp = client.get("/api/jobs", params={"companies": "google,retired"})
    assert resp.status_code == 200
    companies = {j["company"] for j in resp.json()}
    assert companies == {"google"}


def test_disabled_company_jobs_are_hidden_from_unfiltered_list(client, db_conn):
    """A bare GET still returns exactly the 4 seeded rows, not the hidden one."""
    _insert_company(db_conn, "retired", enabled=False)
    _insert_job(db_conn, _make_job({
        "id": "retired-3", "company": "retired", "source_id": SourceId.GREENHOUSE,
    }))

    jobs = client.get("/api/jobs").json()
    assert len(jobs) == 4
    assert all(j["company"] != "retired" for j in jobs)


def test_enabled_company_jobs_still_visible(client, db_conn):
    """A company row with enabled=True is untouched by the anti-join."""
    _insert_company(db_conn, "stillhere", enabled=True)
    _insert_job(db_conn, _make_job({
        "id": "stillhere-1", "company": "stillhere", "source_id": SourceId.GREENHOUSE,
    }))

    jobs = client.get("/api/jobs", params={"company": "stillhere"}).json()
    assert [j["id"] for j in jobs] == ["stillhere-1"]


def test_job_with_no_companies_row_still_visible(client, db_conn):
    """Load-bearing back-compat: the guard means "explicitly deactivated", not
    "registered". A job whose company has NO `companies` row (every row seeded
    by this module, plus any legacy/unregistered company value in prod) must
    stay visible — an `IN (SELECT id FROM companies WHERE enabled)` formulation
    would have silently blanked all of them."""
    cur = db_conn.cursor()
    cur.execute("SELECT count(*) AS c FROM companies")
    assert cur.fetchone()["c"] == 0

    jobs = client.get("/api/jobs", params={"company": "google"}).json()
    assert {j["id"] for j in jobs} == {"google-123", "google-456"}


def test_disabled_company_job_detail_returns_404(client, db_conn):
    """The detail route 404s for a hidden company's job (get_job_by_id returns
    None and routers/jobs.py turns that into a 404)."""
    _insert_company(db_conn, "retired", enabled=False)
    _insert_job(db_conn, _make_job({
        "id": "retired-4", "company": "retired", "source_id": SourceId.GREENHOUSE,
    }))

    resp = client.get(f"/api/jobs/{SourceId.GREENHOUSE}/retired-4")
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# GET /api/jobs/facets — companyCategories
# ---------------------------------------------------------------------------


def test_facets_carry_company_categories_in_file_order(client, db_conn):
    """The seeded categories ride the facets payload as `companyCategories`, in
    the data file's order, with `parentSlug` null and `sortOrder` = index."""
    from api.services.company_categories import (
        load_company_categories,
        seed_company_categories,
    )

    expected = load_company_categories()
    seed_company_categories(db_conn)

    resp = client.get("/api/jobs/facets")
    assert resp.status_code == 200, resp.text
    rows = resp.json()["companyCategories"]
    assert [r["slug"] for r in rows] == [c["slug"] for c in expected]
    assert [r["label"] for r in rows] == [c["label"] for c in expected]
    assert [r["sortOrder"] for r in rows] == list(range(len(expected)))
    assert {r["parentSlug"] for r in rows} == {None}


def test_facets_company_categories_empty_before_the_seed(client):
    """Migrated but not yet seeded: an empty list, not a missing key."""
    body = client.get("/api/jobs/facets").json()
    assert body["companyCategories"] == []


def test_facets_survive_a_missing_company_categories_table(client, db_conn):
    """A process ahead of the migration (or a dropped table) gets [] for this
    key and the rest of the catalog, never a 500."""
    cur = db_conn.cursor()
    cur.execute("ALTER TABLE company_categories RENAME TO company_categories_hidden")
    db_conn.commit()
    try:
        resp = client.get("/api/jobs/facets")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["companyCategories"] == []
        assert "categories" in body and "levels" in body
    finally:
        cur = db_conn.cursor()
        cur.execute("ALTER TABLE company_categories_hidden RENAME TO company_categories")
        db_conn.commit()


# ---------------------------------------------------------------------------
# GET /api/jobs/facets — four lists, one statement
# ---------------------------------------------------------------------------


@pytest.fixture
def seeded_facets(db_conn, seed_taxonomy):
    """All four option tables filled. The subcategories go in out of display
    order, so an answer in insertion order is a wrong one."""
    from api.services.company_categories import seed_company_categories

    cur = db_conn.cursor()
    cur.executemany(
        "INSERT INTO job_subcategories (slug, label, parent_slug, sort_order)"
        " VALUES (%s, %s, %s, %s)",
        [
            ("product_design", "Product & UI Design", "design", 2),
            ("backend", "Backend", "software_engineering", 1),
            ("ai_engineering", "AI Engineering", "software_engineering", 0),
        ],
    )
    db_conn.commit()
    seed_company_categories(db_conn)


def test_facets_send_one_statement(client, db_conn, seeded_facets, monkeypatch):
    """Each statement is a round trip the /jobs filter bar waits for."""
    statements = []

    class RecordingCursor(RealDictCursor):
        def execute(self, query, vars=None):
            statements.append(query)
            return super().execute(query, vars)

    monkeypatch.setattr(db_conn, "cursor_factory", RecordingCursor)

    resp = client.get("/api/jobs/facets")
    assert resp.status_code == 200, resp.text
    assert len(statements) == 1, statements


def test_facets_statement_equals_the_separate_reads(db_conn, seeded_facets, caplog):
    """The normal answer and the fallback's are the same rows in the same order."""
    from api.services.company_categories import list_company_category_facets
    from api.services.enrichment_monitor import _get_facets_separately, get_facets

    facets = get_facets(db_conn)
    # A warning would mean get_facets fell back and this compares it with itself.
    assert "Facets statement failed" not in caplog.text
    assert {name: len(rows) for name, rows in facets.items()} == {
        "categories": 7, "levels": 7, "subcategories": 3, "company_categories": 10,
    }
    assert [r["slug"] for r in facets["subcategories"]] == [
        "ai_engineering", "backend", "product_design",
    ]
    assert facets == {
        **_get_facets_separately(db_conn),
        "company_categories": list_company_category_facets(db_conn),
    }


def test_facets_survive_a_missing_subcategories_table(
    client, db_conn, seeded_facets, caplog
):
    """One missing table fails the whole statement. The answer is still a 200
    with [] for that list and the other three filled, and the log says so."""
    complete = client.get("/api/jobs/facets").json()
    assert len(complete["subcategories"]) == 3
    assert "Facets statement failed" not in caplog.text

    cur = db_conn.cursor()
    cur.execute("ALTER TABLE job_subcategories RENAME TO job_subcategories_hidden")
    db_conn.commit()
    try:
        resp = client.get("/api/jobs/facets")
        assert resp.status_code == 200, resp.text
        assert resp.json() == {**complete, "subcategories": []}
        assert "Facets statement failed" in caplog.text
    finally:
        db_conn.rollback()
        cur = db_conn.cursor()
        cur.execute("ALTER TABLE job_subcategories_hidden RENAME TO job_subcategories")
        db_conn.commit()
