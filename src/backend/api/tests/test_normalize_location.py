"""Integration tests for the normalize_location task (Unit 5). Real Postgres via
db_conn; LLM mocked. Invoke by awaiting the coroutine directly. db_conn.rollback()
after each run to observe the task connection's committed writes (cross-session).
"""

from __future__ import annotations

import json
import uuid

import anthropic
import httpx
import psycopg2
import pytest
from psycopg2 import sql

from procrastinate import JobContext
from procrastinate.jobs import Job
from procrastinate.testing import InMemoryConnector

from api.config import settings
from api.services.llm_client import (
    CanonicalLocation,
    LocationLLMError,
    MissingAnthropicKeyError,
    normalize_location_via_llm,
)
from api.services.location_normalization import normalize_string
from api.tasks.normalize_location import (
    _RETRY_MAX_ATTEMPTS,
    CONFIDENCE_FLOOR,
    normalize_location,
    tagging_priority,
)
from api.tasks.procrastinate_app import procrastinate_app

pytestmark = pytest.mark.asyncio

_LOCATIONS = sql.Identifier("locations")
_LOCATION_ALIASES = sql.Identifier("location_aliases")
_ALIAS_LOCATIONS = sql.Identifier("alias_locations")
_JOB_LOCATIONS = sql.Identifier("job_locations")
_JOB_LISTINGS = sql.Identifier("job_listings")
_SOURCE_ID = "google_scraper"


@pytest.fixture(autouse=True)
def _clean(db_conn):
    cur = db_conn.cursor()
    cur.execute(sql.SQL("TRUNCATE {}, {}, {}, {}, {} CASCADE").format(
        _JOB_LOCATIONS, _ALIAS_LOCATIONS, _LOCATION_ALIASES, _LOCATIONS, _JOB_LISTINGS))
    db_conn.commit()


def _insert_job(db_conn, *, location, job_id=None):
    jid = job_id or f"job-{uuid.uuid4().hex[:8]}"
    cur = db_conn.cursor()
    cur.execute(
        sql.SQL("INSERT INTO {} (id, title, company, location, url, source_id, "
                "created_at, first_seen_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)").format(_JOB_LISTINGS),
        (jid, "Software Engineer", "acme", location, "https://example.com/jobs/1", _SOURCE_ID,
         "2025-01-10T10:00:00Z", "2025-01-10T10:00:00Z"),
    )
    db_conn.commit()
    return jid


def _status(db_conn, job_id):
    cur = db_conn.cursor()
    cur.execute(sql.SQL("SELECT normalization_status AS s FROM {} WHERE id = %s").format(_JOB_LISTINGS), (job_id,))
    row = cur.fetchone()
    return (row["s"] if isinstance(row, dict) else row[0]) if row else None


def _job_locations(db_conn, job_id):
    cur = db_conn.cursor()
    cur.execute(sql.SQL("SELECT normalized_location_id AS lid, is_primary FROM {} "
                        "WHERE job_listing_id = %s ORDER BY is_primary DESC, normalized_location_id").format(_JOB_LOCATIONS), (job_id,))
    return [dict(r) for r in cur.fetchall()]


def _count(db_conn, ident, where_sql="", params=()):
    cur = db_conn.cursor()
    q = sql.SQL("SELECT COUNT(*) AS n FROM {}").format(ident)
    if where_sql:
        q = q + sql.SQL(" WHERE " + where_sql)
    cur.execute(q, params)
    row = cur.fetchone()
    return int(row["n"] if isinstance(row, dict) else row[0])


def _location_row(db_conn, loc_id):
    """Read the persisted canonical columns of one `locations` row."""
    cur = db_conn.cursor()
    cur.execute(sql.SQL("SELECT canonical_name, kind, city, region, country, remote_scope "
                        "FROM {} WHERE id = %s").format(_LOCATIONS), (loc_id,))
    return dict(cur.fetchone())


def _patch_llm(monkeypatch, *, return_value=None, side_effect=None):
    from unittest.mock import AsyncMock
    mock = AsyncMock()
    if side_effect is not None:
        mock.side_effect = side_effect
    else:
        mock.return_value = return_value
    monkeypatch.setattr("api.tasks.normalize_location.normalize_location_via_llm", mock)
    return mock


