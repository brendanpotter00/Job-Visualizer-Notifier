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
from pathlib import Path

import httpx
import pytest

import api.tasks.enrich_pending as ep
from api.config import Settings, settings
from api.services.decider.labels import Rubric
from api.tasks.enrich_pending import enrich_pending

from .conftest import _insert_job, _make_job
from .test_internal_enrichment import _enrichment_isolation  # noqa: F401 — autouse
from .test_internal_enrichment import enrichment_client  # noqa: F401 — fixture

FIXTURES = Path(__file__).parent / "fixtures" / "decider"
KEY = "pplx-test-key-never-logged"
PROVENANCE = Rubric.load().provenance

BACKEND = "Senior Backend Engineer"
GENERIC = "Software Engineer"
RESEARCH = "Research Scientist, Pretraining"
SALES = "Senior Account Executive"
_FIXTURE_BY_TITLE = {
    BACKEND: "one_call_backend",
    GENERIC: "one_call_generic",
    RESEARCH: "one_call_research",
    SALES: "one_call_sales",
}


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text())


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
        return httpx.Response(200, json=_fixture(_FIXTURE_BY_TITLE[title]))

    @property
    def bodies(self) -> list[dict]:
        return [json.loads(r.content) for r in self.requests]


@pytest.fixture
def decider(monkeypatch):
    """Flag ON, key set, Decider mocked, retry backoff instant. Returns the fake."""
    fake = FakeDecider()

    async def no_sleep(_s: float) -> None:
        return None

    monkeypatch.setattr(settings, "enrichment_backend_decider", True)
    monkeypatch.setattr(settings, "perplexity_api_key", KEY)
    monkeypatch.setattr(ep, "_http_client", lambda: httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: fake(req))
    ))
    monkeypatch.setattr(ep, "_backoff_sleep", no_sleep)
    monkeypatch.setattr(ep, "_missing_key_logged", False)
    monkeypatch.setattr(ep, "_running", False)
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
def test_flag_and_key_defaults_are_off(monkeypatch):
    for name in ("ENRICHMENT_BACKEND_DECIDER", "ENRICHMENT_BACKEND_BATCH", "PERPLEXITY_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    fresh = Settings(_env_file=None)
    assert fresh.enrichment_backend_decider is False
    assert fresh.enrichment_backend_batch == 200
    assert fresh.perplexity_api_key is None
    monkeypatch.setenv("PERPLEXITY_API_KEY", KEY)
    assert KEY not in repr(Settings(_env_file=None))


@pytest.mark.asyncio
async def test_flag_off_claims_nothing_and_writes_nothing(db_conn, monkeypatch):
    monkeypatch.setattr(settings, "perplexity_api_key", KEY)
    monkeypatch.setattr(ep, "_http_client", _boom_client)
    _job(db_conn, "off-1", BACKEND)

    assert await enrich_pending(timestamp=0) == 0

    assert _listing(db_conn, "off-1")["enrichment_status"] is None
    assert _audit(db_conn, "off-1") is None
    assert _ticks(db_conn) == []


@pytest.mark.asyncio
async def test_flag_ignores_the_laptop_switch(db_conn, decider, monkeypatch):
    """ENRICHMENT_USE_EXTERNAL is the laptop's /pending switch; the cutover turns it
    OFF while turning this ON, so the task must run with it off."""
    monkeypatch.setattr(settings, "enrichment_use_external", False)
    _job(db_conn, "sw-1", BACKEND)
    assert await enrich_pending(timestamp=0) == 1
    assert _listing(db_conn, "sw-1")["enrichment_status"] == "done"


@pytest.mark.asyncio
async def test_missing_key_claims_nothing_and_logs_once(db_conn, decider, monkeypatch, caplog):
    monkeypatch.setattr(settings, "perplexity_api_key", None)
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
    assert sales["enrichment_subcategories"] is None

    audit = _audit(db_conn, "hp-backend")
    assert audit["taxonomy_version"] == PROVENANCE
    assert audit["classify_reasoning"].startswith("decider r3: category software_engineering")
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
async def test_unshipped_slug_leaves_subcategories_null(db_conn, decider):
    """ai_research is in the rubric but not the shipped taxonomy: the column is
    written NULL (not evaluated under the shipped list), replacing a stale label."""
    _job(
        db_conn, "rs-1", RESEARCH,
        enrichment_subcategories=["backend"], enrichment_subcategory_source="classify",
    )
    assert await enrich_pending(timestamp=0) == 1
    row = _listing(db_conn, "rs-1")
    assert row["enrichment_category"] == "software_engineering"
    assert row["enrichment_status"] == "done"
    assert row["enrichment_subcategories"] is None
    assert row["enrichment_subcategory_source"] is None
    assert "ai_research" in _audit(db_conn, "rs-1")["classify_reasoning"]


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


# --- sharing the claim with /pending -------------------------------------------------
@pytest.mark.asyncio
async def test_rows_claimed_by_pending_are_never_handed_to_the_task(
    db_conn, decider, enrichment_client, monkeypatch
):
    monkeypatch.setattr(settings, "enrichment_use_external", True)
    _job(db_conn, "share-1", BACKEND)
    _job(db_conn, "share-2", GENERIC)

    resp = enrichment_client.get("/api/internal/enrichment/pending?limit=10")
    assert {j["job_id"] for j in resp.json()["jobs"]} == {"share-1", "share-2"}

    assert await enrich_pending(timestamp=0) == 0
    assert decider.requests == []
    assert _listing(db_conn, "share-1")["enrichment_status"] == "claimed"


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
    assert ENRICHMENT_QUEUE in _BULK_QUEUES
    assert ENRICHMENT_QUEUE not in _INTERACTIVE_QUEUES
