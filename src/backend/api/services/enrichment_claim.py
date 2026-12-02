"""The enrichment CLAIM: hand out a batch of unenriched OPEN jobs, exactly once,
plus the RELABEL lease for OPEN jobs still carrying stale labels (a retired
model's, or a listed old Decider rubric's).

The caller is the backend Decider task (``tasks/enrich_pending.py``). The claim
is ``FOR UPDATE SKIP LOCKED``, so two overlapping claims can never be handed the
same row.

No function here commits — the caller owns the transaction, so a claim is
durable only once the caller commits it.
"""

from __future__ import annotations

from typing import Any

from scripts.shared.constants import CUSTOM_SOURCE_PREFIX

from ..config import settings
from .enrichment_monitor import DECIDER_TAXONOMY_PREFIX, DESCRIPTION_SQL

# RETURNING projection of a claimed row: what the task needs to label it.
# The description COALESCEs across the real per-ATS storage shapes (Ashby/Lever:
# description_html, Greenhouse: content, custom scrapers: description) — see
# enrichment_monitor.DESCRIPTION_SQL; without it only ~17% of OPEN prod rows
# were claimable and the rest were invisible to enrichment forever.
JOB_PROJECTION = (
    "id, source_id, title, company, location, "
    f"{DESCRIPTION_SQL} AS description_html"
)

# Title-keyword priority tiers for the claim (interpolated into the ORDER BY
# below). Purpose: behind a low-throughput enricher the claimable backlog is far
# deeper than one tick can drain, so we label the roles we care about MOST while
# they're still fresh — entry-level/intern first, then software-engineering, then
# everything else — with recency (first_seen_at DESC) as the within-tier
# tie-breaker.
#
# Matching is whole-word via Postgres word boundaries (\y), mirroring the
# scrapers' shared title_matches_keyword helper (regex \bintern(?:ship)?s?\b) so
# 'internal' / 'international' / 'internet' never false-match 'intern'. NOTE:
# Postgres ARE spells the word boundary \y (\b is backspace). These are trusted
# literal constants (no user input), so f-string interpolation into SQL is safe.
_ENTRY_LEVEL_TITLE_RE = r"\y(intern(ship)?s?|junior|jr|entry[ -]?level|new[ -]?grad(uate)?)\y"
# "Member of Technical Staff" lives in these SAME constants rather than a
# parallel pair: it is not an adjacent category, it is what these companies CALL
# a software engineer. xAI, Perplexity, Cohere, Fireworks, Modal, Vercel,
# Microsoft and Salesforce post engineering roles under it, and of the 117 MTS
# rows prod has already labelled, 109 came back `software_engineering` (the rest
# `data_scientist`/`business_ops`). Most carry no "software engineer" substring at
# all, so before this they fell to tier 2 and queued behind a ~20k-row backlog:
# 247 MTS rows sat below tier 1, 72 of them claimable right now (2026-09).
#
# No trailing \y on the software root, so "Software Engineering" / "…Development"
# also match. The MTS branch DOES take one — "staff" is a whole word there, and
# without it "Member of Technical Staffing" would claim tier 1. A terminal \y
# still matches "…Technical Staff," and "…Technical Staff - Backend", because
# punctuation and whitespace are themselves word boundaries.
# Optional "the": Vercel writes "Member of the Technical Staff".
_SWE_TITLE_RE = r"\y(software (engineer|develop)|members? of (the )?technical staff\y)"
# Acronyms, whole-word: SWE, plus MTS with Salesforce/PayPal's graded prefixes —
# S/L/P MTS is Senior/Lead/Principal Member of Technical Staff, the same title
# family. The class is [slp]?, NOT [a-z]?, because GM posts "EMTS Technician"
# (Engineering Maintenance and Technical Support), a different job entirely.
# Verified against every title in prod as of 2026-09: 31 acronym-only hits, zero
# false positives. A future board could still land one (MTS Systems Corp is a real
# industrial company) — the cost is queue position, never a wrong label.
_SWE_ACRONYM_RE = r"\y(swe|[slp]?mts)\y"

