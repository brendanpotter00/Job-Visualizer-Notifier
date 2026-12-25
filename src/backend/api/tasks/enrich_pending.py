"""Procrastinate periodic task: label pending jobs with Perplexity Decider.

This is the only job labeller (the laptop enricher it replaced is gone). It
runs whenever ``PERPLEXITY_API_KEY`` is set. Every minute, one run at a time:

    claim (services/enrichment_claim.py) + COMMIT, close the connection
      -> new jobs first; any SPARE room in the batch leases OPEN jobs that still
         carry stale labels: a retired model's, or an old Decider rubric's listed
         in ``RELABEL_STALE_DECIDER_PREFIXES`` (the relabel tier,
         ``claim_relabel_batch``)
      -> per job: clean the description, ONE Decider call (no DB connection open)
      -> write each result with apply_result(), one SAVEPOINT per row, in chunks
      -> record ONE tick with record_tick() (the table /admin/enrichment charts)

CONNECTION DISCIPLINE (Decision #3, as in ``normalize_location``): no DB
connection is ever held across a Decider await. Every DB step opens its own
short-lived connection inside ``asyncio.to_thread`` and closes it.

Failures:
  * One job fails (its Decider call, or cleaning its description) -> that row
    stays 'claimed' and the claim TTL (``ENRICHMENT_CLAIM_TTL_MINUTES``) hands it
    back later. The batch carries on.
  * 401/403 -> the key is bad. Stop the run at once, log an ERROR, and hand the
    rows not yet labelled straight back — they did nothing wrong, and parking
    them for the TTL would walk the whole backlog into 'claimed' within hours.
  * ``_MAX_CONSECUTIVE_FAILURES`` failed jobs in a row (Perplexity is down) or
    the run's time budget -> stop early; rows never attempted are handed back.
  * ``PERPLEXITY_API_KEY`` unset -> log once per process, claim nothing.

A relabel row keeps ``enrichment_status='done'`` and its labels the whole time;
only ``enrichment_claimed_at`` leases it. A failed one keeps its old labels and
its lease expires after the same TTL. When the tier comes back empty it is not
asked again for ``_RELABEL_IDLE_RECHECK_S``, so a finished backlog costs one
cheap query an hour instead of one a minute.

The rubric's quality is measured by the golden-set eval in
``api/eval/decider_eval.py`` (human-run; the ``decider-review`` skill).
"""

from __future__ import annotations

import asyncio
import functools
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import httpx

from scripts.shared import database as db

from ..config import settings
from ..models import EnrichmentMetricsBody, EnrichmentResultItem
from ..services.decider.clean import clean_description
from ..services.decider.labels import (
    PRICE_PER_M_INPUT,
    DeciderAuthError,
    DeciderClient,
    DeciderError,
    Rubric,
    build_state,
    enrichment_result,
    label_job,
)
from ..services.enrichment_claim import (
    claim_batch,
    claim_relabel_batch,
    reclaim_expired_claims,
)
from ..services.enrichment_monitor import record_tick
from ..services.enrichment_writer import apply_result
from .procrastinate_app import ENRICHMENT_QUEUE, procrastinate_app

logger = logging.getLogger(__name__)

ENRICH_CRON = "* * * * *"
# NO OVERLAP, in two parts:
#   * queueing_lock — at most one run WAITING in the queue;
#   * ``_running`` below — at most one run EXECUTING in this process (the backend
#     runs one worker process, so this is every run).
# Deliberately NOT Procrastinate's task-level ``lock``. Nothing in this app
# recovers a stalled job: a worker killed mid-run (every Railway deploy that lands
# during the ~90s a run takes) leaves its job in 'doing' forever — prod has dozens
# of those — and a 'doing' job holding ``lock`` blocks every later job with that
# lock. One unlucky deploy would silently stop labelling for good. A stalled
# 'doing' job does not block ``queueing_lock``, which only counts 'todo' jobs.
_QUEUEING_LOCK = "enrich_pending"
_STATEMENT_TIMEOUT_MS = 60_000
_HTTP_TIMEOUT_S = 30.0
# A run normally takes ~90s (200 jobs x ~0.45s). The budget bounds how long one
# run can hold a bulk-lane slot when Decider is slow; the rest is handed back.
_RUN_BUDGET_S = 300.0
_MAX_CONSECUTIVE_FAILURES = 5
# Results are written every this-many labels, so a run killed mid-way (a deploy)
# loses at most one chunk of paid calls.
_WRITE_CHUNK = 50
_NOTES_MAX = 2000
# Per-stage timing keys recorded on each enrichment_ticks row.
_STAGES = ("pull", "clean", "classify", "write_back")