def _loc(canonical, kind, city=None, region=None, country=None, remote_scope=None, confidence=0.95):
    return CanonicalLocation(canonical_name=canonical, kind=kind, city=city, region=region,
                             country=country, remote_scope=remote_scope, confidence=confidence)


async def test_single_location_miss_writes_everything(db_conn, monkeypatch):
    jid = _insert_job(db_conn, location="sf")
    llm = _patch_llm(monkeypatch, return_value=[_loc("San Francisco, CA, US", "city", "San Francisco", "CA", "US", confidence=0.97)])
    await normalize_location(job_id=jid)
    db_conn.rollback()
    assert _status(db_conn, jid) == "done"
    assert llm.await_count == 1
    jl = _job_locations(db_conn, jid)
    assert len(jl) == 1 and jl[0]["is_primary"] is True
    assert _count(db_conn, _LOCATIONS) == 1
    assert _count(db_conn, _LOCATION_ALIASES, "raw_text = %s", (normalize_string("sf"),)) == 1
    assert _count(db_conn, _ALIAS_LOCATIONS) == 1


async def test_tier1_cache_hit_does_not_call_llm(db_conn, monkeypatch):
    key = normalize_string("San Francisco")
    cur = db_conn.cursor()
    cur.execute(sql.SQL("INSERT INTO {} (canonical_name, kind, city, region, country, remote_scope) "
                        "VALUES (%s,%s,%s,%s,%s,%s) RETURNING id").format(_LOCATIONS),
                ("San Francisco, CA, US", "city", "San Francisco", "CA", "US", None))
    r = cur.fetchone(); loc_id = r["id"] if isinstance(r, dict) else r[0]
    cur.execute(sql.SQL("INSERT INTO {} (raw_text, source, confidence) VALUES (%s,'llm',%s)").format(_LOCATION_ALIASES), (key, 0.97))
    cur.execute(sql.SQL("INSERT INTO {} (raw_text, normalized_location_id, position) VALUES (%s,%s,0)").format(_ALIAS_LOCATIONS), (key, loc_id))
    db_conn.commit()
    jid = _insert_job(db_conn, location="San Francisco")
    llm = _patch_llm(monkeypatch, return_value=[])
    await normalize_location(job_id=jid)
    db_conn.rollback()
    assert llm.await_count == 0
    assert _status(db_conn, jid) == "done"
    jl = _job_locations(db_conn, jid)
    assert len(jl) == 1 and jl[0]["lid"] == loc_id and jl[0]["is_primary"] is True
    assert _count(db_conn, _LOCATION_ALIASES) == 1


async def test_within_call_duplicate_spec_deduped_contiguous_positions(db_conn, monkeypatch):
    """Two LLM specs that resolve to the SAME locations.id in one call collapse
    to a single position — exercising persist_llm_result's within-call dedup loop.

    The LLM returns [A, A', B] where A and A' differ only in display label but
    share the canonical key (kind/city/region/country/remote_scope), so both map
    to one locations row. The dedup loop yields location_ids [A, B] → positions
    [0, 1]. WITHOUT the loop, the second A is skipped by the
    `ON CONFLICT (raw_text, normalized_location_id) DO NOTHING` but B keeps its
    enumerate index 2, leaving a NON-contiguous [0, 2] — which this asserts against.
    """
    jid = _insert_job(db_conn, location="Sunnyvale, CA; Sunnyvale, California; Kirkland, WA")
    _patch_llm(monkeypatch, return_value=[
        _loc("Sunnyvale, CA, US", "city", "Sunnyvale", "CA", "US", confidence=0.96),
        _loc("Sunnyvale, California, United States", "city", "Sunnyvale", "CA", "US", confidence=0.96),
        _loc("Kirkland, WA, US", "city", "Kirkland", "WA", "US", confidence=0.96)])
    await normalize_location(job_id=jid)
    db_conn.rollback()
    assert _status(db_conn, jid) == "done"
    # A + A' collapse to ONE locations row; B is the second -> 2 distinct rows.
    assert _count(db_conn, _LOCATIONS) == 2
    # The duplicate must NOT claim its own alias position: exactly two rows at
    # contiguous positions [0, 1] (not [0, 2]).
    assert _count(db_conn, _ALIAS_LOCATIONS) == 2
    cur = db_conn.cursor()
    cur.execute(sql.SQL("SELECT position FROM {} ORDER BY position").format(_ALIAS_LOCATIONS))
    assert [(r["position"] if isinstance(r, dict) else r[0]) for r in cur.fetchall()] == [0, 1]
    # job_locations: one link per distinct id, exactly one primary.
    jl = _job_locations(db_conn, jid)
    assert len(jl) == 2 and len([r for r in jl if r["is_primary"]]) == 1