# The tier expression itself, shared verbatim by BOTH claim passes (published and
# custom) so the two slices can never drift into different notions of priority.
_TITLE_TIER_SQL = (
    "CASE "
    f"  WHEN title ~* '{_ENTRY_LEVEL_TITLE_RE}' THEN 0 "
    f"  WHEN title ~* '{_SWE_TITLE_RE}' OR title ~* '{_SWE_ACRONYM_RE}' THEN 1 "
    "  ELSE 2 "
    "END"
)

# LIKE pattern splitting the two slices. Custom (user-added) companies each own a
# `custom:<company_id>` source_id namespace — see scripts.shared.constants.
_CUSTOM_SOURCE_LIKE = CUSTOM_SOURCE_PREFIX + "%"

# Decider labels the relabel tier replaces: `taxonomy_version` prefixes of OLD
# rubrics, listed by hand. Deliberately NOT "anything but the current rubric":
# a rubric edit must never start a paid relabel of every job by itself. When a
# new rubric should replace an old one's labels, add the old prefix here.
#   r3 -> r5 (2026-11-30): finance_accounting split, management-tier levels.
#   r4 never reached prod, so it is not listed.
#   r5 -> r6 (2026-12-02): the design category. The user chose to relabel every
#   open job (~45k, about $3) so designers and UX researchers move into it.
RELABEL_STALE_DECIDER_PREFIXES: tuple[str, ...] = (
    "pplx-decider-v1.3+r3.",
    "pplx-decider-v1.3+r5.",
)

# Subcategory slugs a migration retired (0b546c556b05 cleared them to NULL).
# Rows that carried one go first. Two kinds:
#   * cleared by the migration: subcategories NULL, and the Decider line still
#     names the old slug;
#   * still holding it: written by the OLD container after the new one's
#     migration ran (Railway migrates at boot, before the cutover).
RELABEL_FIRST_RETIRED_SUBCATEGORIES: tuple[str, ...] = ("finance_accounting",)