# Once the relabel tier finds nothing to lease (the stale-label backlog is done),
# skip its query for this long. Its scan reads every OPEN 'done' row, so asking
# every minute forever would cost a scan a minute for nothing. A job reopened
# with stale labels waits at most this long. Per process: a deploy asks again at
# once.
_RELABEL_IDLE_RECHECK_S = 3600.0
_relabel_idle_until = 0.0

_missing_key_logged = False
# True while a run is executing in this process. Checked and set with no await in
# between, so two runs on the same event loop can never both pass the check.
_running = False


def _http_client() -> httpx.AsyncClient:
    """The Decider HTTP client. A seam: tests swap in a MockTransport."""
    return httpx.AsyncClient(timeout=_HTTP_TIMEOUT_S)


# The retry backoff sleep. A seam: tests swap in a no-op.
_backoff_sleep = asyncio.sleep


@functools.cache
def _rubric() -> Rubric:
    return Rubric.load()


@dataclass
class _Run:
    """Counters for one run — becomes the tick row."""

    tick_uuid: str
    started_at: datetime
    limit: int
    status: str = "ok"
    stop_reason: str | None = None
    claimed: int = 0
    # Of `claimed`/`sent`: how many were relabels of stale-label rows.
    relabel_claimed: int = 0
    relabel_written: int = 0
    cleaned: int = 0
    classified: int = 0
    sent: int = 0
    errors: int = 0
    nulled_facets: int = 0
    released: int = 0
    input_tokens: int = 0
    retries: int = 0
    stage_ms: dict[str, float] = field(default_factory=lambda: dict.fromkeys(_STAGES, 0.0))
    stage_items: dict[str, int] = field(default_factory=lambda: dict.fromkeys(_STAGES, 0))


def _ms_since(start: float) -> float:
    return (time.monotonic() - start) * 1000.0


# priority=1 (above the default 0 of every board fetch, level with a small
# board's location tagging, below the heartbeat's 9): the worker picks jobs
# `ORDER BY priority DESC, id ASC`, and every half hour the fan-outs queue about
# 280 fetches at once. Without this, the next labelling run waits behind all of
# them (it started in minute 5 to 7), while the jobs those fetches store have no
# category or level and so match neither filter. It cannot starve the fetches:
# one run waits and one works (NO OVERLAP above), so labelling fills at most one
# of the bulk lane's slots, as it did before.
@procrastinate_app.periodic(cron=ENRICH_CRON, periodic_id="enrich_pending")
@procrastinate_app.task(
    queue=ENRICHMENT_QUEUE,
    name="enrich_pending",
    queueing_lock=_QUEUEING_LOCK,
    priority=1,
)
async def enrich_pending(timestamp: int) -> int:
    """Label up to ``ENRICHMENT_BACKEND_BATCH`` pending jobs. Returns rows written."""
    global _running
    api_key = settings.perplexity_api_key
    if not api_key:
        _log_missing_key_once()
        return 0
    if _running:
        logger.info("enrich_pending tick %d: the previous run is still going; skipping", timestamp)
        return 0
    _running = True
    try:
        rubric = _rubric()
        async with _http_client() as http:
            decider = DeciderClient(api_key, client=http, sleep=_backoff_sleep)
            return await _run_batch(decider, rubric, settings.enrichment_backend_batch)
    finally:
        _running = False


def _log_missing_key_once() -> None:
    global _missing_key_logged
    if _missing_key_logged:
        return
    _missing_key_logged = True
    logger.error(
        "enrich_pending: PERPLEXITY_API_KEY is unset; claiming nothing until it is "
        "set (logged once per process)"
    )


