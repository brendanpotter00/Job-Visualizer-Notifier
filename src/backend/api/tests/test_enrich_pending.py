"""Integration tests: the backend Decider task (``tasks/enrich_pending.py``).

Real Postgres (module-scoped ``db_conn``); Decider is the recorded responses in
``fixtures/decider/`` served through ``httpx.MockTransport``, picked per job by
the job title the request carries. Everything is asserted through what the task
leaves in the database (and the HTTP calls it made), not through its internals.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path

import httpx
import pytest

import api.tasks.enrich_pending as ep
from api.config import Settings, settings
from api.services.decider.labels import Rubric
from api.tasks.enrich_pending import enrich_pending

from .conftest import _insert_job, _make_job
from .test_decider_labels import design_response
from .test_internal_enrichment import _enrichment_isolation  # noqa: F401 — autouse
from .test_procrastinate_bootstrap import procrastinate_open  # noqa: F401

FIXTURES = Path(__file__).parent / "fixtures" / "decider"
KEY = "pplx-test-key-never-logged"
# What the task stamps today: the committed rubric's model, version and hash.
PROVENANCE = Rubric.load().provenance

BACKEND = "Senior Backend Engineer"
GENERIC = "Software Engineer"
RESEARCH = "Research Scientist, Pretraining"
SALES = "Senior Account Executive"
DESIGNER = "Product Designer"
_FIXTURE_BY_TITLE = {
    BACKEND: "one_call_backend",
    GENERIC: "one_call_generic",
    RESEARCH: "one_call_research",
    SALES: "one_call_sales",
}
# No recorded response has a design answer yet; see `design_response`.
_SYNTHETIC_BY_TITLE = {DESIGNER: design_response}


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text())


def _response_for(title: str) -> dict:
    if title in _SYNTHETIC_BY_TITLE:
        return _SYNTHETIC_BY_TITLE[title]()
    return _fixture(_FIXTURE_BY_TITLE[title])


class FakeDecider:
    """MockTransport handler. Answers each request by the job title it carries:
    a fixture name, an int status code, or the default recorded fixture."""

    def __init__(self, overrides: dict[str, int] | None = None, *, always: int | None = None):
        self.overrides = overrides or {}
        self.always = always
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        title = json.loads(request.content)["state"]["title"]
        status = self.always if self.always is not None else self.overrides.get(title)
        if status is not None:
            return httpx.Response(status, json={"error": {"message": "nope"}})
        return httpx.Response(200, json=_response_for(title))

    @property
    def bodies(self) -> list[dict]:
        return [json.loads(r.content) for r in self.requests]


@pytest.fixture
def decider(monkeypatch):
    """Key set, Decider mocked, retry backoff instant. Returns the fake."""
    fake = FakeDecider()

    async def no_sleep(_s: float) -> None:
        return None

    monkeypatch.setattr(settings, "perplexity_api_key", KEY)
    monkeypatch.setattr(ep, "_http_client", lambda: httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: fake(req))
    ))
    monkeypatch.setattr(ep, "_backoff_sleep", no_sleep)
    monkeypatch.setattr(ep, "_missing_key_logged", False)
    monkeypatch.setattr(ep, "_running", False)
    monkeypatch.setattr(ep, "_relabel_idle_until", 0.0)
    return fake


def _job(db_conn, job_id: str, title: str, **overrides) -> None:
    row = {
        "id": job_id,
        "title": title,
        "company": "acme",
        "source_id": "greenhouse:acme",
        "status": "OPEN",
        "details": json.dumps({
            "description_html": f"<h2>{title}</h2><p>Build and ship things.</p>"
        }),
    }
    row.update(overrides)
    _insert_job(db_conn, _make_job(row))


def _listing(db_conn, job_id: str) -> dict:
    cur = db_conn.cursor()
    cur.execute(
        "SELECT enrichment_category, enrichment_level, enrichment_status, "
        "enrichment_claimed_at, enrichment_subcategories, enrichment_subcategory_source, "
        "normalization_status FROM job_listings WHERE id = %s",
        (job_id,),
    )
    return cur.fetchone()


def _audit(db_conn, job_id: str) -> dict | None:
    cur = db_conn.cursor()
    cur.execute("SELECT * FROM job_enrichment WHERE job_listing_id = %s", (job_id,))
    return cur.fetchone()


def _ticks(db_conn) -> list[dict]:
    cur = db_conn.cursor()
    cur.execute("SELECT * FROM enrichment_ticks ORDER BY started_at")
    return cur.fetchall()


def _boom_client():
    def handler(_req: httpx.Request) -> httpx.Response:
        raise AssertionError("Decider must not be called")
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


# --- gates ----------------------------------------------------------------------
def test_key_and_batch_defaults(monkeypatch):
    for name in ("ENRICHMENT_BACKEND_BATCH", "PERPLEXITY_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PERPLEXITY_API_KEY", KEY)
    assert KEY not in repr(Settings(_env_file=None))


@pytest.mark.asyncio
async def test_missing_key_claims_nothing_and_logs_once(db_conn, decider, monkeypatch, caplog):
    monkeypatch.setattr(settings, "perplexity_api_key", None)
    monkeypatch.setattr(ep, "_http_client", _boom_client)
    _job(db_conn, "nokey-1", BACKEND)

    with caplog.at_level(logging.ERROR, logger=ep.__name__):
        assert await enrich_pending(timestamp=0) == 0
        assert await enrich_pending(timestamp=60) == 0

    assert _listing(db_conn, "nokey-1")["enrichment_status"] is None
    assert decider.requests == []
    assert _ticks(db_conn) == []
    errors = [r for r in caplog.records if "PERPLEXITY_API_KEY" in r.getMessage()]
    assert len(errors) == 1


# --- the happy path ----------------------------------------------------------------
@pytest.mark.asyncio
async def test_writes_category_level_subcategories_and_leaves_locations_alone(
    db_conn, decider
):
    _job(db_conn, "hp-backend", BACKEND, normalization_status="done")
    _job(db_conn, "hp-generic", GENERIC)
    _job(db_conn, "hp-sales", SALES)
    cur = db_conn.cursor()
    cur.execute(
        "INSERT INTO locations (canonical_name, kind, city, region, country) "
        "VALUES ('Testville, ZZ, US', 'city', 'Testville', 'ZZ', 'US') RETURNING id"
    )
    location_id = cur.fetchone()["id"]
    cur.execute(
        "INSERT INTO job_locations (job_listing_id, normalized_location_id, is_primary) "
        "VALUES ('hp-backend', %s, TRUE)",
        (location_id,),
    )
    db_conn.commit()

    assert await enrich_pending(timestamp=0) == 3

    backend = _listing(db_conn, "hp-backend")
    assert backend["enrichment_category"] == "software_engineering"
    assert backend["enrichment_level"] == "senior"
    assert backend["enrichment_subcategories"] == ["backend"]
    assert backend["enrichment_subcategory_source"] == "classify"
    assert backend["enrichment_status"] == "done"
    assert backend["enrichment_claimed_at"] is None
    # Locations untouched: same row, same status.
    cur.execute(
        "SELECT normalized_location_id FROM job_locations WHERE job_listing_id = 'hp-backend'"
    )
    assert [r["normalized_location_id"] for r in cur.fetchall()] == [location_id]
    assert backend["normalization_status"] == "done"

    generic = _listing(db_conn, "hp-generic")
    assert generic["enrichment_subcategories"] == []  # evaluated, none apply
    assert generic["enrichment_subcategory_source"] == "classify"

    sales = _listing(db_conn, "hp-sales")
    assert sales["enrichment_category"] == "business_ops"
    assert sales["enrichment_subcategories"] == ["sales"]  # non-SWE ships too
    assert sales["enrichment_subcategory_source"] == "classify"

    audit = _audit(db_conn, "hp-backend")
    assert audit["taxonomy_version"] == PROVENANCE
    assert audit["classify_reasoning"].startswith(
        f"decider {Rubric.load().version}: category software_engineering"
    )
    assert audit["clean_description"].startswith("## Senior Backend Engineer")
    assert audit["needs_human"] is False and audit["judged"] is False
    assert audit["subcategory_confidence"] is not None
    cur.execute("SELECT count(*) AS n FROM job_tags")
    assert cur.fetchone()["n"] == 0

    # What Decider was sent: the key in the header only, the cleaned description.
    assert len(decider.requests) == 3
    assert all(r.headers["authorization"] == f"Bearer {KEY}" for r in decider.requests)
    sent = {b["state"]["title"]: b["state"] for b in decider.bodies}
    assert sent[BACKEND]["description"] == audit["clean_description"]
    assert sent[BACKEND]["company"] == "acme"


@pytest.mark.asyncio
async def test_a_designer_is_written_as_design_with_product_design(db_conn, decider):
    """The 7th category through the whole task: Decider says `design` +
    `product_design`, and the row lands with both (the category FK accepts the
    seeded `design` row; the slug passes the writer's per-category check)."""
    _job(db_conn, "pd-1", DESIGNER)
    assert await enrich_pending(timestamp=0) == 1

    row = _listing(db_conn, "pd-1")
    assert row["enrichment_status"] == "done"
    assert row["enrichment_category"] == "design"
    assert row["enrichment_level"] == "mid"
    assert row["enrichment_subcategories"] == ["product_design"]
    assert row["enrichment_subcategory_source"] == "classify"
    audit = _audit(db_conn, "pd-1")
    assert audit["taxonomy_version"] == PROVENANCE
    assert audit["subcategory_confidence"] == pytest.approx(0.85)
    assert audit["classify_reasoning"].startswith(
        f"decider {Rubric.load().version}: category design"
    )
    assert "(shipped" not in audit["classify_reasoning"]
    # The request asked the design question.
    assert "sub__design" in decider.bodies[0]["questions"]
    tick = _ticks(db_conn)[-1]
    assert tick["status"] == "ok" and tick["errors"] == 0


@pytest.mark.asyncio
async def test_a_newly_shipped_swe_slug_is_written(db_conn, decider):
    """ai_research used to be decided and thrown away; it ships now, replacing a
    stale label."""
    _job(
        db_conn, "rs-1", RESEARCH,
        enrichment_subcategories=["backend"], enrichment_subcategory_source="classify",
    )
    assert await enrich_pending(timestamp=0) == 1
    row = _listing(db_conn, "rs-1")
    assert row["enrichment_category"] == "software_engineering"
    assert row["enrichment_status"] == "done"
    assert row["enrichment_subcategories"] == ["ai_research"]
    assert row["enrichment_subcategory_source"] == "classify"
    assert "(shipped" not in _audit(db_conn, "rs-1")["classify_reasoning"]


# --- failures -----------------------------------------------------------------------
@pytest.mark.asyncio
async def test_one_failing_job_does_not_block_the_others(db_conn, decider):
    decider.overrides = {SALES: 400}
    _job(db_conn, "f-bad", SALES)
    _job(db_conn, "f-ok-1", BACKEND)
    _job(db_conn, "f-ok-2", GENERIC)

    assert await enrich_pending(timestamp=0) == 2

    assert _listing(db_conn, "f-ok-1")["enrichment_status"] == "done"
    assert _listing(db_conn, "f-ok-2")["enrichment_status"] == "done"
    bad = _listing(db_conn, "f-bad")
    # Stays claimed; the claim TTL hands it back later.
    assert bad["enrichment_status"] == "claimed" and bad["enrichment_claimed_at"] is not None
    assert _audit(db_conn, "f-bad") is None
    (tick,) = _ticks(db_conn)
    assert tick["status"] == "ok"
    assert (tick["claimed"], tick["sent"], tick["errors"]) == (3, 2, 1)


@pytest.mark.asyncio
async def test_rejected_key_stops_the_run_and_hands_rows_back(db_conn, decider, caplog):
    decider.always = 401
    for i in range(3):
        _job(db_conn, f"auth-{i}", BACKEND)

    with caplog.at_level(logging.DEBUG):
        assert await enrich_pending(timestamp=0) == 0

    assert len(decider.requests) == 1  # stopped at the first 401, no retries
    for i in range(3):
        row = _listing(db_conn, f"auth-{i}")
        assert row["enrichment_status"] is None and row["enrichment_claimed_at"] is None
    errors = [r for r in caplog.records if r.levelno == logging.ERROR and r.name == ep.__name__]
    assert errors and "401" in errors[0].getMessage()
    assert all(KEY not in r.getMessage() for r in caplog.records)
    (tick,) = _ticks(db_conn)
    assert tick["status"] == "error"
    assert (tick["claimed"], tick["sent"]) == (3, 0)
    assert KEY not in (tick["notes"] or "")


@pytest.mark.asyncio
async def test_a_decider_outage_stops_after_five_failures_in_a_row(db_conn, decider):
    decider.always = 503
    for i in range(7):
        _job(db_conn, f"out-{i}", BACKEND)

    assert await enrich_pending(timestamp=0) == 0

    # 5 jobs x (1 try + 4 retries), then the breaker trips.
    assert len(decider.requests) == 25
    statuses = [_listing(db_conn, f"out-{i}")["enrichment_status"] for i in range(7)]
    assert statuses.count("claimed") == 5  # tried and failed: TTL hands them back
    assert statuses.count(None) == 2       # never tried: handed straight back
    (tick,) = _ticks(db_conn)
    assert tick["status"] == "error" and tick["errors"] == 5
    assert "5 jobs failed in a row" in tick["notes"]


@pytest.mark.asyncio
async def test_a_second_run_while_one_is_going_does_nothing(db_conn, decider, monkeypatch):
    """Runs never overlap: a run that starts while another is mid-flight claims
    nothing, calls nothing and records no tick."""
    in_flight = asyncio.Event()
    release = asyncio.Event()

    async def slow(request: httpx.Request) -> httpx.Response:
        in_flight.set()
        await release.wait()
        return decider(request)

    monkeypatch.setattr(ep, "_http_client", lambda: httpx.AsyncClient(
        transport=httpx.MockTransport(slow)
    ))
    _job(db_conn, "ov-1", BACKEND)
    _job(db_conn, "ov-2", GENERIC)

    first = asyncio.create_task(enrich_pending(timestamp=0))
    await asyncio.wait_for(in_flight.wait(), timeout=10)
    assert await enrich_pending(timestamp=60) == 0
    release.set()
    assert await first == 2

    assert len(decider.requests) == 2
    assert len(_ticks(db_conn)) == 1
    # And the guard is released: the next run goes ahead.
    _job(db_conn, "ov-3", SALES)
    assert await enrich_pending(timestamp=120) == 1


@pytest.mark.asyncio
async def test_a_description_the_cleaner_chokes_on_fails_only_that_job(
    db_conn, decider, monkeypatch
):
    real_clean = ep.clean_description

    def choke_on_poison(html):
        if html and "POISON" in html:
            raise RecursionError("pathological markup")
        return real_clean(html)

    monkeypatch.setattr(ep, "clean_description", choke_on_poison)
    _job(db_conn, "pz-bad", SALES, details=json.dumps({"description_html": "<p>POISON</p>"}))
    _job(db_conn, "pz-ok", BACKEND)

    assert await enrich_pending(timestamp=0) == 1

    assert _listing(db_conn, "pz-ok")["enrichment_status"] == "done"
    assert _listing(db_conn, "pz-bad")["enrichment_status"] == "claimed"
    (tick,) = _ticks(db_conn)
    assert tick["status"] == "ok" and tick["errors"] == 1


# --- the tick -----------------------------------------------------------------------
@pytest.mark.asyncio
async def test_records_one_tick_per_run_in_the_metrics_shape(db_conn, decider):
    _job(db_conn, "t-1", BACKEND)
    _job(db_conn, "t-2", GENERIC)

    await enrich_pending(timestamp=0)

    (tick,) = _ticks(db_conn)
    assert tick["status"] == "ok"
    assert (tick["claimed"], tick["cleaned"], tick["classified"], tick["sent"], tick["errors"]) == (
        2, 2, 2, 2, 0,
    )
    assert tick["taxonomy_version"] == PROVENANCE
    assert tick["ended_at"] is not None and tick["duration_s"] is not None
    assert tick["knobs"]["runner"] == "backend"
    assert tick["knobs"]["classify_engine"] == "decider"
    # The stage names the admin page's TickCharts stacks.
    assert [s["stage"] for s in tick["stage_timings"]] == ["pull", "clean", "classify", "write_back"]
    assert {s["stage"]: s["items"] for s in tick["stage_timings"]}["write_back"] == 2
    assert "4411 input tokens" in tick["notes"]  # 2215 + 2196 from the fixtures


@pytest.mark.asyncio
async def test_an_idle_run_still_records_a_tick(db_conn, decider):
    assert await enrich_pending(timestamp=0) == 0
    assert decider.requests == []
    (tick,) = _ticks(db_conn)
    assert tick["status"] == "ok" and tick["claimed"] == 0


# --- rows another run holds ---------------------------------------------------------
@pytest.mark.asyncio
async def test_rows_claimed_by_another_run_are_never_labelled(db_conn, decider):
    _job(db_conn, "share-1", BACKEND, enrichment_status="claimed")
    _job(db_conn, "share-2", GENERIC, enrichment_status="claimed")
    cur = db_conn.cursor()
    cur.execute("UPDATE job_listings SET enrichment_claimed_at = now() "
                "WHERE id IN ('share-1', 'share-2')")
    db_conn.commit()

    assert await enrich_pending(timestamp=0) == 0
    assert decider.requests == []
    assert _listing(db_conn, "share-1")["enrichment_status"] == "claimed"


# --- the relabel tier ---------------------------------------------------------------
OLD_STAMP = "v7+deadbeef"


# Rubric r3's stamp: a stale Decider rubric the tier relabels.
R3_STAMP = "pplx-decider-v1.3+r3.051c3afe4f"


def _old_label(db_conn, job_id: str, title: str, *, stamp: str | None = OLD_STAMP,
               human: bool = False, tags: tuple[str, ...] = ("python",),
               reasoning: str = "old model", **overrides):
    """An OPEN job a retired model labelled: 'done', old facets, old stamp."""
    fields = {
        "enrichment_status": "done",
        "enrichment_category": "data_scientist",
        "enrichment_level": "entry",
    }
    fields.update(overrides)
    _job(db_conn, job_id, title, **fields)
    cur = db_conn.cursor()
    cur.execute(
        "INSERT INTO job_enrichment (source_id, job_listing_id, taxonomy_version, "
        "classify_reasoning, human_corrected_at) VALUES ('greenhouse:acme', %s, %s, "
        "%s, CASE WHEN %s THEN now() END)",
        (job_id, stamp, reasoning, human),
    )
    for tag in tags:
        cur.execute(
            "INSERT INTO job_tags (source_id, job_listing_id, tag) "
            "VALUES ('greenhouse:acme', %s, %s)",
            (job_id, tag),
        )
    db_conn.commit()


def _tags(db_conn, job_id: str) -> set[str]:
    cur = db_conn.cursor()
    cur.execute("SELECT tag FROM job_tags WHERE job_listing_id = %s", (job_id,))
    return {r["tag"] for r in cur.fetchall()}


@pytest.mark.asyncio
async def test_relabels_an_old_model_row_and_keeps_its_tags(db_conn, decider):
    _old_label(db_conn, "old-1", SALES, tags=("salesforce", "crm"))

    assert await enrich_pending(timestamp=0) == 1

    row = _listing(db_conn, "old-1")
    assert row["enrichment_category"] == "business_ops"   # fresh category + level
    assert row["enrichment_level"] == "senior"
    assert row["enrichment_subcategories"] == ["sales"]
    assert row["enrichment_status"] == "done"
    assert row["enrichment_claimed_at"] is None            # the lease is cleared
    assert _audit(db_conn, "old-1")["taxonomy_version"] == PROVENANCE
    # The Decider sends no tags, so the old model's keyword tags survive.
    assert _tags(db_conn, "old-1") == {"salesforce", "crm"}
    (tick,) = _ticks(db_conn)
    assert (tick["claimed"], tick["sent"]) == (1, 1)
    assert tick["knobs"]["relabel_claimed"] == 1
    assert tick["knobs"]["relabel_written"] == 1
    assert "1 relabels of stale labels claimed, 1 written" in tick["notes"]


@pytest.mark.asyncio
async def test_new_jobs_go_first_and_relabels_only_use_spare_room(
    db_conn, decider, monkeypatch
):
    monkeypatch.setattr(settings, "enrichment_backend_batch", 3)
    _job(db_conn, "new-1", BACKEND)
    _job(db_conn, "new-2", GENERIC)
    # Same tier (title) for both old rows, so recency decides: newest first.
    _old_label(db_conn, "old-new", SALES, first_seen_at="2025-03-01T00:00:00Z")
    _old_label(db_conn, "old-old", SALES, first_seen_at="2025-01-01T00:00:00Z")

    assert await enrich_pending(timestamp=0) == 3

    assert _listing(db_conn, "new-1")["enrichment_status"] == "done"
    assert _listing(db_conn, "new-2")["enrichment_status"] == "done"
    assert _audit(db_conn, "old-new")["taxonomy_version"] == PROVENANCE
    assert _audit(db_conn, "old-old")["taxonomy_version"] == OLD_STAMP  # no room left
    (tick,) = _ticks(db_conn)
    assert tick["claimed"] == 3 and tick["knobs"]["relabel_claimed"] == 1
    assert tick["knobs"]["batch_limit"] == 3

    # A full batch of new jobs leaves no room at all.
    for i in range(3):
        _job(db_conn, f"new-more-{i}", GENERIC)
    assert await enrich_pending(timestamp=60) == 3
    assert _audit(db_conn, "old-old")["taxonomy_version"] == OLD_STAMP
    assert _ticks(db_conn)[-1]["knobs"]["relabel_claimed"] == 0


def test_a_leased_row_keeps_its_labels_visible(db_conn, client):
    """THE LEASE IS INVISIBLE TO READERS: status stays 'done', the old labels
    stay on the row and every read path keeps serving them until the new label
    lands."""
    _old_label(db_conn, "lease-1", SALES, enrichment_category="business_ops",
               enrichment_level="mid", enrichment_subcategories=["recruiting"],
               enrichment_subcategory_source="classify")

    rows = ep._claim_sync(10)
    assert [(r["id"], r["relabel"]) for r in rows] == [("lease-1", True)]

    row = _listing(db_conn, "lease-1")
    assert row["enrichment_status"] == "done"
    assert row["enrichment_claimed_at"] is not None
    assert (row["enrichment_category"], row["enrichment_level"]) == ("business_ops", "mid")
    assert row["enrichment_subcategories"] == ["recruiting"]
    body = client.get(
        "/api/jobs/search", params={"category": "business_ops", "subcategory": "recruiting"}
    ).json()
    (job,) = body["jobs"]
    assert (job["id"], job["category"], job["subcategories"]) == (
        "lease-1", "business_ops", ["recruiting"],
    )
    assert client.get("/api/jobs/greenhouse:acme/lease-1").json()["enrichmentStatus"] == "done"

    # Leased: the next claim inside the TTL does not hand it out again.
    assert ep._claim_sync(10) == []


@pytest.mark.asyncio
async def test_a_failed_relabel_keeps_the_old_labels_and_its_lease_expires(
    db_conn, decider, monkeypatch
):
    decider.overrides = {SALES: 400}
    _old_label(db_conn, "fail-1", SALES)

    assert await enrich_pending(timestamp=0) == 0
    row = _listing(db_conn, "fail-1")
    assert row["enrichment_status"] == "done"
    assert row["enrichment_category"] == "data_scientist"  # old label kept
    assert row["enrichment_claimed_at"] is not None
    assert _audit(db_conn, "fail-1")["taxonomy_version"] == OLD_STAMP

    # Inside the TTL: not retried.
    assert await enrich_pending(timestamp=60) == 0
    assert len(decider.requests) == 1

    # Past the TTL: eligible again, same as the ordinary claim. (The empty run
    # above also started the hourly re-check; skip past it.)
    monkeypatch.setattr(ep, "_relabel_idle_until", 0.0)
    cur = db_conn.cursor()
    cur.execute(
        "UPDATE job_listings SET enrichment_claimed_at = now() - make_interval(mins => %s) "
        "WHERE id = 'fail-1'",
        (settings.enrichment_claim_ttl_minutes + 1,),
    )
    db_conn.commit()
    decider.overrides = {}
    assert await enrich_pending(timestamp=120) == 1
    assert _listing(db_conn, "fail-1")["enrichment_category"] == "business_ops"


@pytest.mark.asyncio
async def test_a_rejected_key_hands_relabel_rows_back_still_done(db_conn, decider):
    decider.always = 401
    _old_label(db_conn, "auth-old", SALES)

    assert await enrich_pending(timestamp=0) == 0

    row = _listing(db_conn, "auth-old")
    assert row["enrichment_status"] == "done"
    assert row["enrichment_claimed_at"] is None  # lease dropped, not parked
    assert row["enrichment_category"] == "data_scientist"


@pytest.mark.asyncio
async def test_human_decider_closed_and_unfinished_rows_are_never_relabelled(
    db_conn, decider
):
    _old_label(db_conn, "skip-human", SALES, human=True)
    _old_label(db_conn, "skip-human-subs", SALES, enrichment_subcategories=["sales"],
               enrichment_subcategory_source="human")
    _old_label(db_conn, "skip-decider", SALES, stamp=PROVENANCE)
    _old_label(db_conn, "skip-closed", SALES, status="CLOSED")
    _old_label(db_conn, "skip-needs-human", SALES, enrichment_status="needs_human")
    _old_label(db_conn, "take-null-stamp", SALES, stamp=None)

    assert await enrich_pending(timestamp=0) == 1

    assert _audit(db_conn, "take-null-stamp")["taxonomy_version"] == PROVENANCE
    for job_id in ("skip-human", "skip-human-subs", "skip-closed", "skip-needs-human"):
        assert _audit(db_conn, job_id)["taxonomy_version"] == OLD_STAMP, job_id
        assert _listing(db_conn, job_id)["enrichment_claimed_at"] is None, job_id
    assert len(decider.requests) == 1


def _r3_label(db_conn, job_id: str, title: str = SALES, **overrides):
    """An OPEN job rubric r3 labelled (Business Ops, sales)."""
    fields = {
        "stamp": R3_STAMP,
        "enrichment_category": "business_ops",
        "enrichment_level": "mid",
        "enrichment_subcategories": ["sales"],
        "enrichment_subcategory_source": "classify",
        "reasoning": "decider r3: category business_ops 0.95; level mid 0.40; "
                     "subcategories sales 0.90",
    }
    fields.update(overrides)
    _old_label(db_conn, job_id, title, **fields)


def _r3_finance_accounting(db_conn, job_id: str, title: str = SALES, **overrides):
    """An r3 job the 0b546c556b05 migration cleared: NULL subcategories, and a
    Decider line that still names finance_accounting."""
    _r3_label(
        db_conn, job_id, title,
        enrichment_subcategories=None, enrichment_subcategory_source=None,
        reasoning="decider r3: category business_ops 0.95; level senior 0.40; "
                  "subcategories finance_accounting 0.80",
        **overrides,
    )


def _r3_still_finance_accounting(db_conn, job_id: str, title: str = SALES, **overrides):
    """An r3 job the OLD container labelled after the new container's migration
    ran: it still holds finance_accounting, which the shipped list no longer has."""
    _r3_label(
        db_conn, job_id, title,
        enrichment_subcategories=["finance_accounting"],
        reasoning="decider r3: category business_ops 0.95; level senior 0.40; "
                  "subcategories finance_accounting 0.80",
        **overrides,
    )


@pytest.mark.asyncio
async def test_relabels_an_r3_row_with_the_current_rubric(db_conn, decider):
    _r3_label(db_conn, "r3-1")

    assert await enrich_pending(timestamp=0) == 1

    assert _audit(db_conn, "r3-1")["taxonomy_version"] == PROVENANCE
    assert _listing(db_conn, "r3-1")["enrichment_claimed_at"] is None
    (tick,) = _ticks(db_conn)
    assert tick["knobs"]["relabel_claimed"] == 1


def test_only_listed_rubrics_are_stale_and_the_current_one_never_is():
    """A rubric edit must not start a paid relabel of every job by itself, and a
    listed prefix that matched the current stamp would relabel forever."""
    from api.services.enrichment_claim import RELABEL_STALE_DECIDER_PREFIXES

    assert not PROVENANCE.startswith(RELABEL_STALE_DECIDER_PREFIXES)
    assert R3_STAMP.startswith(RELABEL_STALE_DECIDER_PREFIXES)


def test_relabel_patterns_are_literal():
    """`_` is a LIKE wildcard and every slug has one."""
    from api.services.enrichment_claim import _like_literal

    assert _like_literal("finance_accounting") == "finance\\_accounting"
    assert _like_literal("a%b\\c") == "a\\%b\\\\c"


@pytest.mark.asyncio
async def test_unlisted_and_current_decider_rows_are_never_relabelled(db_conn, decider):
    _r3_label(db_conn, "skip-current", stamp=PROVENANCE)
    _r3_label(db_conn, "skip-unlisted", stamp="pplx-decider-v1.3+r2.0123456789")
    _r3_label(db_conn, "skip-other-model", stamp="pplx-decider-v1.4+r3.0123456789")
    # r30 is not r3: the listed prefix ends at the dot.
    _r3_label(db_conn, "skip-lookalike", stamp="pplx-decider-v1.3+r30.0123456789")
    _r3_label(db_conn, "skip-human", human=True)
    _r3_label(db_conn, "skip-human-subs", enrichment_subcategory_source="human")
    _r3_label(db_conn, "skip-closed", status="CLOSED")

    assert await enrich_pending(timestamp=0) == 0
    assert decider.requests == []
    for job_id in ("skip-current", "skip-unlisted", "skip-other-model", "skip-lookalike",
                   "skip-human", "skip-human-subs", "skip-closed"):
        assert _listing(db_conn, job_id)["enrichment_claimed_at"] is None, job_id


def test_cleared_finance_accounting_rows_go_first_then_retired_models_then_r3(db_conn):
    """Within each group: the claim's title tiers, then newest first."""
    _r3_label(db_conn, "r3-new", first_seen_at="2025-06-01T00:00:00Z")
    _r3_label(db_conn, "r3-intern", "Finance Intern", first_seen_at="2025-01-01T00:00:00Z")
    _old_label(db_conn, "old-new", SALES, first_seen_at="2025-05-01T00:00:00Z")
    _old_label(db_conn, "old-old", SALES, first_seen_at="2025-02-01T00:00:00Z")
    _r3_finance_accounting(db_conn, "fa-old", first_seen_at="2024-01-01T00:00:00Z")
    _r3_finance_accounting(db_conn, "fa-new", first_seen_at="2024-06-01T00:00:00Z")
    # Written by the old container after the migration: oldest of all, still first.
    _r3_still_finance_accounting(db_conn, "fa-late", first_seen_at="2023-01-01T00:00:00Z")
    # Names finance_accounting as an unshipped second, but kept its array: an
    # ordinary r3 row.
    _r3_label(db_conn, "r3-mention", first_seen_at="2025-03-01T00:00:00Z",
              reasoning="decider r3: category business_ops 0.95; level mid 0.40; "
                        "subcategories sales 0.90, finance_accounting 0.10")

    order = [row["id"] for _ in range(8) for row in ep._claim_sync(1)]
    assert order == [
        "fa-new", "fa-old", "fa-late",
        "old-new", "old-old",
        "r3-intern", "r3-new", "r3-mention",
    ]
    assert ep._claim_sync(1) == []  # all leased


@pytest.mark.asyncio
async def test_a_finance_accounting_label_written_after_the_migration_is_replaced_first(
    db_conn, decider, monkeypatch
):
    """Deploy race: the old container keeps labelling with r3 until cutover.
    Its finance_accounting rows go ahead of every retired-model and r3 row."""
    monkeypatch.setattr(settings, "enrichment_backend_batch", 1)
    _old_label(db_conn, "old-newer", SALES, first_seen_at="2025-06-01T00:00:00Z")
    _r3_label(db_conn, "r3-newer", first_seen_at="2025-06-01T00:00:00Z")
    _r3_still_finance_accounting(db_conn, "fa-late", first_seen_at="2023-01-01T00:00:00Z")

    assert await enrich_pending(timestamp=0) == 1

    row = _listing(db_conn, "fa-late")
    assert row["enrichment_subcategories"] == ["sales"]
    assert _audit(db_conn, "fa-late")["taxonomy_version"] == PROVENANCE
    for job_id in ("old-newer", "r3-newer"):
        assert _listing(db_conn, job_id)["enrichment_claimed_at"] is None, job_id


@pytest.mark.asyncio
async def test_the_tier_stops_when_none_are_left_and_rechecks_later(
    db_conn, decider, monkeypatch
):
    """No flag: an empty tier claims nothing, and is not asked again for an
    hour. A deploy (a fresh process) asks again at once."""
    assert await enrich_pending(timestamp=0) == 0
    assert ep._relabel_idle_until > 0

    _old_label(db_conn, "late-old", SALES)  # e.g. a job reopened with old labels
    assert await enrich_pending(timestamp=60) == 0
    assert _audit(db_conn, "late-old")["taxonomy_version"] == OLD_STAMP
    assert decider.requests == []

    monkeypatch.setattr(ep, "_relabel_idle_until", 0.0)  # the hour is up
    assert await enrich_pending(timestamp=120) == 1
    assert _audit(db_conn, "late-old")["taxonomy_version"] == PROVENANCE


# --- registration -------------------------------------------------------------------
def test_registered_every_minute_on_the_bulk_lane_one_run_at_a_time():
    import api.tasks  # noqa: F401 — side-effect imports register every task
    from api.main import _BULK_QUEUES, _INTERACTIVE_QUEUES
    from api.tasks.procrastinate_app import ENRICHMENT_QUEUE, procrastinate_app

    entries = {
        entry.task.name: entry
        for entry in procrastinate_app.periodic_registry.periodic_tasks.values()
    }
    entry = entries["enrich_pending"]
    assert entry.cron == "* * * * *"
    assert entry.task.queue == ENRICHMENT_QUEUE
    # queueing_lock only: a 'doing' job stranded by a killed worker must not be
    # able to block every later run, which Procrastinate's `lock` would do.
    assert entry.task.queueing_lock == "enrich_pending"
    assert entry.task.lock is None
    # Ahead of the half-hour rush of board fetches (all priority 0), behind the
    # heartbeat that proves the worker is alive.
    assert entry.task.priority == 1
    assert entry.task.priority < entries["worker_heartbeat"].task.priority
    assert ENRICHMENT_QUEUE in _BULK_QUEUES
    assert ENRICHMENT_QUEUE not in _INTERACTIVE_QUEUES


@pytest.mark.asyncio
async def test_the_every_minute_run_is_stored_with_the_priority(procrastinate_open):  # noqa: F811
    """The worker orders by the priority in the stored row, and production only
    queues this task through the library's periodic deferrer. The library's
    version is not pinned, so check the row it writes."""
    from procrastinate.periodic import PeriodicDeferrer

    from api.tasks.procrastinate_app import procrastinate_app

    registry = procrastinate_app.periodic_registry
    entry = registry.periodic_tasks[("enrich_pending", "enrich_pending")]
    # The queue's tables are shared with other test files: drop a waiting run one
    # of them may have left, which would hold the queueing lock.
    clear = "DELETE FROM procrastinate_jobs WHERE task_name = 'enrich_pending'"
    await procrastinate_app.connector.execute_query_async(clear)
    await PeriodicDeferrer(registry).defer_jobs([(entry, time.time_ns())])
    try:
        rows = await procrastinate_app.connector.execute_query_all_async(
            "SELECT priority FROM procrastinate_jobs WHERE task_name = 'enrich_pending'"
        )
        assert [row["priority"] for row in rows] == [1]
    finally:
        await procrastinate_app.connector.execute_query_async(clear)