async def test_null_location_marks_failed_no_llm(db_conn, monkeypatch):
    jid = _insert_job(db_conn, location=None)
    llm = _patch_llm(monkeypatch, return_value=[])
    await normalize_location(job_id=jid)
    db_conn.rollback()
    assert _status(db_conn, jid) == "failed"
    assert llm.await_count == 0
    assert _job_locations(db_conn, jid) == []


async def test_empty_whitespace_location_marks_failed_no_llm(db_conn, monkeypatch):
    jid = _insert_job(db_conn, location="   ")
    llm = _patch_llm(monkeypatch, return_value=[])
    await normalize_location(job_id=jid)
    db_conn.rollback()
    assert _status(db_conn, jid) == "failed"
    assert llm.await_count == 0


async def test_missing_api_key_leaves_null_no_raise(db_conn, monkeypatch):
    jid = _insert_job(db_conn, location="sf")
    _patch_llm(monkeypatch, side_effect=MissingAnthropicKeyError("no key"))
    await normalize_location(job_id=jid)  # must NOT raise
    db_conn.rollback()
    assert _status(db_conn, jid) is None
    assert _count(db_conn, _LOCATIONS) == 0
    assert _count(db_conn, _LOCATION_ALIASES) == 0


def _ctx(attempts: int) -> JobContext:
    """A worker-style JobContext whose job has run ``attempts`` prior times."""
    return JobContext(job=Job(
        queue="normalize", lock=None, queueing_lock=None,
        task_name="normalize_location", attempts=attempts,
    ))


async def test_llm_error_propagates_and_status_stays_null(db_conn, monkeypatch):
    """Non-final attempts: LocationLLMError propagates (Procrastinate retries) and
    the row stays NULL so a retry / the safety-net can still pick it up."""
    jid = _insert_job(db_conn, location="sf")
    _patch_llm(monkeypatch, side_effect=LocationLLMError("unparseable"))
    with pytest.raises(LocationLLMError):
        await normalize_location(_ctx(attempts=0), job_id=jid)
    db_conn.rollback()
    assert _status(db_conn, jid) is None
    assert _count(db_conn, _LOCATIONS) == 0


async def test_llm_error_final_attempt_marks_failed(db_conn, monkeypatch):
    """FINAL attempt of a permanent parse failure must mark the row 'failed'.

    Without this, the terminal queue failure frees the queueing_lock while the
    row stays NULL, so scan_unnormalized re-defers the same job every tick
    forever — an unbounded LLM-spend loop for any string the model can never
    parse. 'failed' is terminal: the safety-net's WHERE normalization_status
    IS NULL no longer selects the row.
    """
    jid = _insert_job(db_conn, location="sf")
    _patch_llm(monkeypatch, side_effect=LocationLLMError("permanently unparseable"))
    with pytest.raises(LocationLLMError):
        await normalize_location(_ctx(attempts=_RETRY_MAX_ATTEMPTS), job_id=jid)
    db_conn.rollback()
    assert _status(db_conn, jid) == "failed"
    assert _count(db_conn, _LOCATIONS) == 0
    assert _job_locations(db_conn, jid) == []