async def _run_batch(decider: DeciderClient, rubric: Rubric, limit: int) -> int:
    run = _Run(tick_uuid=str(uuid.uuid4()), started_at=datetime.now(timezone.utc), limit=limit)
    try:
        await _label_and_write(run, decider, rubric)
    except Exception as exc:
        run.status = "error"
        run.stop_reason = f"run crashed: {type(exc).__name__}"
        run.retries = decider.retries
        await _record_tick(run, rubric)
        raise
    run.retries = decider.retries
    await _record_tick(run, rubric)
    if run.claimed:
        logger.info("enrich_pending: %s", _notes(run, rubric))
    return run.sent


async def _label_and_write(run: _Run, decider: DeciderClient, rubric: Rubric) -> None:
    global _relabel_idle_until
    t0 = time.monotonic()
    relabel = t0 >= _relabel_idle_until
    rows = await asyncio.to_thread(_claim_sync, run.limit, relabel)
    run.stage_ms["pull"] = _ms_since(t0)
    run.claimed = run.stage_items["pull"] = len(rows)
    run.relabel_claimed = sum(1 for r in rows if r["relabel"])
    if relabel and len(rows) < run.limit and run.relabel_claimed == 0:
        # There was room and nothing stale to relabel: the backlog is done.
        _relabel_idle_until = t0 + _RELABEL_IDLE_RECHECK_S
    deadline = t0 + _RUN_BUDGET_S

    pending: list[dict[str, Any]] = []
    untried: list[dict[str, Any]] = []
    consecutive_failures = 0
    for i, row in enumerate(rows):
        if time.monotonic() > deadline:
            run.stop_reason = f"time budget ({_RUN_BUDGET_S:.0f}s) reached"
            untried = rows[i:]
            break

        t = time.monotonic()
        try:
            clean = await asyncio.to_thread(clean_description, row["description_html"])
            run.stage_ms["clean"] += _ms_since(t)
            run.cleaned += 1
            state = build_state(
                title=row["title"], company=row["company"], location=row["location"],
                clean_description=clean,
            )
            t = time.monotonic()
            label = await label_job(decider, state, rubric)
        except DeciderAuthError as exc:
            run.stage_ms["classify"] += _ms_since(t)
            run.status = "error"
            run.stop_reason = str(exc)
            untried = rows[i:]
            logger.error(
                "enrich_pending: %s; stopping this run and handing %d unlabelled "
                "row(s) back. Check PERPLEXITY_API_KEY.", exc, len(untried),
            )
            break
        except Exception as exc:  # noqa: BLE001 — one bad job must not stop the batch
            # A DeciderError is the expected case. Anything else (a description
            # the cleaner chokes on, a bug) is caught too, so one poison row
            # cannot crash every run that claims it; it gets a traceback.
            run.errors += 1
            consecutive_failures += 1
            logger.warning(
                "enrich_pending: labelling failed for (source_id=%s, id=%s); the row "
                "stays claimed until the claim TTL: %s",
                row["source_id"], row["id"], exc,
                exc_info=not isinstance(exc, DeciderError),
            )
            if consecutive_failures >= _MAX_CONSECUTIVE_FAILURES:
                run.status = "error"
                run.stop_reason = f"{consecutive_failures} jobs failed in a row"
                untried = rows[i + 1:]
                logger.error(
                    "enrich_pending: %s; stopping this run and handing %d untried "
                    "row(s) back", run.stop_reason, len(untried),
                )
                break
            continue
        run.stage_ms["classify"] += _ms_since(t)
        consecutive_failures = 0
        run.classified += 1
        run.input_tokens += label.input_tokens
        result = enrichment_result(
            job_listing_id=row["id"], source_id=row["source_id"],
            clean_description=clean, label=label, rubric=rubric,
        )
        result["_relabel"] = row["relabel"]
        pending.append(result)
        if len(pending) >= _WRITE_CHUNK:
            await _write(run, pending)
            pending = []
    run.stage_items["clean"] = run.cleaned
    run.stage_items["classify"] = run.classified

    if pending:
        await _write(run, pending)
    if untried:
        await _release(run, untried)