def _like_literal(text: str) -> str:
    """``text`` with LIKE's wildcards escaped (``_`` is one, and slugs have it)."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def reclaim_expired_claims(cur: Any, limit: int) -> None:
    """Hand back claims older than the TTL (a worker that died mid-batch).

    Bounded + FOR UPDATE SKIP LOCKED (mirrors the claim below) so concurrent
    claimers never contend on the same stale rows; at most ``limit`` per call,
    which self-heals over subsequent calls.
    """
    cur.execute(
        "UPDATE job_listings SET enrichment_status = NULL, enrichment_claimed_at = NULL "
        "WHERE (source_id, id) IN ("
        "  SELECT source_id, id FROM job_listings "
        "  WHERE enrichment_status = 'claimed' "
        "  AND enrichment_claimed_at < now() - make_interval(mins => %s) "
        "  ORDER BY enrichment_claimed_at "
        "  LIMIT %s FOR UPDATE SKIP LOCKED"
        ")",
        (settings.enrichment_claim_ttl_minutes, limit),
    )


def _custom_budget(limit: int) -> int:
    """Slots of this batch reserved for custom (user-added) companies.

    Floor of the configured share, but never rounded down to zero while the
    share is enabled: at ``limit=1`` a floor would silently hand custom 0 slots
    on every tick forever, which is exactly the starvation this brake exists to
    prevent. The published side is only squeezed by that guard at ``limit=1``
    (below 10 slots it still keeps ``limit - 1``); the task claims
    ``ENRICHMENT_BACKEND_BATCH`` (200), where the split is an exact 20/180.
    """
    pct = settings.enrichment_custom_share_pct
    if pct <= 0:  # 0 = kill switch: custom rows are never claimed
        return 0
    return max(1, limit * pct // 100)


def _claim_published(cur: Any, budget: int, desc_guard: str) -> list[Any]:
    """Claim up to `budget` rows from the PUBLISHED (curated) slice.

    The historical claim, unchanged, plus one predicate — ``source_id NOT LIKE
    'custom:%'``. Published rows are neither reordered nor re-tiered relative to
    each other; the only thing that changed for them is that custom rows can no
    longer appear in this queue at all (they used to sort straight to the FRONT,
    being the newest rows in the table).
    """
    if budget <= 0:
        return []
    cur.execute(
        "UPDATE job_listings SET enrichment_status = 'claimed', enrichment_claimed_at = now() "
        "WHERE (source_id, id) IN ("
        "  SELECT source_id, id FROM job_listings "
        "  WHERE enrichment_status IS NULL AND status = 'OPEN' "
        "  AND source_id NOT LIKE %s "
        f"{desc_guard}"
        f"  ORDER BY {_TITLE_TIER_SQL}, first_seen_at DESC "
        "  LIMIT %s FOR UPDATE SKIP LOCKED"
        f") RETURNING {JOB_PROJECTION}",
        (_CUSTOM_SOURCE_LIKE, budget),
    )
    rows: list[Any] = cur.fetchall()
    return rows


def _claim_custom(cur: Any, budget: int, desc_guard: str) -> list[Any]:
    """Claim up to `budget` rows from the CUSTOM slice, round-robin by company.

    Two statements, not one, because Postgres rejects ``FOR UPDATE`` in a query
    level that uses window functions ("FOR UPDATE is not allowed with window
    functions") and a CTE cannot be locked either. So: pick candidates with the
    window query, then re-select exactly those PKs ``FOR UPDATE SKIP LOCKED``
    and re-assert ``enrichment_status IS NULL`` *under the lock*. That keeps the
    published claim's concurrency contract intact — two simultaneous claims
    can still never be handed the same row — at the cost of one extra
    round trip per tick.

    The ordering has two independent jobs, hence two ROW_NUMBERs:

    * ``recency_rank`` (first_seen_at DESC) implements the per-company
      ELIGIBILITY CAP: only a company's newest N unclaimed OPEN rows compete.
      Ranked over UNCLAIMED rows on purpose — the window slides forward as rows
      drain, so a 47k-job board's tail is deferred, never permanently walled
      off (an absolute "newest 500 of all time" cap would strand row 501 for
      good). It also stops a mega-board's deep tier-0 history — thousands of
      old "intern" titles buried 20k rows down — from outranking every other
      company's fresh postings.
    * ``company_slot`` (tier, then recency, within one source_id) is the
      ROUND-ROBIN cursor: ordering the pooled candidates by slot number takes
      every company's #1 before anyone's #2, so one board cannot monopolise even
      the custom slice itself. Ties inside a slot fall back to tier/recency, so
      a company that runs out simply stops consuming slots and the remaining
      budget flows to the boards that still have work.
    """
    if budget <= 0:
        return []
    cur.execute(
        "SELECT source_id, id FROM ("
        "  SELECT source_id, id, tier, first_seen_at, "
        "         ROW_NUMBER() OVER ("
        "           PARTITION BY source_id ORDER BY tier, first_seen_at DESC, id"
        "         ) AS company_slot "
        "  FROM ("
        f"    SELECT source_id, id, {_TITLE_TIER_SQL} AS tier, first_seen_at, "
        "           ROW_NUMBER() OVER ("
        "             PARTITION BY source_id ORDER BY first_seen_at DESC, id"
        "           ) AS recency_rank "
        "    FROM job_listings "
        "    WHERE enrichment_status IS NULL AND status = 'OPEN' "
        "    AND source_id LIKE %s "
        f"{desc_guard}"
        "  ) eligible "
        "  WHERE recency_rank <= %s "
        ") slotted "
        "ORDER BY company_slot, tier, first_seen_at DESC, id "
        "LIMIT %s",
        (
            _CUSTOM_SOURCE_LIKE,
            settings.enrichment_custom_per_company_cap,
            budget,
        ),
    )
    candidates = tuple((r["source_id"], r["id"]) for r in cur.fetchall())
    if not candidates:  # `IN ()` is a syntax error, and there is nothing to lock
        return []
    cur.execute(
        "UPDATE job_listings SET enrichment_status = 'claimed', enrichment_claimed_at = now() "
        "WHERE (source_id, id) IN ("
        "  SELECT source_id, id FROM job_listings "
        "  WHERE (source_id, id) IN %s "
        "  AND enrichment_status IS NULL AND status = 'OPEN' "
        # Deterministic lock order across concurrent pollers.
        "  ORDER BY source_id, id "
        "  LIMIT %s FOR UPDATE SKIP LOCKED"
        f") RETURNING {JOB_PROJECTION}",
        (candidates, budget),
    )
    rows: list[Any] = cur.fetchall()
    return rows


def claim_relabel_batch(cur: Any, limit: int) -> list[Any]:
    """Lease up to ``limit`` OPEN rows whose labels are stale.

    The relabel tier. Stale means one of:

    * a RETIRED model's labels: ``taxonomy_version`` is not a Decider stamp
      (``v6+…``/``v7+…``, or NULL, or no ``job_enrichment`` row);
    * an OLD Decider rubric's labels: ``taxonomy_version`` starts with one of
      ``RELABEL_STALE_DECIDER_PREFIXES``. Only those listed: the current
      rubric's labels, and any rubric not listed, are never leased.

    These rows are ``enrichment_status='done'``, so the ordinary claim
    (``enrichment_status IS NULL``) never sees them again. The task calls this
    with the batch's SPARE capacity only, after ``claim_batch``, so new jobs
    always go first and the per-run cap is shared.

    Order: rows that carried a retired subcategory first (cleared to NULL, or
    still holding it because the old container wrote it after the migration),
    then retired-model rows, then old-rubric rows; within each, the claim's
    title tiers, then newest first.

    Never leased: CLOSED rows, rows not ``'done'``, human-corrected rows and
    rows whose subcategories are a human's. Once none are left it claims
    nothing, with no flag. A job reopened with stale labels becomes eligible
    again.

    THE LEASE KEEPS THE LABELS VISIBLE. ``enrichment_status`` stays ``'done'``
    and only ``enrichment_claimed_at`` is stamped, so the category, level and
    subcategories every read path serves are untouched until ``apply_result``
    overwrites them in one UPDATE (which also clears the lease). Flipping the
    row to ``'claimed'`` would change ``enrichmentStatus`` on ``/api/jobs`` and
    let ``reclaim_expired_claims`` hand it to the new-job queue with NULL
    status. A crashed or failed run's lease simply expires: a
    lease older than ``ENRICHMENT_CLAIM_TTL_MINUTES`` is eligible again, the
    same TTL as the ordinary claim.

    Same ``FOR UPDATE SKIP LOCKED`` as the published claim, over every source
    (no custom split — this is a finite set).

    Cost, measured on prod 2026-11-30 (44.4k eligible rows, serial plan as
    ``FOR UPDATE`` forces): ~0.5s, ~0.3s of it the title regexes. It shrinks as
    rows are relabelled, and the task stops asking once the tier is empty.
    """
    if limit <= 0:
        return []
    desc_guard = (
        "" if settings.enrichment_claim_without_description
        else f"  AND {DESCRIPTION_SQL} IS NOT NULL "
    )
    decider_like = _like_literal(DECIDER_TAXONOMY_PREFIX) + "%"
    retired_model = (
        "(je.taxonomy_version IS NULL OR je.taxonomy_version NOT LIKE %(decider)s)"
    )
    cur.execute(
        "UPDATE job_listings SET enrichment_claimed_at = now() "
        "WHERE (source_id, id) IN ("
        "  SELECT jl.source_id, jl.id FROM job_listings jl "
        "  LEFT JOIN job_enrichment je "
        "    ON je.source_id = jl.source_id AND je.job_listing_id = jl.id "
        "  WHERE jl.enrichment_status = 'done' AND jl.status = 'OPEN' "
        "  AND (jl.enrichment_claimed_at IS NULL "
        "       OR jl.enrichment_claimed_at < now() - make_interval(mins => %(ttl)s)) "
        "  AND jl.enrichment_subcategory_source IS DISTINCT FROM 'human' "
        "  AND je.human_corrected_at IS NULL "
        f"  AND ({retired_model} OR je.taxonomy_version LIKE ANY(%(stale)s)) "
        f"{desc_guard}"
        "  ORDER BY CASE "
        "    WHEN jl.enrichment_subcategories && %(retired_arr)s::text[] THEN 0 "
        "    WHEN jl.enrichment_subcategories IS NULL "
        "         AND je.classify_reasoning LIKE ANY(%(retired_subs)s) THEN 0 "
        f"    WHEN {retired_model} THEN 1 "
        "    ELSE 2 "
        f"  END, {_TITLE_TIER_SQL}, jl.first_seen_at DESC "
        "  LIMIT %(limit)s FOR UPDATE OF jl SKIP LOCKED"
        f") RETURNING {JOB_PROJECTION}",
        {
            "ttl": settings.enrichment_claim_ttl_minutes,
            "decider": decider_like,
            "stale": [_like_literal(p) + "%" for p in RELABEL_STALE_DECIDER_PREFIXES],
            "retired_subs": [
                "%" + _like_literal(slug) + "%" for slug in RELABEL_FIRST_RETIRED_SUBCATEGORIES
            ],
            "retired_arr": list(RELABEL_FIRST_RETIRED_SUBCATEGORIES),
            "limit": limit,
        },
    )
    rows: list[Any] = cur.fetchall()
    return rows


def claim_batch(cur: Any, limit: int) -> list[Any]:
    """Mark up to ``limit`` unenriched OPEN rows 'claimed' and return them.

    Rows come back in ``JOB_PROJECTION`` shape. The caller commits; until it
    does, nobody else can see the claim.
    """
    # Never claim a description-less row (nothing to classify) — it could never
    # leave 'claimed' and would poison a claim slot.
    # EXCEPTION: when enrichment_claim_without_description is ON, drop the guard
    # and claim description-less rows too (workday_api/eightfold_api capture no
    # description) — the enricher labels them title-only at low confidence. The
    # partial index idx_job_listings_enrichment_claim (predicate: enrichment_status
    # IS NULL AND status='OPEN', no description clause) serves BOTH the guarded and
    # unguarded query, so no index change is needed either way.
    desc_guard = (
        "" if settings.enrichment_claim_without_description
        else f"  AND {DESCRIPTION_SQL} IS NOT NULL "
    )
    #
    # Claim order = title-priority TIER first, then recency within the tier.
    # The backlog is far deeper than one tick can drain (~19k OPEN unenriched
    # rows in prod, only ~limit claimed per tick), so ordering decides which
    # jobs get labelled while still fresh. We front-load the roles we care
    # about most (see _ENTRY_LEVEL_TITLE_RE / _SWE_TITLE_RE above):
    #   tier 0 — entry-level / internships (intern, new grad, junior, entry-level)
    #   tier 1 — software-engineering (software engineer/dev, SWE, and the
    #            "Member of Technical Staff"/MTS house title for the same job)
    #   tier 2 — everything else
    # An entry-level SWE role (e.g. "Software Engineer Intern") lands in tier 0
    # because tier 0 is tested first — exactly "entry-level before all else".
    #
    # Within each tier we ORDER BY first_seen_at DESC. Two of the three reasons
    # this column was chosen still hold; the third has been overtaken and the
    # ordering is being KEPT anyway. Stated plainly so the next reader is not
    # misled by the argument that used to justify it:
    #
    #   - last_seen_at is bumped to now() on every scrape a job is still OPEN, so
    #     it clusters at ~now across the whole active backlog and cannot rank a
    #     job posted today above one open for months. (Still true.)
    #   - first_seen_at is written once at INSERT and never moves, not even
    #     across close/reopen, so a row cannot change position mid-drain.
    #     (Still true, and it is also why keyset pagination sorts on it.)
    #   - The third reason SAID: "posted_on is the ATS-supplied posting date and
    #     is UNRELIABLE — ~8.6% of OPEN rows carry a posted_on >180d — so
    #     ordering by it buries freshly re-listed jobs." That distinction is
    #     GONE. first_seen_at is now seeded FROM the board's posted date when the
    #     board publishes a real one, so ordering by first_seen_at IS ordering by
    #     posted_on for every row that has one. There is no longer a version of
    #     this query that avoids the burial by sorting on a different column.
    #
    # What that costs, measured on prod: of the rows inserted in the last 30 days,
    # 2.08% (308 of 14,841) carry a posting date more than 180 days old, and those
    # now enter the queue dated months back — i.e. BEHIND a 16,201-row unenriched
    # OPEN backlog which, at the retired laptop worker's rate, did not drain. Those
    # rows were not delayed; in practice they were never claimed.
    #
    # This is a deliberate, owner-made trade and it STANDS: first_seen_at is the
    # column every user-visible surface and the keyset walk already sort by, and
    # having the enricher disagree with them would be a second, invisible notion of
    # recency. Do not "fix" this by switching the ORDER BY. If the buried tail
    # matters later, the shape of the answer is a separate small slice for old-dated
    # arrivals — the same move ``enrichment_custom_share_pct`` already makes for
    # custom companies — not a change to this sort.
    #
    # Index note: the partial index idx_job_listings_enrichment_claim still
    # serves the WHERE predicate; the tier CASE makes Postgres sort the matched
    # set (~19k rows) by (tier, first_seen_at) rather than doing a bounded
    # index-only scan. At this row count that sort is trivial (tens of ms) and
    # runs once per tick, so no schema/index change is needed.
    #
    # The custom slice adds two window functions over its own subset. Measured
    # with EXPLAIN ANALYZE on 19k published + 48.6k custom rows (a 47k board
    # plus two small ones): custom candidate pass 27 ms, published pass 39 ms.
    # Note what the per-company cap does and does not do — it bounds the RANKED
    # output (Postgres 15 pushes it down as a window `Run Condition`, so only
    # cap-per-company rows are ever emitted), not the sort INPUT, which is
    # still every unclaimed custom row. At one tick every few minutes that is
    # not worth a migration; if the custom backlog ever dwarfs the published
    # one, the fix is a partial index on (source_id, first_seen_at DESC) —
    # today's index is on first_seen_at alone and cannot serve the per-source
    # ordering.
    #
    # ---- The fairness brake -------------------------------------------
    # Ordering by first_seen_at DESC has a nasty interaction with custom
    # (user-added) companies, and since the posted-date seeding it has TWO,
    # pointing opposite ways — which is why the brake is a reservation (a floor
    # AND a ceiling) rather than a cap:
    #   - a board added today whose jobs are dateless, or dated today, produces
    #     the NEWEST rows in the table and sorts to the FRONT of the queue. With
    #     no source_id filter (and with enrichment_claim_without_description ON
    #     in prod, so the description guard no longer accidentally excludes
    #     them), one user pasting one 47k-job careers URL would hold ~100% of
    #     the claim for years while every published company waits.
    #   - a board that publishes REAL posting dates now inserts rows dated
    #     months back, which sort to the BACK — behind a 16,201-row published
    #     backlog that does not drain. Without the reserved slice those rows
    #     would simply never be claimed.
    # Which of the two a board hits is decided by what dates it happens to
    # publish, i.e. by nothing we control. So the batch is split:
    #
    #   1. custom slice   — at most enrichment_custom_share_pct of `limit`,
    #                       round-robin across custom companies (_claim_custom)
    #   2. published pass — the REST, unchanged ordering (_claim_published)
    #   3. top-up         — whatever neither slice used goes back to custom
    #
    # Neither side can starve the other. Step 2 takes `limit - claimed_custom`,
    # so an idle/empty custom slice costs published NOTHING — the reservation
    # is a ceiling on custom, never a floor that idles the GPU. Step 3 is the
    # mirror image: when the published backlog runs dry, custom takes the
    # leftovers instead of trickling at 10%/tick. And because step 1 always
    # runs first with a non-zero budget, custom work can never be indefinitely
    # buried behind a published backlog that does not drain.
    custom_rows = _claim_custom(cur, _custom_budget(limit), desc_guard)
    published_rows = _claim_published(cur, limit - len(custom_rows), desc_guard)
    rows = custom_rows + published_rows
    leftover = limit - len(rows)
    if leftover > 0:
        # Already-claimed rows are invisible to this second pass (same
        # transaction sees its own writes), so the round-robin simply
        # continues into each company's next slot.
        rows += _claim_custom(cur, leftover, desc_guard)
    return rows