async def test_llm_error_without_context_stays_null(db_conn, monkeypatch):
    """Direct invocation with no JobContext (attempts unknown) must behave like a
    non-final attempt: propagate and leave the row NULL."""
    jid = _insert_job(db_conn, location="sf")
    _patch_llm(monkeypatch, side_effect=LocationLLMError("unparseable"))
    with pytest.raises(LocationLLMError):
        await normalize_location(job_id=jid)
    db_conn.rollback()
    assert _status(db_conn, jid) is None


# --- a refused request is not re-run -----------------------------------------

_CREDIT_MESSAGE = (
    "Your credit balance is too low to access the Anthropic API. "
    "Please go to Plans & Billing to upgrade or purchase credits."
)


def _api_error(status, error_type):
    """An HTTP error in the shape Anthropic documents. Always with the credit
    message, so a test passes only if the status decides, not the text."""
    return httpx.Response(status, json={
        "type": "error", "error": {"type": error_type, "message": _CREDIT_MESSAGE},
        "request_id": "req_test",
    })


def _api_answer(location):
    text = json.dumps({"locations": [location]})
    return httpx.Response(200, json={
        "id": "msg_test", "type": "message", "role": "assistant", "model": "test",
        "content": [{"type": "text", "text": text}],
        "stop_reason": "end_turn", "stop_sequence": None,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    })


def _patch_anthropic_http(monkeypatch, handler):
    """Run the real Anthropic client over a fake network, so the exceptions are
    the ones the SDK really raises."""
    real_client = anthropic.AsyncAnthropic
    monkeypatch.setattr(settings, "anthropic_api_key", "test-key")
    monkeypatch.setattr(
        "api.services.llm_client.AsyncAnthropic",
        lambda **kwargs: real_client(
            **kwargs, http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler))),
    )


def _will_retry(exc):
    """What the worker asks the task after its first run raised ``exc``."""
    job = _ctx(attempts=0).job
    return normalize_location.get_retry_exception(exception=exc, job=job) is not None


@pytest.mark.parametrize("status, error_type, retried", [
    (400, "invalid_request_error", False),
    (401, "authentication_error", False),
    (402, "billing_error", False),
    (403, "permission_error", False),
    (404, "not_found_error", False),
    (408, "timeout_error", True),
    (409, "conflict_error", True),
    (429, "rate_limit_error", True),
    (500, "api_error", True),
    (529, "overloaded_error", True),
])
async def test_only_a_refused_request_is_not_retried(monkeypatch, status, error_type, retried):
    _patch_anthropic_http(monkeypatch, lambda request: _api_error(status, error_type))
    with pytest.raises(anthropic.APIStatusError) as raised:
        await normalize_location_via_llm("sf")
    assert raised.value.status_code == status
    assert _will_retry(raised.value) is retried


@pytest.mark.parametrize("network_error, sdk_error", [
    (httpx.ReadTimeout, anthropic.APITimeoutError),
    (httpx.ConnectError, anthropic.APIConnectionError),
])
async def test_network_errors_are_still_retried(monkeypatch, network_error, sdk_error):
    def handler(request):
        raise network_error("boom", request=request)

    _patch_anthropic_http(monkeypatch, handler)
    with pytest.raises(sdk_error) as raised:
        await normalize_location_via_llm("sf")
    assert _will_retry(raised.value)


@pytest.mark.parametrize("exc", [
    LocationLLMError("unparseable"), psycopg2.OperationalError("connection lost"),
])
async def test_errors_from_elsewhere_are_still_retried(exc):
    assert _will_retry(exc)


@pytest.mark.parametrize("new_jobs, priority", [(1, 1), (50, 1), (51, 0)])
async def test_only_a_small_boards_tagging_goes_ahead_of_waiting_boards(new_jobs, priority):
    assert tagging_priority(new_jobs) == priority


async def test_tagging_queued_without_a_priority_stays_behind_the_boards():
    """The scan and the admin button name no priority, and neither would a new
    caller. A backlog they queue must not go ahead of the boards."""
    assert normalize_location.priority == 0