async def _write(run: _Run, results: list[dict[str, Any]]) -> None:
    t = time.monotonic()
    written, failed, nulled, relabelled = await asyncio.to_thread(_write_sync, results)
    run.stage_ms["write_back"] += _ms_since(t)
    run.stage_items["write_back"] += written
    run.sent += written
    run.relabel_written += relabelled
    run.errors += failed
    run.nulled_facets += nulled


async def _release(run: _Run, rows: list[dict[str, Any]]) -> None:
    """Best-effort: a failure here only means the TTL reclaims them instead."""
    try:
        run.released = await asyncio.to_thread(_release_sync, rows)
    except Exception:
        logger.error(
            "enrich_pending: could not hand %d row(s) back; the claim TTL will",
            len(rows), exc_info=True,
        )


# ---- DB steps (sync, each on its own short-lived connection) ----------------
def _connect(application_name: str) -> Any:
    return db.get_connection(
        settings.database_url,
        application_name=application_name,
        statement_timeout_ms=_STATEMENT_TIMEOUT_MS,
    )


def _claim_sync(limit: int, relabel: bool = True) -> list[dict[str, Any]]:
    """Reclaim expired claims, claim a batch of new jobs, lease stale-label rows
    into whatever room is left (when ``relabel``), COMMIT, close. Each row comes
    back with ``relabel`` saying which tier it came from."""
    conn = _connect("task_enrich_pending_claim")
    try:
        cur = conn.cursor()
        try:
            reclaim_expired_claims(cur, limit)
            rows = [dict(r, relabel=False) for r in claim_batch(cur, limit)]
            if relabel and len(rows) < limit:
                rows += [
                    dict(r, relabel=True)
                    for r in claim_relabel_batch(cur, limit - len(rows))
                ]
            conn.commit()
        finally:
            cur.close()
        return rows
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _write_sync(results: list[dict[str, Any]]) -> tuple[int, int, int, int]:
    """Write each result through apply_result(), one SAVEPOINT per row.
    Returns (written, failed, nulled, relabelled) — the last is how many of
    `written` were relabels."""
    written = failed = nulled = relabelled = 0
    conn = _connect("task_enrich_pending_write")
    try:
        cur = conn.cursor()
        try:
            for raw in results:
                is_relabel = bool(raw.get("_relabel"))
                raw = {k: v for k, v in raw.items() if k != "_relabel"}
                try:
                    cur.execute("SAVEPOINT enr_row")
                    item = EnrichmentResultItem.model_validate(raw)
                    payload = item.model_dump()
                    # model_dump() flattens "key absent" and "key null"; an
                    # unset key means "leave it alone", so pop it. Decider
                    # always sets `subcategories` and never sends `tags`.
                    for key in ("subcategories", "tags"):
                        if key not in item.model_fields_set:
                            payload.pop(key, None)
                    warnings = apply_result(
                        conn, payload,
                        require_judge_pass=settings.enrichment_require_judge_pass,
                    )
                    cur.execute("RELEASE SAVEPOINT enr_row")
                    written += 1
                    relabelled += is_relabel
                    if any(w.startswith(("invalid category", "invalid level")) for w in warnings):
                        nulled += 1
                    if warnings:
                        logger.info(
                            "enrich_pending: (source_id=%s, id=%s) written with "
                            "warnings: %s", raw["source_id"], raw["job_listing_id"], warnings,
                        )
                except Exception as exc:  # noqa: BLE001 — one bad row must not fail the batch
                    cur.execute("ROLLBACK TO SAVEPOINT enr_row")
                    failed += 1
                    logger.warning(
                        "enrich_pending: write failed for (source_id=%s, id=%s); the "
                        "row stays claimed until the claim TTL: %s",
                        raw.get("source_id"), raw.get("job_listing_id"), exc,
                        exc_info=True,
                    )
            conn.commit()
        finally:
            cur.close()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return written, failed, nulled, relabelled