async def test_a_retry_goes_back_behind_the_waiting_boards(db_conn, monkeypatch):
    """Through a worker. While Anthropic hangs, a retry that kept priority 1 would
    take a slot ahead of the waiting boards every time."""
    jid = _insert_job(db_conn, location="sf")
    _patch_anthropic_http(monkeypatch, lambda request: _api_error(500, "api_error"))
    monkeypatch.setattr(procrastinate_app.periodic_registry, "periodic_tasks", {})
    queue = InMemoryConnector()
    with procrastinate_app.replace_connector(queue):
        queued = await normalize_location.configure(priority=1).defer_async(job_id=jid)
        await procrastinate_app.run_worker_async(
            queues=["normalize"], wait=False, install_signal_handlers=False)
    row = queue.jobs[queued]
    assert (row["status"], row["attempts"], row["priority"]) == ("todo", 1, 0)


async def test_refused_job_fails_after_one_call_and_recovers_when_requeued(db_conn, monkeypatch):
    """Through a worker: no credits, then credits. The row stays NULL in between,
    which is what lets scan_unnormalized queue it again.

    The queue is in memory because Procrastinate's tables live in ``public``,
    where a job left behind would run in another module's worker.
    """
    jid = _insert_job(db_conn, location="sf")
    calls = []

    def respond_with(response):
        def handler(request):
            calls.append(request)
            return response
        _patch_anthropic_http(monkeypatch, handler)

    # No cron: it would queue scan_unnormalized next to the job under test.
    monkeypatch.setattr(procrastinate_app.periodic_registry, "periodic_tasks", {})
    queue = InMemoryConnector()

    async def queue_and_run():
        queued = await normalize_location.configure(
            queueing_lock=f"normalize:{jid}").defer_async(job_id=jid)
        await procrastinate_app.run_worker_async(
            queues=["normalize"], wait=False, install_signal_handlers=False)
        db_conn.rollback()
        return queue.jobs[queued]["status"]

    with procrastinate_app.replace_connector(queue):
        respond_with(_api_error(400, "invalid_request_error"))
        assert await queue_and_run() == "failed"
        assert len(calls) == 1
        assert _status(db_conn, jid) is None

        respond_with(_api_answer({
            "canonical_name": "San Francisco, CA, US", "kind": "city", "city": "San Francisco",
            "region": "CA", "country": "US", "remote_scope": None, "confidence": 0.97}))
        assert await queue_and_run() == "succeeded"
        assert len(calls) == 2
        assert _status(db_conn, jid) == "done"


async def test_low_confidence_marks_failed_no_writes(db_conn, monkeypatch):
    jid = _insert_job(db_conn, location="someplace ambiguous")
    below = max(CONFIDENCE_FLOOR - 0.1, 0.0)
    _patch_llm(monkeypatch, return_value=[_loc("Guess City, ZZ, US", "city", "Guess City", "ZZ", "US", confidence=below)])
    await normalize_location(job_id=jid)
    db_conn.rollback()
    assert _status(db_conn, jid) == "failed"
    assert _count(db_conn, _LOCATIONS) == 0
    assert _count(db_conn, _LOCATION_ALIASES) == 0
    assert _job_locations(db_conn, jid) == []


async def test_idempotent_double_run_no_duplicates(db_conn, monkeypatch):
    jid = _insert_job(db_conn, location="sf")
    _patch_llm(monkeypatch, return_value=[_loc("San Francisco, CA, US", "city", "San Francisco", "CA", "US", confidence=0.97)])
    await normalize_location(job_id=jid)
    db_conn.rollback()
    # Reset to NULL and re-run to exercise ON CONFLICT DO NOTHING convergence (not just the done short-circuit).
    cur = db_conn.cursor()
    cur.execute(sql.SQL("UPDATE {} SET normalization_status = NULL WHERE id = %s").format(_JOB_LISTINGS), (jid,))
    db_conn.commit()
    await normalize_location(job_id=jid)
    db_conn.rollback()
    assert _status(db_conn, jid) == "done"
    assert _count(db_conn, _LOCATIONS) == 1
    assert len(_job_locations(db_conn, jid)) == 1
    assert _count(db_conn, _LOCATION_ALIASES) == 1
    assert _count(db_conn, _ALIAS_LOCATIONS) == 1


async def test_job_vanished_returns_without_error(db_conn, monkeypatch):
    llm = _patch_llm(monkeypatch, return_value=[])
    await normalize_location(job_id="does-not-exist")
    assert llm.await_count == 0


async def test_renormalization_replaces_links(db_conn, monkeypatch):
    """Re-running with a DIFFERENT result must REPLACE job_locations (drives FIX-1).

    Without the DELETE-before-INSERT, the job would stay linked to BOTH A and B
    (and could carry two is_primary=true rows). We force a Tier-1 MISS on both
    runs by using a distinct raw location each time (different cache key), so the
    Tier-2 writer path runs both times.
    """
    jid = _insert_job(db_conn, location="city-a-raw")
    _patch_llm(monkeypatch, return_value=[_loc("Alpha City, AA, US", "city", "Alpha City", "AA", "US", confidence=0.97)])
    await normalize_location(job_id=jid)
    db_conn.rollback()
    jl = _job_locations(db_conn, jid)
    assert len(jl) == 1
    a_id = jl[0]["lid"]
    assert jl[0]["is_primary"] is True

    # Reset status to NULL and change BOTH the raw location (fresh cache key ->
    # Tier-1 miss) and the LLM result to a DIFFERENT location B.
    cur = db_conn.cursor()
    cur.execute(sql.SQL("UPDATE {} SET normalization_status = NULL, location = %s WHERE id = %s").format(_JOB_LISTINGS),
                ("city-b-raw", jid))
    db_conn.commit()
    _patch_llm(monkeypatch, return_value=[_loc("Beta City, BB, US", "city", "Beta City", "BB", "US", confidence=0.97)])
    await normalize_location(job_id=jid)
    db_conn.rollback()

    assert _status(db_conn, jid) == "done"
    jl2 = _job_locations(db_conn, jid)
    # Old A link is gone; only B remains; exactly one is_primary=true.
    assert len(jl2) == 1
    b_id = jl2[0]["lid"]
    assert b_id != a_id
    assert jl2[0]["is_primary"] is True
    assert len([r for r in jl2 if r["is_primary"]]) == 1


async def test_remote_existing_row_dedup_via_is_not_distinct_from(db_conn, monkeypatch):
    """Pre-seeded REMOTE location (NULL city/region/country) must dedup on re-use.

    Exercises persist_llm_result's ON CONFLICT DO NOTHING -> IS NOT DISTINCT FROM
    fallback against the NULL-bearing canonical columns (uq_locations_canonical is
    NULLS NOT DISTINCT). No duplicate locations row may be created.
    """
    cur = db_conn.cursor()
    cur.execute(sql.SQL("INSERT INTO {} (canonical_name, kind, city, region, country, remote_scope) "
                        "VALUES (%s,%s,%s,%s,%s,%s) RETURNING id").format(_LOCATIONS),
                ("Remote (US)", "remote", None, None, None, "us"))
    r = cur.fetchone()
    pre_id = r["id"] if isinstance(r, dict) else r[0]
    db_conn.commit()
    assert _count(db_conn, _LOCATIONS) == 1

    jid = _insert_job(db_conn, location="Remote - United States")
    _patch_llm(monkeypatch, return_value=[
        _loc("Remote (US)", "remote", city=None, region=None, country=None, remote_scope="us", confidence=0.95)])
    await normalize_location(job_id=jid)
    db_conn.rollback()

    assert _status(db_conn, jid) == "done"
    # No duplicate locations row: the existing remote row was reused.
    assert _count(db_conn, _LOCATIONS) == 1
    jl = _job_locations(db_conn, jid)
    assert len(jl) == 1 and jl[0]["lid"] == pre_id and jl[0]["is_primary"] is True