def _release_sync(rows: list[dict[str, Any]]) -> int:
    """Hand claimed-but-unlabelled rows straight back: a new job to the queue
    (status NULL), a relabel row by dropping its lease (it stays 'done')."""
    new = tuple((r["source_id"], r["id"]) for r in rows if not r.get("relabel"))
    old = tuple((r["source_id"], r["id"]) for r in rows if r.get("relabel"))
    conn = _connect("task_enrich_pending_release")
    try:
        cur = conn.cursor()
        try:
            released = 0
            if new:
                cur.execute(
                    "UPDATE job_listings SET enrichment_status = NULL, "
                    "enrichment_claimed_at = NULL "
                    "WHERE (source_id, id) IN %s AND enrichment_status = 'claimed'",
                    (new,),
                )
                released += int(cur.rowcount)
            if old:
                cur.execute(
                    "UPDATE job_listings SET enrichment_claimed_at = NULL "
                    "WHERE (source_id, id) IN %s AND enrichment_status = 'done'",
                    (old,),
                )
                released += int(cur.rowcount)
            conn.commit()
        finally:
            cur.close()
        return released
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ---- the tick ----------------------------------------------------------------
def _notes(run: _Run, rubric: Rubric) -> str:
    cost = run.input_tokens * PRICE_PER_M_INPUT.get(rubric.model, 0.02) / 1_000_000
    text = (
        f"backend decider {rubric.version}: {run.claimed} claimed, {run.sent} written, "
        f"{run.errors} failed, {run.released} handed back"
    )
    if run.relabel_claimed:
        text += (
            f" ({run.relabel_claimed} relabels of stale labels claimed, "
            f"{run.relabel_written} written)"
        )
    text += (
        "; "
        f"{run.input_tokens} input tokens (~${cost:.4f})"
    )
    if run.stop_reason:
        text += f"; stopped early: {run.stop_reason}"
    return text[:_NOTES_MAX]


def _tick_payload(run: _Run, rubric: Rubric) -> dict[str, Any]:
    """The tick row, validated through ``EnrichmentMetricsBody``."""
    ended_at = datetime.now(timezone.utc)
    body = EnrichmentMetricsBody.model_validate({
        "tick_uuid": run.tick_uuid,
        "started_at": run.started_at,
        "ended_at": ended_at,
        "status": run.status,
        "notes": _notes(run, rubric),
        "counters": {
            "claimed": run.claimed,
            "cleaned": run.cleaned,
            "classified": run.classified,
            "judged": 0,
            "corrected": 0,
            "needs_human": 0,
            "sent": run.sent,
            "errors": run.errors,
            "nulled_facets": run.nulled_facets,
        },
        "duration_s": round((ended_at - run.started_at).total_seconds(), 3),
        "taxonomy_version": rubric.provenance,
        "knobs": {
            "runner": "backend",
            "classify_engine": "decider",
            "decider_model": rubric.model,
            "rubric": f"{rubric.version}.{rubric.content_hash()}",
            "batch_limit": run.limit,
            "judge_enabled": False,
            # The relabel tier's share of `claimed` / `sent`.
            "relabel_claimed": run.relabel_claimed,
            "relabel_written": run.relabel_written,
        },
        "stage_timings": [
            {
                "stage": stage,
                "ms": round(run.stage_ms[stage], 1),
                "items": run.stage_items[stage],
                "retries": run.retries if stage == "classify" else 0,
            }
            for stage in _STAGES
        ],
        "heartbeat_age_s": None,
        "drift_suspected": False,
    })
    return body.model_dump()


def _record_tick_sync(payload: dict[str, Any]) -> None:
    conn = _connect("task_enrich_pending_tick")
    try:
        record_tick(conn, payload)  # owns commit/rollback
    finally:
        conn.close()


async def _record_tick(run: _Run, rubric: Rubric) -> None:
    """Best-effort: the labels are already written; a lost tick only costs a chart point."""
    try:
        await asyncio.to_thread(_record_tick_sync, _tick_payload(run, rubric))
    except Exception:
        logger.error("enrich_pending: could not record the tick", exc_info=True)