async def test_llm_noncanonical_codes_are_canonicalized_before_upsert(db_conn, monkeypatch):
    """REGRESSION GUARD for persist_llm_result's `c = canonicalize(loc)` wiring.

    The LLM may emit a non-canonical spec — full country name ("Germany"), a
    non-US region the codebase intentionally drops, and a label built from those
    raw parts. The persisted `locations` row MUST carry the canonical codes
    (country='DE', region=None for non-US) and a RECOMPUTED city label
    ("Berlin, DE"), NOT the raw values. Every other test in this file feeds
    already-canonical specs (country='US', USPS region codes) — fixed points of
    canonicalize — so removing the canonicalize() call would leave them all
    green. This non-canonical input fails the moment that call is reverted.
    """
    jid = _insert_job(db_conn, location="Berlin office")
    _patch_llm(monkeypatch, return_value=[
        _loc("Berlin, Berlin, Germany", "city", "Berlin", "Berlin", "Germany", confidence=0.96)])
    await normalize_location(job_id=jid)
    db_conn.rollback()

    assert _status(db_conn, jid) == "done"
    jl = _job_locations(db_conn, jid)
    assert len(jl) == 1
    row = _location_row(db_conn, jl[0]["lid"])
    # country canonicalized Germany -> DE; non-US region dropped to NULL; city
    # label recomputed deterministically from the canonical parts.
    assert row["country"] == "DE"
    assert row["region"] is None
    assert row["canonical_name"] == "Berlin, DE"
    # The raw, non-canonical values must NOT survive to the DB.
    assert row["country"] != "Germany"
    assert row["canonical_name"] != "Berlin, Berlin, Germany"


# --- tx2 advisory lock: first writer wins, losers adopt ----------------------

def _alias_children(db_conn, raw_text):
    cur = db_conn.cursor()
    cur.execute(
        sql.SQL("SELECT normalized_location_id AS lid FROM {} WHERE raw_text = %s "
                "ORDER BY position").format(_ALIAS_LOCATIONS),
        (raw_text,),
    )
    return [int(r["lid"]) for r in cur.fetchall()]


async def test_concurrent_winner_mapping_is_adopted_not_unioned(db_conn, monkeypatch):
    """Another worker populates the alias while our Haiku call is in flight.

    tx1 missed Tier-1, so this task called the LLM. By the time it reaches tx2 a
    concurrent worker has already cached a (different) mapping for the same key.
    The advisory lock serializes the write and the re-check makes the loser ADOPT
    the winner's mapping -- so both jobs end up with identical tags, and the
    cache still holds exactly one answer.

    Without the re-check the loser would overwrite the winner (churn); under the
    pre-2026-09 append-only writer it would have unioned (the actual prod bug).
    """
    jid = _insert_job(db_conn, location="Remote")
    key = normalize_string("Remote")

    winner_id = None

    def _other_worker_wins(*_args, **_kwargs):
        # Runs between tx1 and tx2, i.e. exactly the race window.
        nonlocal winner_id
        cur = db_conn.cursor()
        cur.execute(
            sql.SQL("INSERT INTO {} (canonical_name, kind, country, remote_scope) "
                    "VALUES ('Remote (US)', 'remote', 'US', 'us') RETURNING id").format(_LOCATIONS)
        )
        row = cur.fetchone()
        winner_id = int(row["id"] if isinstance(row, dict) else row[0])
        cur.execute(
            sql.SQL("INSERT INTO {} (raw_text, source, confidence) VALUES (%s, 'llm', 0.9)")
            .format(_LOCATION_ALIASES), (key,))
        cur.execute(
            sql.SQL("INSERT INTO {} (raw_text, normalized_location_id, position) "
                    "VALUES (%s, %s, 0)").format(_ALIAS_LOCATIONS), (key, winner_id))
        db_conn.commit()
        # Our own Haiku answer differs from the winner's.
        return [_loc("Remote (Global)", "remote", remote_scope="global", confidence=0.95)]

    _patch_llm(monkeypatch, side_effect=_other_worker_wins)
    await normalize_location(job_id=jid)
    db_conn.rollback()

    assert _status(db_conn, jid) == "done"
    # The alias still holds ONE mapping -- the winner's.
    assert _alias_children(db_conn, key) == [winner_id]
    # And this job was tagged with the winner's location, not its own LLM answer.
    assert [r["lid"] for r in _job_locations(db_conn, jid)] == [winner_id]
