"""SQLAlchemy declarative models mirroring the post-envAgnosticTables schema.

This module exists so Alembic's autogenerate can diff the live Postgres schema
against the model metadata. It is not used for application queries — the app
continues to use raw psycopg2 via scripts/shared/database.py.

Tables are bare-named (no `_{env}` suffix). Test isolation is handled by the
PYTEST_SCHEMA Postgres-schema mechanism in scripts/shared/database.get_connection
and src/backend/api/dependencies.get_db.

Any schema contract to update here is derived from reading migrations under
src/backend/alembic/versions/. Discrepancies between this file and the real
schema are caught by the Unit 3 parity test and resolved by editing this file,
never by editing frozen migrations.
"""

from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DDL,
    Date,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    PrimaryKeyConstraint,
    TIMESTAMP,
    Text,
    UniqueConstraint,
    event,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Declarative base for all ORM models.

    Defined as a ``DeclarativeBase`` subclass (rather than the legacy
    ``declarative_base()`` factory) so static type checkers recognize it as a
    valid base class / type. Metadata behaviour is identical, so Alembic
    autogenerate is unaffected.
    """


class JobListing(Base):
    __tablename__ = "job_listings"

    id = Column(Text, nullable=False)
    title = Column(Text, nullable=False)
    company = Column(Text, nullable=False)
    location = Column(Text, nullable=True)
    url = Column(Text, nullable=False)
    source_id = Column(Text, nullable=False)
    details = Column(JSONB, server_default=text("'{}'::jsonb"))
    posted_on = Column(TIMESTAMP(timezone=True), nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), nullable=False)
    closed_on = Column(TIMESTAMP(timezone=True), nullable=True)
    status = Column(Text, nullable=False, server_default=text("'OPEN'"))
    has_matched = Column(Boolean, server_default=text("false"))
    ai_metadata = Column(JSONB, server_default=text("'{}'::jsonb"))
    first_seen_at = Column(TIMESTAMP(timezone=True), nullable=False)
    # NOTE: no ``last_seen_at`` / ``consecutive_misses`` here — freshness lives on
    # the ``job_freshness`` sidecar (see :class:`JobFreshness`). The Unit 4
    # contract migration dropped them from this table on 2026-08-05.
    details_scraped = Column(Boolean, server_default=text("false"))
    normalization_status = Column(Text, nullable=True)  # NULL (never attempted) | 'done' | 'failed'

    # Denormalized copies of the two ``details`` JSONB sub-fields the API list
    # path serves (the seniority tag and the "Remote" chip). Reading
    # ``details->'…'`` forces Postgres to detoast the full ~10 KB ``details``
    # value per row; on the batched ``/api/jobs`` list query (~12k rows) that
    # ~100 MB of TOAST reads blew past the 30 s statement timeout (2026-07-13
    # outage). These columns let the list query read both values WITHOUT
    # touching ``details``/TOAST. All nullable, no default, so each ADD COLUMN
    # stays metadata-only (see the 2026-04-18 volume incident). The single-row
    # detail path still returns the full ``details``.
    experience_level = Column(Text, nullable=True)
    is_remote_eligible = Column(Boolean, nullable=True)

    # Job enrichment (written by tasks/enrich_pending.py). All nullable /
    # catalog-only (no backfill) so the migration can't rewrite this large
    # table — see docs/incidents/2026-04-18-migration-filled-postgres-volume/.
    enrichment_status = Column(Text, nullable=True)      # NULL | 'claimed' | 'done' | 'needs_human'
    enrichment_category = Column(Text, ForeignKey("job_categories.slug"), nullable=True)
    enrichment_level = Column(Text, ForeignKey("job_levels.slug"), nullable=True)
    enrichment_claimed_at = Column(TIMESTAMP(timezone=True), nullable=True)
    # SWE subcategories: an ORDERED text[] (index 0 = primary), max 2 entries.
    # TRI-STATE and every state is load-bearing:
    #   NULL  -> never evaluated; this is what the backfill queue selects on
    #   '{}'  -> evaluated, no specialty applies. TERMINAL, never re-queued
    #   {...} -> labelled
    # Deliberately an array column and NOT a join table: the only read is
    # "does this job carry slug X", the cardinality is <= 2, and a join table
    # would put a second row-per-job table on the hot list path. The price is
    # that Postgres cannot FK-check the elements — `TestTaxonomyParity` plus
    # the admin health snapshot's `subcategory_unknown_slugs` counter (which
    # must be permanently 0 — it reads against `SUBCATEGORY_SLUGS` while the
    # dimension is still empty) are the compensating controls.
    enrichment_subcategories: "Column[list[str] | None]" = Column(
        ARRAY(Text()), nullable=True
    )
    # Which producer wrote the array above. Legal values are
    # `enrichment_writer.SUBCATEGORY_SOURCES` — cited, not re-listed, because
    # this enum has already drifted three ways across draft documents.
    # It exists to make a SCOPED reversal possible: NULLing every row whose
    # source is 'backfill' undoes one bad backfill run without touching the
    # human labels the eval gate is built on.
    enrichment_subcategory_source = Column(Text, nullable=True)

    # Perf Wave 2 denormalizations (migration ``e3b1a4c9d7f2``). Both nullable,
    # NO default and NO inline backfill, so each ADD COLUMN stays catalog-only —
    # the 2026-04-18 volume-incident rule that also governs ``experience_level``
    # and the ``enrichment_*`` facets above. They start NULL and are filled by
    # the write path + a bounded post-deploy backfill
    # (``scripts/backfill_wave2_denorm.py``); the search predicates keep the
    # original cross-table EXISTS/ILIKE as a fallback for NULL rows, so a
    # not-yet-filled value is never a wrong answer (WAVE2-PLAN.md §0/§5).
    #
    # ``primary_country`` — the job's SINGLE distinct non-remote ISO country, or
    # NULL when a scalar can't answer faithfully (zero non-remote countries, OR
    # ≥2 distinct → NULL, OR not-yet-backfilled). Folds the multi-country case
    # into the NULL fallback bucket rather than a sentinel. Fast path for the #1
    # slow endpoint (``location=United States``): see the country-keyset index
    # below.
    primary_country = Column(Text, nullable=True)
    # ``search_text`` — lower(title ‖ raw location ‖ company ‖ tags), the single
    # haystack the keyword filter can trigram-match in one GIN probe instead of
    # a 4-way OR spanning ``job_listings`` and ``job_tags``. See the GIN index
    # below.
    search_text = Column(Text, nullable=True)

    __table_args__ = (
        PrimaryKeyConstraint("source_id", "id"),
        Index("idx_job_listings_status", "status"),
        Index("idx_job_listings_company", "company"),
        # Drives the enrichment claim scan (find NULL-status OPEN jobs fast) and
        # the analytics/dashboard GROUP BYs on category within OPEN jobs.
        Index("idx_job_listings_enrichment_status", "enrichment_status"),
        Index("idx_job_listings_status_category", "status", "enrichment_category"),
        Index("idx_job_listings_status_level", "status", "enrichment_level"),
        # Membership probes (`%s = ANY(enrichment_subcategories)`) on the OPEN
        # slice only. PARTIAL on status='OPEN' because every subcategory read —
        # the public filter, the facet counts, the coverage tile — is scoped to
        # OPEN, and the CLOSED rows are the majority of the table.
        Index(
            "idx_job_listings_open_subcategories_gin",
            "enrichment_subcategories",
            postgresql_using="gin",
            postgresql_where=text("status = 'OPEN'"),
        ),
        # Partial index on the join key used by the open_only location-search
        # path (saved_filters_service.search_locations): the EXISTS semijoin
        # probes job_listings by id restricted to OPEN rows. A partial index on
        # id WHERE status='OPEN' lets that probe use an index instead of a full
        # seq-scan of the ~57k-row table. (job_listings' PK is the composite
        # (source_id, id), so there is no standalone index on id alone.)
        Index(
            "idx_job_listings_open_id",
            "id",
            postgresql_where=text("status = 'OPEN'"),
        ),
        # Drives the enrichment claim ORDER BY (freshest first_seen_at first) so
        # fresh jobs are labelled first even with a deep backlog. Partial index
        # that mirrors the claim's predicate exactly (enrichment_status IS NULL AND
        # status='OPEN' — the claimable set), keyed on first_seen_at so Postgres
        # scans it backward for the DESC + LIMIT instead of sorting the ~19k-row
        # backlog per tick. Partial so it stays small (only claimable rows) and
        # cheap to build (no rewrite of the large table — see the 2026-04-18
        # volume incident). Not last_seen_at/posted_on — see the claim comment in
        # services/enrichment_claim.py and docs/database-schema.md "recency fields".
        Index(
            "idx_job_listings_enrichment_claim",
            "first_seen_at",
            postgresql_where=text("enrichment_status IS NULL AND status = 'OPEN'"),
        ),
        # Serves the BOUNDED COUNT half of the admin problem-jobs queue
        # (location_admin.list_problem_jobs). The predicate mirrors that query's
        # WHERE clause EXACTLY — all three clauses, ``btrim`` included — because
        # Postgres only uses a partial index when the query predicate implies the
        # index predicate, and for a function expression that means a structurally
        # identical clause. Verified by EXPLAIN, see below.
        #
        # Prod distribution (2026-08-05, 67,654 rows): 6,709 rows are
        # ``normalization_status = 'failed'`` (9.9 %), but only **182** of those
        # also have a non-blank location — the failed set is dominated by rows
        # with nothing to fix. That 37x gap is why all three clauses belong in the
        # predicate rather than just the equality.
        #
        # Before the Unit-3 read-path cutover the endpoint reached its rows via a
        # backward scan of idx_job_listings_last_seen. Ordering now comes from the
        # job_freshness sidecar, which left the count with no usable index at all:
        # prod plans it as a full ``Seq Scan on job_listings`` (cost 14,627.94)
        # over the wide parent — the bulk of the 13.6 ms -> 206 ms regression.
        #
        # Measured on a prod-like local fixture (67,650 rows / 6,765 failed / 182
        # non-blank-location / TOAST-heavy details), count(*) query:
        #   * no index                     Seq Scan, 67,468 rows filtered  7.59 ms
        #   * WHERE normalization_status = 'failed' only
        #                                  Bitmap: 6,765 entries scanned,
        #                                  6,583 dropped on heap recheck,
        #                                  1,989 heap blocks              3.24 ms
        #   * this predicate               Bitmap Index Scan, 182 entries,
        #                                  NO heap recheck                0.05 ms
        # The index is 16 kB. Partial, so it stays tiny and builds without
        # rewriting the large table (see the 2026-04-18 volume incident).
        #
        # NOT a fix for the paged query — be honest about the scope. That one
        # orders by ``f.last_seen_at DESC`` and used to reach its rows through a
        # ``Nested Loop`` driven by ``idx_job_freshness_last_seen``; that index
        # was dropped (rev a1f7c9d2e8b4, a write-side hygiene deletion — it sat
        # on NO hot read path and cost ~62 MB of bloat / non-HOT re-stamps), so
        # this admin, low-traffic page now does a bounded sort of the matched set
        # instead. Neither shape uses THIS partial index: the planner estimates
        # 6,137 matching rows because it cannot know the selectivity of
        # ``btrim(location) <> ''`` (actual ~182). Making that plan cheaper would
        # need expression statistics on ``btrim(location)``, a separate change.
        Index(
            "idx_job_listings_problem_jobs",
            "normalization_status",
            postgresql_where=text(
                "normalization_status = 'failed' AND location IS NOT NULL "
                "AND btrim(location) <> ''"
            ),
        ),
        # Serves the KEYSET-PAGED /api/jobs read path (ticket 1.3): the bounded
        # `?since=` / `?cursor=` mode orders by
        # (first_seen_at DESC, source_id DESC, id DESC) and seeks with a
        # row-value predicate on the same tuple. Column order here mirrors that
        # tuple exactly — a keyset seek is only an index seek when the index key
        # IS the sort key.
        #
        # Columns are plain ASC. Postgres serves an all-DESC ORDER BY over an
        # all-ASC composite index with a BACKWARD index scan and no Sort node, so
        # explicit DESC ops would buy nothing and would leave autogenerate unable
        # to round-trip the definition. Verified by EXPLAIN on a prod-scale
        # fixture (67,650 rows / 29,500 OPEN); see the migration docstring for the
        # plans and timings.
        #
        # PARTIAL on status = 'OPEN', matching every real caller of the paged
        # path (the Recent Jobs page fetches `?status=OPEN` exclusively) and the
        # `idx_job_listings_open_id` precedent above. It keeps the index to the
        # ~44% of rows that are OPEN (1.6 MB at prod scale) — the build still
        # scans the parent once to evaluate the predicate, but it reads only
        # these four columns and never detoasts the wide `details` JSONB.
        #
        # Any request that does NOT filter to status='OPEN' — including one that
        # omits `status` entirely, not just `status=CLOSED` — falls off this
        # index and sorts. Correct, just unindexed for the ordering, and no real
        # caller does it.
        Index(
            "idx_job_listings_open_first_seen_keyset",
            "first_seen_at",
            "source_id",
            "id",
            postgresql_where=text("status = 'OPEN'"),
        ),
        # Serves the FILTERED keyset walk behind GET /api/jobs/search: the same
        # (first_seen_at, source_id, id) sort tuple as the index above, but with
        # the category equality LEADING so the planner can seek straight to the
        # requested slug and then scan in sort order — no Sort node, no scanning
        # past the ~65% of OPEN rows that are unenriched.
        #
        # Without it, a narrow filter is the worst case rather than the best one:
        # `software_engineering + intern` is 129 of ~31k OPEN rows, so an ordered
        # scan of idx_job_listings_open_first_seen_keyset must walk and heap-probe
        # ~99.6% of the corpus before the LIMIT is satisfied. The existing
        # (status, enrichment_category) index does not help — it has no usable
        # order, so the planner would sort the whole matching set and lose the
        # LIMIT-friendly path this endpoint's paging depends on.
        #
        # FOUR columns, not five: adding `enrichment_level` between the category
        # and the sort tuple would order entries by level WITHIN a category, which
        # destroys the ordering for a category-only query (the common case) and
        # buys little for category+level — the flagship `entry` selection expands
        # to `= ANY('{entry,new_grad}')`, which cannot seek a non-leading column
        # anyway. Level rides along as a cheap heap filter on rows that are being
        # fetched regardless.
        #
        # Plain ASC columns for the same reason as the index above: an all-DESC
        # ORDER BY is served by a BACKWARD scan, and explicit DESC ops would not
        # round-trip through Alembic autogenerate. Partial on status='OPEN' to
        # match every real caller and keep it to ~3 MB at prod scale.
        Index(
            "idx_job_listings_open_category_keyset",
            "enrichment_category",
            "first_seen_at",
            "source_id",
            "id",
            postgresql_where=text("status = 'OPEN'"),
        ),
        # Perf Wave 2 (C2). Fixes the #1 slow endpoint — ``location=United
        # States`` (2.08 s), where the planner mis-estimates the cross-table
        # location EXISTS 139x and drops the keyset index. Same shape as the
        # category-keyset index above: the denormalized equality column
        # (``primary_country``) LEADS, then the ``(first_seen_at, source_id,
        # id)`` sort tuple VERBATIM, so a single-country selection becomes an
        # ordered seek that early-stops at the LIMIT instead of a top-N sort of
        # ~25k rows. ``primary_country='US'`` carries real column stats
        # (~64 % of OPEN), so the ``= %s OR (IS NULL AND <EXISTS>)`` predicate
        # still estimates ≥64 % and keeps this ordered path (WAVE2-PLAN.md §0).
        #
        # Plain ASC columns for the same reason as the two keyset indexes above:
        # an all-DESC ORDER BY is served by a BACKWARD scan and explicit DESC ops
        # would not round-trip through Alembic autogenerate. Partial on
        # status='OPEN' to match every real caller and keep it small. Built
        # CONCURRENTLY in the migration (job_listings is 859 MB / on the scrape
        # write path); the declaration here is plain because CONCURRENTLY is a
        # migration-only concern, exactly like ``idx_job_tags_tag_trgm``.
        Index(
            "idx_job_listings_open_country_keyset",
            "primary_country",
            "first_seen_at",
            "source_id",
            "id",
            postgresql_where=text("status = 'OPEN'"),
        ),
        # Perf Wave 2 (C3). Fixes keyword search: ``_KEYWORD_PREDICATE`` is a
        # 4-way OR (title / location / company + a ``job_tags`` EXISTS)
        # spanning two tables, which no per-column trigram can serve as one unit.
        # ``search_text`` collapses all four fields into one lower-cased haystack,
        # and this GIN + gin_trgm_ops index makes ``search_text ILIKE '%term%'``
        # — and, since keywords became whole-word, ``search_text ~* '\yterm\y'``,
        # which gin_trgm_ops serves too — a single bitmap probe. Needs the ``pg_trgm`` extension — installed by
        # the ``before_create`` hook below (create_all/parity bootstrap) and by
        # the migration (prod), exactly as ``JobTag``/``idx_job_tags_tag_trgm``
        # does. Same THREE-char blind spot: ``go``/``ai``/``ml`` yield no
        # complete trigram and fall to a filter — a ceiling on the recoverable
        # cost, not a defect.
        Index(
            "idx_job_listings_search_text_trgm",
            "search_text",
            postgresql_using="gin",
            postgresql_ops={"search_text": "gin_trgm_ops"},
        ),
    )


class JobFreshness(Base):
    """High-churn "freshness" sidecar for ``job_listings`` (see
    ``docs/incidents/2026-07-13-api-jobs-outage.md``).

    ``last_seen_at`` is re-stamped on *every* open job on *every* hourly scrape
    cycle. Because it lives on ``job_listings`` — a ~600 MB table with a
    TOAST-heavy ``details`` JSONB — and is indexed, each of those ~millions of
    updates is a non-HOT update that bloats both the heap and
    ``idx_job_listings_last_seen`` (the index reached 100 MB for 58k rows and the
    ``ORDER BY last_seen_at DESC`` read blew past the 30 s statement timeout).

    Moving the two churny columns (``last_seen_at``, ``consecutive_misses``) onto
    this narrow ~50-byte/row sidecar means the wide parent stops being rewritten
    on every cycle, and this table's own ``last_seen_at`` index stays small enough
    that the aggressive autovacuum settings applied in the migration keep it tight
    (the mechanism that could not keep up on the 600 MB parent).

    Unlike the other side tables (``job_enrichment``/``job_tags``, keyed on
    ``job_listing_id`` alone — which cannot FK to ``job_listings``' *composite*
    ``(source_id, id)`` PK), this table is keyed on the full ``(source_id, id)``,
    so it carries a REAL composite FK with ``ON DELETE CASCADE`` (no orphaned
    freshness rows). Paired with the ``AFTER INSERT`` trigger installed in the
    migration — which creates the matching freshness row for every new
    ``job_listings`` row regardless of insert path — the read-side INNER JOIN is
    guaranteed lossless: the two tables cannot drift. The
    ``fillfactor``/autovacuum storage params and the trigger + backfill are set
    in the migration (SQLAlchemy metadata cannot express them), not here.
    """

    __tablename__ = "job_freshness"

    source_id = Column(Text, nullable=False)
    id = Column(Text, nullable=False)
    last_seen_at = Column(TIMESTAMP(timezone=True), nullable=False)
    consecutive_misses = Column(Integer, nullable=False, server_default=text("0"))

    __table_args__ = (
        PrimaryKeyConstraint("source_id", "id"),
        # Composite FK onto job_listings' composite PK. ON DELETE CASCADE means a
        # deleted listing drops its freshness row automatically — no orphans.
        ForeignKeyConstraint(
            ["source_id", "id"],
            ["job_listings.source_id", "job_listings.id"],
            ondelete="CASCADE",
            name="job_freshness_job_listings_fkey",
        ),
        # NO index on last_seen_at, deliberately (rev a1f7c9d2e8b4 dropped the
        # former ``idx_job_freshness_last_seen``). The column is re-stamped on
        # every OPEN row every scrape cycle (~69.5 M updates), and indexing it
        # made those updates non-HOT: an 8 MB heap carried a ~62 MB / ~30x
        # bloated index that served NO hot read path — the only ``ORDER BY
        # last_seen_at DESC`` consumers are the no-company legacy ``/api/jobs``
        # sort (no live UI caller) and the admin problem-jobs page, both cold and
        # both correct via a plain sort. Dropping it makes the re-stamp HOT again.
    )


# --- Anti-drift trigger, as model metadata --------------------------------
# The migration (01fef5c9c582) installs this same trigger via op.execute for the
# prod deploy path. It is ALSO wired here as an ``after_create`` DDL event so the
# create_all-based test/parity bootstrap (see api/tests/conftest.py and
# scripts/tests/conftest.py, which create_all + stamp rather than run migration
# bodies) installs identical behavior — otherwise a create_all schema would have
# the table but not the trigger, and the Unit 3 read-side INNER JOIN would behave
# differently in tests than in prod. The two paths never both run: prod applies
# the migration (no create_all); tests use create_all (stamp, not upgrade).
#
# References are intentionally unqualified so they resolve through the caller's
# search_path — correct in prod (public) and in the per-worker ``test_<hex>``
# schema (search_path pinned by the conftest fixtures). Seeds last_seen_at from
# now() and a literal 0 (never NEW.last_seen_at/consecutive_misses) so it keeps
# working after the Unit 4 contract migration drops those columns.
#
# ``now()``, NOT ``NEW.first_seen_at`` (changed by 7a4c1e93b6d8, POSTED-DATE-PLAN
# §5/U2). ``first_seen_at`` is now the EFFECTIVE POSTED DATE and can be months old
# at INSERT time; ``last_seen_at`` means "when did a scrape last observe this",
# and an INSERT is an observation. This is also what ``_upsert_freshness``
# already writes two statements later on every upsert path. Cannot affect closes:
# the sweep is purely consecutive_misses-based (shared/database.py:783-790).
# Physical tuning (fillfactor/autovacuum) stays migration-only — it has no
# behavioral effect, so create_all test DBs don't need it.
_JOB_FRESHNESS_SYNC_FUNCTION = DDL(
    """
    CREATE OR REPLACE FUNCTION job_freshness_sync() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO job_freshness (source_id, id, last_seen_at, consecutive_misses)
        VALUES (NEW.source_id, NEW.id, now(), 0)
        ON CONFLICT (source_id, id) DO NOTHING;
        RETURN NULL;  -- AFTER trigger: return value is ignored
    END;
    $$;
    """
)
_JOB_FRESHNESS_SYNC_TRIGGER = DDL(
    """
    CREATE TRIGGER job_freshness_sync_after_insert
        AFTER INSERT ON job_listings
        FOR EACH ROW
        EXECUTE FUNCTION job_freshness_sync();
    """
)

event.listen(
    JobFreshness.__table__,
    "after_create",
    _JOB_FRESHNESS_SYNC_FUNCTION.execute_if(dialect="postgresql"),
)
event.listen(
    JobFreshness.__table__,
    "after_create",
    _JOB_FRESHNESS_SYNC_TRIGGER.execute_if(dialect="postgresql"),
)
event.listen(
    JobFreshness.__table__,
    "before_drop",
    DDL(
        "DROP TRIGGER IF EXISTS job_freshness_sync_after_insert ON job_listings"
    ).execute_if(dialect="postgresql"),
)
event.listen(
    JobFreshness.__table__,
    "before_drop",
    DDL("DROP FUNCTION IF EXISTS job_freshness_sync()").execute_if(dialect="postgresql"),
)


class ScrapeRun(Base):
    __tablename__ = "scrape_runs"

    run_id = Column(Text, primary_key=True)
    company = Column(Text, nullable=False)
    started_at = Column(Text, nullable=False)
    completed_at = Column(Text, nullable=True)
    mode = Column(Text, nullable=False)
    jobs_seen = Column(Integer, server_default=text("0"))
    new_jobs = Column(Integer, server_default=text("0"))
    closed_jobs = Column(Integer, server_default=text("0"))
    details_fetched = Column(Integer, server_default=text("0"))
    error_count = Column(Integer, server_default=text("0"))
    # True when the scraper safety guard tripped and the destructive
    # update/close phases were skipped. Before this column existed a
    # truncated run was recorded with error_count=0 and was literally
    # indistinguishable from a perfect run.
    #
    # Nullable with NO server default, deliberately — matching the
    # 5ee285a3c724 / 0fa33aca5bda precedent so the ALTER TABLE stays
    # catalog-only and never rewrites this ~455k-row table (see
    # docs/incidents/2026-04-18-migration-filled-postgres-volume/). It also
    # keeps the data honest: NULL means "written before this column
    # existed", which is the truth, whereas a `false` default would assert
    # that the seven real Apple truncations were clean runs.
    skipped_update = Column(Boolean, nullable=True)
    # WHICH guard rule tripped: NULL | 'empty_scrape' | 'partial_scrape'.
    # Not redundant with skipped_update: both rules set that boolean, so it
    # cannot distinguish a total outage (rule (a), never auto-released) from
    # an Apple-style truncation (rule (b), the only thing the bounded
    # auto-release may count). Counting the boolean let three dead-scraper
    # runs release the next truncated run outright.
    #
    # Nullable, no server default, no backfill — same catalog-only shape as
    # skipped_update above.
    guard_reason = Column(Text, nullable=True)
    # --- Custom company sources (E7) -------------------------------------
    # ``source_id`` is the per-company ``custom:<id>`` namespace for a custom
    # company's runs (NULL for the six public ATS crons, which record only the
    # company id). ``success`` is the run's boolean outcome as the custom leaf
    # task sees it (the six ATS tasks leave it NULL — they encode outcome via
    # error_count / skipped_update / guard_reason instead). Both nullable with no
    # server default, matching the skipped_update / guard_reason catalog-only
    # shape so the ALTER TABLE never rewrites this ~455k-row table.
    source_id = Column(Text, nullable=True)
    success = Column(Boolean, nullable=True)

    __table_args__ = (
        # Drives count_consecutive_partial_skips' "most recent N runs for
        # this company" probe. Without it that query was a Parallel Seq Scan
        # over 452,610 rows (~70 MB buffers, ~32 ms) — the LIMIT bounds the
        # top-N heapsort, not the scan.
        #
        # Ascending on started_at, not DESC: Postgres reads a btree backwards
        # at no cost, so (company, started_at) fully serves
        # ORDER BY started_at DESC LIMIT n, and a plain column index keeps
        # test_alembic_parity's autogenerate comparison exact (an expression
        # index would risk a spurious diff).
        Index("idx_scrape_runs_company_started_at", "company", "started_at"),
    )


class User(Base):
    __tablename__ = "users"

    id = Column(Text, primary_key=True)
    auth0_id = Column(Text, nullable=False, unique=True)
    email = Column(Text, nullable=False)
    display_name = Column(Text, nullable=True)
    given_name = Column(Text, nullable=True)
    family_name = Column(Text, nullable=True)
    picture_url = Column(Text, nullable=True)
    created_at = Column(Text, nullable=False)
    updated_at = Column(Text, nullable=False)
    # "I've already decided about every company that existed as of this time."
    # Companies created after this watermark auto-enroll into the user's set on
    # read (gated by auto_enroll_new_companies); bumped to now() on every save
    # so opt-outs stick. Real timestamptz — do NOT mimic the legacy Text-typed
    # created_at/updated_at above.
    company_enroll_watermark = Column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    auto_enroll_new_companies = Column(
        Boolean, nullable=False, server_default=text("true")
    )
    # Engagement counter for the admin roster's "most frequent users" view.
    # Incremented once per full page load / refresh by the authenticated user
    # via POST /api/users/visit (NOT on client-side SPA route navigation).
    # Real timestamptz for last_visit_at — like company_enroll_watermark above,
    # do NOT mimic the legacy Text-typed created_at/updated_at.
    visit_count = Column(Integer, nullable=False, server_default=text("0"))
    last_visit_at = Column(TIMESTAMP(timezone=True), nullable=True)
    # Accounts the ``metrics`` views (USER-METRICS.md) skip, so internal use
    # never shows up as retention or apply clicks. Set by hand; the North Star
    # migration flags only the owner's account (the nonadmin@nonadmin.com test
    # account is deliberately NOT internal and stays counted).
    is_internal = Column(Boolean, nullable=False, server_default=text("false"))
    # When the account answered (or skipped) the first-sign-in questions.
    # NULL means "not yet": the SPA's OnboardingGate opens the questions for a
    # NULL row and for nothing else. Deliberately NO server_default — a
    # default of now() would stamp every new account at INSERT and the
    # questions would never show. The migration that added it backfilled
    # every row that existed then, so only accounts created after it start
    # NULL. Stamped once by POST /api/users/onboarding (guarded by
    # ``IS NULL``), never cleared. Real timestamptz, like last_visit_at.
    onboarding_completed_at = Column(TIMESTAMP(timezone=True), nullable=True)
    # Whether the identity provider vouches for ``email``: the token's
    # ``email_verified`` claim, written by ``user_service.get_or_create_user``
    # on every sign-in. NULL = not seen yet (a row from before this column, or
    # only tokens without the claim). A token WITHOUT the claim leaves the
    # stored value alone; it never overwrites a known value with NULL. The
    # email digest also treats ``google|`` / ``google-oauth2|`` subjects as
    # verified (docs/implementations/emailDigest/PLAN.md §4).
    email_verified = Column(Boolean, nullable=True)
    # The "Daily job updates" setting (the email digest). On by default (D5).
    # The email's unsubscribe link and the Recent Jobs toggle turn it off; the
    # toggle turns it back on. One setting, not two.
    daily_updates_enabled = Column(
        Boolean, nullable=False, server_default=text("true")
    )
    # When ``daily_updates_enabled`` last actually changed (toggle or
    # unsubscribe link; a write of the same value leaves it alone). NULL =
    # never changed since this column was added, so an account that is still
    # on its D5 default reads NULL. Deliberately NO server_default: a default
    # would stamp every new account at INSERT as if it had changed.
    daily_updates_changed_at = Column(TIMESTAMP(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("email", name="users_email_key"),
        # No standalone btree on auth0_id / email: each merely DUPLICATED the
        # unique index Postgres already builds behind a UNIQUE constraint —
        # ``users_auth0_id_key`` (from ``auth0_id``'s column-level unique=True
        # above) and ``users_email_key`` (declared here). Those backing indexes
        # already serve every equality lookup, so the standalone copies were pure
        # write-amplification; both dropped in rev a1f7c9d2e8b4.
    )


class UserVisit(Base):
    __tablename__ = "user_visits"

    # Append-only per-visit log: one row per POST /api/users/visit (one full
    # page load / refresh, NOT SPA route navigation — same semantics as the
    # denormalized users.visit_count / last_visit_at counters, which are KEPT).
    # Backs the admin roster's clickable "Visits" modal.
    #
    # DB-assigned BIGINT (BIGSERIAL) PK, NOT a Python-generated uuid Text like
    # users.id: an append-only log has no natural client-supplied id, so a
    # database-assigned surrogate is the right key.
    id = Column(BigInteger, primary_key=True)
    user_id = Column(
        Text,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    # Stamped server-side at insert. Real timestamptz — mirrors last_visit_at,
    # do NOT mimic the legacy Text-typed created_at/updated_at.
    visited_at = Column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    # PostHog ``$session_id`` of the page load, sent by the SPA when PostHog is
    # enabled. NULL for rows written before it was collected and for loads
    # without PostHog. ``metrics.apply_clicks_weekly`` counts sessions from it.
    session_id = Column(Text, nullable=True)

    __table_args__ = (
        # Serves the modal query (WHERE user_id = %s ORDER BY visited_at DESC
        # LIMIT N): a plain ascending composite btree supports the descending
        # scan via a backward index walk, so no DESC index is needed.
        Index(
            "idx_user_visits_user_id_visited_at",
            "user_id",
            "visited_at",
        ),
    )


class JobApplyClick(Base):
    __tablename__ = "job_apply_clicks"

    # Append-only log: one row per press of a job card's Apply button by a
    # SIGNED-IN user (POST /api/users/apply-click). Anonymous clicks are not
    # logged. Mirrored to PostHog as ``job_apply_clicked``.
    id = Column(BigInteger, primary_key=True)
    clicked_at = Column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    user_id = Column(
        Text,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    # PostHog ``$session_id`` of the click, when PostHog is enabled.
    session_id = Column(Text, nullable=True)
    # The job key (job_listings' composite PK is (source_id, id)). Deliberately
    # NOT a foreign key: a click is a historical fact and must survive the
    # listing being deleted.
    source_id = Column(Text, nullable=False)
    job_id = Column(Text, nullable=False)
    # Seconds between job_listings.first_seen_at and the click, computed by the
    # SERVER at insert time (never a client value). NULL when the job is not
    # found.
    job_age_seconds = Column(Integer, nullable=True)
    # Where the card was rendered: recent | company | company_bucket |
    # my_company | landing (see ApplyClickSurface in models.py), or ``email``
    # for a click on a job link in the email digest. ``email`` rows are written
    # only by the server's click redirect (GET /c/<token>), never by the SPA.
    surface = Column(Text, nullable=False)
    # The digest the click came from (``surface='email'`` only; NULL for every
    # on-site click). SET NULL, not CASCADE: a click is a historical fact.
    email_send_id = Column(
        BigInteger,
        ForeignKey("email_digest_sends.id", ondelete="SET NULL"),
        nullable=True,
    )
    # A link scanner rather than a person (a known scanner user agent, or a
    # click within seconds of the send). Kept, not dropped, so
    # ``metrics.email_clicks_daily`` can report clicks with and without them.
    suspected_bot = Column(Boolean, nullable=False, server_default=text("false"))

    __table_args__ = (
        Index("idx_job_apply_clicks_clicked_at", "clicked_at"),
        Index("idx_job_apply_clicks_user_id_clicked_at", "user_id", "clicked_at"),
    )


# ---------------------------------------------------------------------------
# Email digest (docs/implementations/emailDigest/PLAN.md §1). A daily email of
# new jobs matching a user's saved filters, sent at most once a day at 5pm
# America/Chicago. Status/reason enums are CHECK constraints, house style.
# ---------------------------------------------------------------------------


class EmailDigestRun(Base):
    """One row per America/Chicago day the digest ran.

    The PK is what makes a run idempotent: the run INSERTs today's row first,
    and a second trigger on the same day finds it and does nothing. The
    counters are written when the run finishes.
    """

    __tablename__ = "email_digest_runs"

    run_date = Column(Date, primary_key=True)
    started_at = Column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    finished_at = Column(TIMESTAMP(timezone=True), nullable=True)
    status = Column(Text, nullable=False, server_default=text("'running'"))
    # Users who met every eligibility rule (D1) this run.
    eligible = Column(Integer, nullable=False, server_default=text("0"))
    sent = Column(Integer, nullable=False, server_default=text("0"))
    # Eligible users with fewer than EMAIL_DIGEST_MIN_JOBS jobs: no email.
    skipped_below_min = Column(Integer, nullable=False, server_default=text("0"))
    failed = Column(Integer, nullable=False, server_default=text("0"))
    # Candidate jobs the confidence bar removed, summed over users. For tuning
    # EMAIL_DIGEST_MIN_CONFIDENCE and EMAIL_DIGEST_MIN_SUBCATEGORY_CONFIDENCE.
    dropped_by_confidence = Column(
        Integer, nullable=False, server_default=text("0")
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('running', 'done', 'failed')",
            name="ck_email_digest_runs_status",
        ),
    )


class EmailDigestSend(Base):
    """One digest email to one user (or one failed attempt at it).

    ``status`` starts as ``sent`` or ``failed``; the Resend webhook moves a
    sent row to ``delivered``, ``bounced`` or ``complained``.
    """

    __tablename__ = "email_digest_sends"

    id = Column(BigInteger, primary_key=True)
    user_id = Column(
        Text,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    # The America/Chicago day of the run this send belongs to.
    run_date = Column(Date, nullable=False)
    sent_at = Column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    # The address it went to, as sent (a user can change theirs later).
    to_email = Column(Text, nullable=False)
    job_count = Column(Integer, nullable=False)
    # Resend's email id. The webhook finds the send by it, so it is UNIQUE
    # (which also indexes it). NULL when the send failed before Resend answered.
    resend_message_id = Column(Text, nullable=True, unique=True)
    status = Column(Text, nullable=False)
    error = Column(Text, nullable=True)
    # An admin "send-test" email. Not one of the daily digests, so it is left
    # out of the one-per-day rule below and out of metrics.email_clicks_daily.
    test_mode = Column(Boolean, nullable=False, server_default=text("false"))

    __table_args__ = (
        CheckConstraint(
            "status IN ('sent', 'failed', 'bounced', 'complained', 'delivered')",
            name="ck_email_digest_sends_status",
        ),
        # At most one real digest per user per day (D4). Partial so an admin
        # can send themselves several test emails on a day the real digest
        # also reaches them. An ON CONFLICT against it must repeat the
        # predicate: ``ON CONFLICT (user_id, run_date) WHERE NOT test_mode``.
        Index(
            "uq_email_digest_sends_user_run_date",
            "user_id",
            "run_date",
            unique=True,
            postgresql_where=text("NOT test_mode"),
        ),
    )


class EmailDigestSendJob(Base):
    """The jobs listed in one send, in the order they were shown.

    Backs "never send this user the same job twice" (via the
    ``(source_id, job_id)`` index) and attributes clicks to a job.
    ``(source_id, job_id)`` is a soft link to job_listings (no FK, like
    job_apply_clicks): the record outlives the listing.
    """

    __tablename__ = "email_digest_send_jobs"

    send_id = Column(
        BigInteger,
        ForeignKey("email_digest_sends.id", ondelete="CASCADE"),
        nullable=False,
    )
    source_id = Column(Text, nullable=False)
    job_id = Column(Text, nullable=False)
    # 0-based position in the email.
    position = Column(Integer, nullable=False)

    __table_args__ = (
        PrimaryKeyConstraint("send_id", "source_id", "job_id"),
        Index("idx_email_digest_send_jobs_job", "source_id", "job_id"),
    )


class EmailSuppression(Base):
    """Addresses that bounced or complained. Never emailed again.

    Keyed by the lower-cased address (a CHECK holds it to that), not by user,
    so a suppression survives the account being deleted and re-created.
    """

    __tablename__ = "email_suppressions"

    email = Column(Text, primary_key=True)
    reason = Column(Text, nullable=False)
    created_at = Column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    # The Resend webhook event (svix id) that caused it.
    source_event_id = Column(Text, nullable=True)

    __table_args__ = (
        CheckConstraint(
            "reason IN ('bounce', 'complaint')",
            name="ck_email_suppressions_reason",
        ),
        CheckConstraint(
            "email = lower(email)", name="ck_email_suppressions_email_lower"
        ),
    )


class ResendEvent(Base):
    """Append-only dedupe log of processed Resend webhook deliveries.

    Keyed by the ``svix-id`` header, which Svix repeats on every retry of the
    same event; ``INSERT … ON CONFLICT DO NOTHING`` makes a replay a no-op,
    like ``stripe_events``.
    """

    __tablename__ = "resend_events"

    svix_id = Column(Text, primary_key=True)
    type = Column(Text, nullable=False)
    received_at = Column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )


# ``metrics.email_clicks_daily`` — hand-added in the migration that made the
# email tables (Alembic does not autogenerate views) and mirrored here so a
# create_all-built schema (every test bootstrap) has it too. Keep the two
# copies identical; api/tests/test_email_digest_schema.py runs the same
# fixture through both.
#
# One row per America/Chicago day with a send or a click. ``sends`` counts
# digests that went out (not ``failed``); ``clicks`` / ``unique_clickers``
# leave out suspected bots, ``clicks_all`` keeps them. Internal accounts and
# admin test sends (and clicks on them) are skipped. ``metrics`` is
# database-wide, hence IF NOT EXISTS / OR REPLACE. Hung on job_apply_clicks:
# its FKs mean users and email_digest_sends always exist by the time it is
# created, and it is dropped before either of them.
_EMAIL_CLICKS_DAILY_VIEW = DDL(
    """
    CREATE OR REPLACE VIEW metrics.email_clicks_daily AS
    WITH sends AS (
        SELECT (s.sent_at AT TIME ZONE 'America/Chicago')::date AS day,
               count(*) AS sends
        FROM email_digest_sends s
        JOIN users u ON u.id = s.user_id
        WHERE NOT u.is_internal
          AND NOT s.test_mode
          AND s.status <> 'failed'
        GROUP BY 1
    ),
    clicks AS (
        SELECT (c.clicked_at AT TIME ZONE 'America/Chicago')::date AS day,
               count(*) FILTER (WHERE NOT c.suspected_bot) AS clicks,
               count(DISTINCT c.user_id) FILTER (WHERE NOT c.suspected_bot)
                   AS unique_clickers,
               count(*) AS clicks_all
        FROM job_apply_clicks c
        JOIN users u ON u.id = c.user_id
        LEFT JOIN email_digest_sends s ON s.id = c.email_send_id
        WHERE c.surface = 'email'
          AND NOT u.is_internal
          AND NOT COALESCE(s.test_mode, false)
        GROUP BY 1
    )
    SELECT day,
           COALESCE(s.sends, 0) AS sends,
           COALESCE(c.clicks, 0) AS clicks,
           COALESCE(c.unique_clickers, 0) AS unique_clickers,
           COALESCE(c.clicks_all, 0) AS clicks_all
    FROM sends s
    FULL OUTER JOIN clicks c USING (day)
    """
)

event.listen(
    JobApplyClick.__table__,
    "after_create",
    DDL("CREATE SCHEMA IF NOT EXISTS metrics").execute_if(dialect="postgresql"),
)
event.listen(
    JobApplyClick.__table__,
    "after_create",
    _EMAIL_CLICKS_DAILY_VIEW.execute_if(dialect="postgresql"),
)
event.listen(
    JobApplyClick.__table__,
    "before_drop",
    DDL("DROP VIEW IF EXISTS metrics.email_clicks_daily").execute_if(
        dialect="postgresql"
    ),
)


class Admin(Base):
    __tablename__ = "admins"

    user_id = Column(
        Text,
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    created_at = Column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    granted_by = Column(
        Text,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )


class UserSubscription(Base):
    """A user's Stripe billing state: a 1:1 sidecar of ``users``.

    Only the Stripe webhook writes the subscription columns. The row is kept
    when Pro ends (``status='canceled'`` is a lifecycle state, P3) so the
    customer id is reused on a re-subscribe.
    """

    __tablename__ = "user_subscriptions"

    # RESTRICT (P4): a live Stripe subscription keeps charging after its user is
    # gone, so cancel in Stripe before deleting the user.
    user_id = Column(
        Text,
        ForeignKey("users.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    # Each UNIQUE is the index the webhook looks rows up by (P5).
    stripe_customer_id = Column(Text, nullable=False, unique=True)
    stripe_subscription_id = Column(Text, nullable=True, unique=True)
    # What the current subscription is for; entitlements.is_pro() decides access.
    plan = Column(Text, nullable=False, server_default=text("'free'"))
    # Stripe's status verbatim. No CHECK: a new Stripe status must not fail the webhook.
    status = Column(Text, nullable=True)
    current_period_end = Column(TIMESTAMP(timezone=True), nullable=True)
    cancel_at_period_end = Column(Boolean, nullable=False, server_default=text("false"))
    # Start of the past-due grace, from the failure event's Stripe time (AP4).
    past_due_since = Column(TIMESTAMP(timezone=True), nullable=True)
    created_at = Column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    # Kept current by the set_updated_at() trigger below (P2).
    updated_at = Column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "plan IN ('free', 'pro')", name="ck_user_subscriptions_plan"
        ),
    )


class StripeEvent(Base):
    """Append-only dedupe log of processed Stripe webhook events (P2: no updated_at)."""

    __tablename__ = "stripe_events"

    id = Column(BigInteger, primary_key=True)
    event_id = Column(Text, nullable=False, unique=True)
    type = Column(Text, nullable=False)
    created_at = Column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )


# Alembic does not autogenerate functions or triggers; mirrored here so
# create_all test schemas match the migration.
_SET_UPDATED_AT_FUNCTION = DDL(
    """
    CREATE OR REPLACE FUNCTION set_updated_at() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        NEW.updated_at = now();
        RETURN NEW;
    END;
    $$;
    """
)
_USER_SUBSCRIPTIONS_SET_UPDATED_AT_TRIGGER = DDL(
    """
    CREATE TRIGGER user_subscriptions_set_updated_at
        BEFORE UPDATE ON user_subscriptions
        FOR EACH ROW
        EXECUTE FUNCTION set_updated_at();
    """
)

event.listen(
    UserSubscription.__table__,
    "after_create",
    _SET_UPDATED_AT_FUNCTION.execute_if(dialect="postgresql"),
)
event.listen(
    UserSubscription.__table__,
    "after_create",
    _USER_SUBSCRIPTIONS_SET_UPDATED_AT_TRIGGER.execute_if(dialect="postgresql"),
)
event.listen(
    UserSubscription.__table__,
    "after_drop",
    DDL("DROP FUNCTION IF EXISTS set_updated_at()").execute_if(dialect="postgresql"),
)


class UserEnabledCompany(Base):
    __tablename__ = "user_enabled_companies"

    user_id = Column(
        Text,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    company_id = Column(Text, nullable=False)
    created_at = Column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        PrimaryKeyConstraint("user_id", "company_id"),
        Index("idx_user_enabled_companies_user_id", "user_id"),
    )


class UserSavedFilters(Base):
    """Scalar per-user saved filters (one row per user).

    Time windows are plain TEXT validated to the ``TimeWindow`` Literal at the
    Pydantic boundary (matches how ``job_listings.status`` stays TEXT and is
    validated in ``models``). ``locations`` is a JSONB array of canonical
    location strings shared by both the Recent and Trend pages; ``category``,
    ``level`` and ``subcategory`` are JSONB arrays of enrichment facet slugs,
    likewise shared by both pages.

    ``subcategory`` is SINGULAR, matching its ``category`` / ``level``
    siblings — the plural ``job_listings.enrichment_subcategories`` is the
    JOB-side field and means something different. Here ``[]`` means "no filter
    selected, show everything"; there ``'{}'`` means "evaluated, and no
    specialty applies".

    ``recent_active_keyword_list_id`` / ``trend_active_keyword_list_id`` are
    plain TEXT (NOT a FK) because they may hold the synthetic built-in id
    ``'builtin-swe'``, which has no row in ``user_keyword_lists``. Referential
    integrity to user lists is enforced in the service layer, and a list
    DELETE NULLs any pointer referencing it in the same transaction.
    """

    __tablename__ = "user_saved_filters"

    user_id = Column(
        Text,
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    recent_time_window = Column(Text, nullable=False, server_default=text("'3h'"))
    trend_time_window = Column(Text, nullable=False, server_default=text("'7d'"))
    locations = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    category = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    level = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    subcategory = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    # Company-category slugs (``company_categories.slug``) for the Recent page
    # only. SINGULAR like its siblings. ``[]`` means no filter. The PUT and the
    # onboarding POST keep the stored value when the key is ABSENT (the one
    # exception to full-replace); see ``saved_filters_service``.
    company_category = Column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    recent_active_keyword_list_id = Column(Text, nullable=True)
    trend_active_keyword_list_id = Column(Text, nullable=True)
    created_at = Column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at = Column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )


class UserKeywordList(Base):
    """One saved keyword list per row (one user owns many lists).

    ``id`` is an app-generated uuid4 hex (matching the TEXT-PK convention used
    elsewhere). ``tags`` is a JSONB array of ``{"text", "mode"}`` objects whose
    shape + caps are validated by Pydantic on write. The built-in "Software
    Engineering" list is NOT stored here — it is synthesized server-side and its
    name is reserved case-insensitively against this table's unique index.
    """

    __tablename__ = "user_keyword_lists"

    id = Column(Text, primary_key=True)
    user_id = Column(
        Text,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    name = Column(Text, nullable=False)
    tags = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    position = Column(Integer, nullable=False, server_default=text("0"))
    created_at = Column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at = Column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index("idx_user_keyword_lists_user_id", "user_id"),
        # Case-insensitive uniqueness of list name per user. Functional
        # expression index on lower(name); the service pre-checks for a clean
        # 409 and catches the UniqueViolation as a backstop.
        Index(
            "uq_user_keyword_lists_user_name",
            "user_id",
            text("lower(name)"),
            unique=True,
        ),
    )


class Feature(Base):
    __tablename__ = "features"

    id = Column(Text, primary_key=True)
    title = Column(Text, nullable=False)
    description = Column(Text, nullable=False)
    created_at = Column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    # NULL = still an upcoming/candidate feature; non-null = shipped, and the
    # timestamp doubles as the "shipped on" date used to order the completed list.
    completed_at = Column(TIMESTAMP(timezone=True), nullable=True)


class FeatureUpvote(Base):
    __tablename__ = "feature_upvotes"

    feature_id = Column(
        Text,
        ForeignKey("features.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id = Column(
        Text,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    created_at = Column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        PrimaryKeyConstraint("feature_id", "user_id"),
        Index("idx_feature_upvotes_feature_id", "feature_id"),
        Index("idx_feature_upvotes_user_id", "user_id"),
    )


class AppSetting(Base):
    """One row per runtime-tunable application setting. Key/value, JSONB value.

    SEED POLICY: **NO SEED ROW.** An absent key means the code default.

    That is the whole design, and it is deliberate: a fresh database, a flag an
    admin deleted, and a rolled-back migration then all behave identically, and
    the reader can never 500 on a missing row. A seeded row would make "no row"
    an anomalous state that some code path has to handle, and the handling would
    be wrong somewhere.

    The set of legal keys is an ALLOWLIST IN CODE (`services/app_settings.py`'s
    `_SETTING_SPECS`), never in the DDL — a new setting must not need a
    migration. `updated_by` carries the admin email from the JWT claim,
    mirroring `JobEnrichment.human_corrected_by`.

    No indexes: the table holds single-digit rows and every read is by primary
    key or a full scan of all of them.
    """

    __tablename__ = "app_settings"

    key = Column(Text, primary_key=True)
    value = Column(JSONB, nullable=False)
    updated_at = Column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    updated_by = Column(Text, nullable=True)          # admin email (JWT claim)


class Feedback(Base):
    __tablename__ = "feedback"

    id = Column(Text, primary_key=True)
    message = Column(Text, nullable=False)
    # Nullable FK so anonymous submissions are allowed; SET NULL keeps the
    # feedback row (and its email/display_name snapshot) after a user is deleted.
    user_id = Column(
        Text,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    # Point-in-time snapshots of who submitted this, as they were AT submit time.
    # Kept independent of the live users row so the admin view stays stable after
    # an email change or account deletion (FK goes NULL, snapshot stays).
    user_email = Column(Text, nullable=True)
    display_name = Column(Text, nullable=True)
    created_at = Column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index("idx_feedback_user_id", "user_id"),
        Index("idx_feedback_created_at", "created_at"),
    )


class Company(Base):
    __tablename__ = "companies"

    id = Column(Text, primary_key=True)
    display_name = Column(Text, nullable=False)
    ats = Column(Text, nullable=False)
    board_token = Column(Text, nullable=False)
    enabled = Column(Boolean, nullable=False, server_default=text("true"))
    # Per-ATS configuration that doesn't fit in scalar columns. Eightfold rows
    # carry ``{tenant_host, domain}``; Workday rows carry
    # ``{base_url, tenant_slug, career_site_slug, default_facets?}``. The column
    # name is a frozen contract — Eightfold seeded it in migration
    # ``08e719b2aa03`` and Workday's seed migration reuses it. Empty
    # ``{}``::jsonb default keeps Greenhouse + Ashby + Lever + Gem rows
    # unaffected.
    provider_config = Column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    # Curated directory content for the public "Curated Companies" page. Both
    # nullable — a company added without a profile still lists (the page omits
    # the missing line). Populated idempotently on startup from the committed
    # ``data/company_profiles.json`` by ``services.companies_seed`` (that JSON
    # is the source of truth, re-applied each boot).
    blurb = Column(Text, nullable=True)
    accomplishment = Column(Text, nullable=True)
    created_at = Column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    # --- Custom company sources (E7) -------------------------------------
    # Every column here is nullable-or-defaulted so the ALTER TABLE stays
    # catalog-only and never rewrites this table (2026-04-18 volume incident).
    #
    # ``visibility`` partitions the row into the public curated directory
    # ('public', the server default so every existing row is unaffected) or a
    # single user's private board ('user'). It is the load-bearing predicate for
    # the three visibility leaks — the public /api/jobs read, the /api/companies
    # directory, and the auto-enroll UNION all exclude 'user' rows, and the six
    # ATS fan-outs only pick up 'public' rows.
    visibility = Column(
        Text, nullable=False, server_default=text("'public'")
    )  # 'public' | 'user'
    # Nightly cadence for a custom company (hours). NULL = legacy 30-min ATS cron
    # company (the six public fan-outs), which do not read this column.
    cadence_hours = Column(Integer, nullable=True)
    # When the custom-company claim task should next defer a fetch. NULL for
    # legacy cron companies. The */15 claimer selects rows whose next_run_at has
    # passed with FOR UPDATE SKIP LOCKED.
    next_run_at = Column(TIMESTAMP(timezone=True), nullable=True)
    # Set on the first VERIFIED harvest (Phase 2+); used to shade the pre-tracking
    # seed bucket on the trend page. NULL until then.
    tracking_started_at = Column(TIMESTAMP(timezone=True), nullable=True)
    # 'healthy' | 'unverified' | 'quarantined' | 'refused'. NULL for legacy
    # cron companies. A Phase-1 custom company is created 'unverified' (no oracle
    # exists yet, so nothing it harvests can ever be proven complete).
    health_state = Column(Text, nullable=True)
    last_success_at = Column(TIMESTAMP(timezone=True), nullable=True)
    consecutive_failures = Column(
        Integer, nullable=False, server_default=text("0")
    )
    # THE OWNER'S OWN NAME FOR THEIR PRIVATE BOARD — NULL means "we never renamed
    # it", which is every row that exists today and every public row forever.
    #
    # It is a SECOND column rather than a flag on ``display_name`` for one reason:
    # ``display_name`` is written by more than one thing. Discovery derives it from
    # the URL on the add, ``_promote_to_tracked`` rewrites it every time discovery
    # ACCEPTS the board, and ``restart_refused_discovery`` rewrites it on the retry
    # of a refused board. A boolean would mean every one of those (and every one
    # written later) has to remember a ``CASE WHEN`` guard, and the first one that
    # forgets silently reverts a user's rename. Nothing can clobber a name it does
    # not write, so the guard is structural instead of remembered.
    #
    # Readers resolve ``COALESCE(user_display_name, display_name)`` — spelled once,
    # as ``custom_companies_service.EFFECTIVE_DISPLAY_NAME_SQL``. Keeping the
    # derived name alive also means re-discovery keeps refreshing it underneath,
    # so clearing an override would yield the CURRENT derivation rather than the
    # one from the day the board was added.
    user_display_name = Column(Text, nullable=True)

    __table_args__ = (
        Index("ix_companies_ats_enabled", "ats", "enabled"),
        # Partial index: only the handful of private 'user' rows are indexed, so
        # the leak-guard NOT EXISTS probes (and the custom-company claimer's
        # visibility filter) stay cheap without carrying every 'public' row.
        Index(
            "ix_companies_visibility",
            "visibility",
            postgresql_where=text("visibility <> 'public'"),
        ),
    )


class CompanyCategory(Base):
    """One company category ("Big Tech", "YC Alumni", ...) for the Recent filter.

    Seeded on every boot from ``data/company_categories.json`` by
    ``services.company_categories`` (the file is the source of truth; the
    migration ships the table empty). ``sort_order`` is the category's index
    in that file, which is also the display order.
    """

    __tablename__ = "company_categories"

    slug = Column(Text, primary_key=True)                 # 'big_tech', ...
    label = Column(Text, nullable=False)                  # 'Big Tech'
    definition = Column(Text, nullable=False)             # the membership rule
    sort_order = Column(Integer, nullable=False, server_default=text("0"))


class CompanyCategoryMember(Base):
    """One company in one category. A company can be in several.

    ``company_id`` is a SOFT link to ``companies.id`` (no FK), like the other
    roster links: ``companies`` is truncated freely in tests and the seed must
    not depend on its order. ``position`` is the company's index in the
    category's ``companyIds`` list (0 = most recognizable, shown first on the
    landing card). No extra index: about 470 rows.
    """

    __tablename__ = "company_category_members"

    category_slug = Column(
        Text,
        ForeignKey("company_categories.slug", ondelete="CASCADE"),
        nullable=False,
    )
    company_id = Column(Text, nullable=False)
    position = Column(Integer, nullable=False)

    __table_args__ = (PrimaryKeyConstraint("category_slug", "company_id"),)


class UserCompany(Base):
    """Ownership link: which user privately tracks which custom company.

    Deliberately NOT ``user_enabled_companies``. That table is a soft
    allow-list where ZERO rows means "see everything"; reusing it for private
    ownership would make a user with no explicit selections an owner of every
    custom company. This table is the opposite — a row is an explicit,
    per-(user, company) grant, and its absence is "not yours".

    ``canonical_source_key`` (``f"{ats}:{token}"``) makes re-adding the same
    board idempotent per user via the UNIQUE constraint: two different users who
    add the same board get two DISTINCT company rows (and two ``custom:<id>``
    source_ids), but one user re-adding it resolves to their existing row.
    """

    __tablename__ = "user_companies"

    user_id = Column(
        Text,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    # Soft link (house style — no FK): companies is truncated freely in tests and
    # the ownership row's lifecycle is managed explicitly by the delete endpoint.
    company_id = Column(Text, nullable=False)
    canonical_source_key = Column(Text, nullable=False)  # f"{ats}:{token}"
    created_at = Column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        PrimaryKeyConstraint("user_id", "company_id"),
        # Idempotent re-adds: one user cannot own the same board twice.
        UniqueConstraint(
            "user_id", "canonical_source_key", name="uq_user_companies_source_key"
        ),
        Index("idx_user_companies_company_id", "company_id"),
    )


class CompanyScript(Base):
    """The stored replay script for a company — DATA, validated on write & read.

    Phase 1 stores a single-primitive script:
    ``{"kind": "ats_client", "provider": <ats>, "token": <board_token>}`` with
    ``transport='ats_client'`` and ``oracle_kind='none'``. Later phases store the
    closed-vocabulary primitive lists (fetch/paginate/extract/assert/oracle …);
    the columns here are the frozen contract those phases extend.

    ``oracle_kind='none'`` is what makes every Phase-1 harvest UNVERIFIED: with
    no completeness oracle, no run can prove it saw the whole board, so nothing
    ever closes. That is the safe default, not a gap.
    """

    __tablename__ = "company_scripts"

    company_id = Column(Text, primary_key=True)
    script = Column(JSONB, nullable=False)
    script_version = Column(Integer, nullable=False)
    transport = Column(Text, nullable=False)   # 'ats_client' | 'page_fetch' | ...
    oracle_kind = Column(Text, nullable=False)  # 'none' (P1) | 'facet_sum' | ...
    created_at = Column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at = Column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )


class CompanyHarvest(Base):
    """Per-run evidence for a custom-company harvest.

    One row per leaf-task run. Makes a wrong board match — or a run that landed
    UNVERIFIED — diagnosable weeks later without replaying anything: the verdict,
    the reason, how many records came back, and (Phase 2+) the oracle totals and
    completeness signals that the verdict was computed from.
    """

    __tablename__ = "company_harvests"

    id = Column(BigInteger, primary_key=True)
    company_id = Column(Text, nullable=False)
    run_id = Column(Text, nullable=False)
    started_at = Column(TIMESTAMP(timezone=True), nullable=False)
    completed_at = Column(TIMESTAMP(timezone=True), nullable=True)
    verdict = Column(Text, nullable=False)       # 'VERIFIED'|'UNVERIFIED'|'FAILED'
    verdict_reason = Column(Text, nullable=True)
    records_harvested = Column(Integer, nullable=False, server_default=text("0"))
    declared_total = Column(Integer, nullable=True)
    oracle_total = Column(Integer, nullable=True)
    oracle_kind = Column(Text, nullable=False)
    cap_hit = Column(Boolean, nullable=False, server_default=text("false"))
    page_advance_ok = Column(Boolean, nullable=True)
    id_dedup_dropped = Column(Integer, nullable=False, server_default=text("0"))
    tolerance_used = Column(Float, nullable=False, server_default=text("0"))

    __table_args__ = (
        # Plain ASC composite btree — Postgres serves the "most recent N harvests
        # for this company" probe (ORDER BY started_at DESC LIMIT n) with a
        # backward scan, so no DESC index is needed and autogenerate round-trips
        # the definition exactly (mirrors idx_scrape_runs_company_started_at).
        Index(
            "idx_company_harvests_company_started_at", "company_id", "started_at"
        ),
    )


class CompanyAddAttempt(Base):
    """Audit of every add attempt, including refusals (owner decision D4).

    Append-only. Records the URL a user pasted, what it resolved to (or why it
    did not), and the terminal outcome ('added' | 'unsupported' | 'empty' |
    'probe_failed'). ``user_id`` is a soft link (no FK) so the audit trail
    survives a user deletion — an add attempt is a fact about what happened, not
    a piece of the user's profile.
    """

    __tablename__ = "company_add_attempts"

    id = Column(BigInteger, primary_key=True)
    user_id = Column(Text, nullable=False)
    submitted_url = Column(Text, nullable=False)
    normalized_url = Column(Text, nullable=True)
    outcome = Column(Text, nullable=False)
    error_detail = Column(Text, nullable=True)
    resolved_ats = Column(Text, nullable=True)
    board_token = Column(Text, nullable=True)
    company_id = Column(Text, nullable=True)
    created_at = Column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index("idx_company_add_attempts_user_id", "user_id"),
    )


class WorkerHeartbeat(Base):
    """Tick row written by the heartbeat periodic task every 5 minutes.

    Independent of `procrastinate_events` so a sick connector that breaks
    event-writes (but leaves the worker's periodic scheduler alive) still
    surfaces a freshness signal via /health/worker. The table is kept tiny
    by a separate cleanup periodic task that prunes rows older than 24h.
    """

    __tablename__ = "worker_heartbeats"

    id = Column(Integer, primary_key=True, autoincrement=True)
    at = Column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    # Which worker lane wrote this tick: 'bulk' or 'interactive'. There are two
    # workers (see `_BULK_QUEUES` / `_INTERACTIVE_QUEUES` in api.main), and one
    # can die while the other stays healthy. With a single undifferentiated
    # stream, /health/worker would have stayed green on the survivor's ticks and
    # the dead lane would have gone unnoticed — which is precisely how a dead
    # worker went unnoticed for 14 hours on 2026-08-26. Server default 'bulk' so
    # rows written by an older deploy mid-rollout are attributed correctly.
    lane = Column(Text, nullable=False, server_default="bulk")

    __table_args__ = (
        # Plain ASC btree — Postgres' planner uses it for both
        # `MAX(at)` (the /health/worker probe) and
        # `at < now() - interval '24h'` (the cleanup task) with a
        # forward or backward scan. No DESC needed.
        Index("idx_worker_heartbeats_at", "at"),
        # Per-lane freshness for /health/worker's
        # `MAX(at) FILTER (WHERE lane = ...)`.
        Index("idx_worker_heartbeats_lane_at", "lane", "at"),
    )


class Location(Base):
    __tablename__ = "locations"

    id = Column(Integer, primary_key=True)
    canonical_name = Column(Text, nullable=False)        # "San Francisco, CA, US"
    kind = Column(Text, nullable=False)                  # 'city'|'region'|'country'|'remote'
    city = Column(Text, nullable=True)                   # always NULL for kind='remote'
    region = Column(Text, nullable=True)                 # may scope a remote (e.g. 'AZ')
    country = Column(Text, nullable=True)                # may scope a remote (e.g. 'US')
    remote_scope = Column(Text, nullable=True)           # NULL|'global'|'us'|'eu'|country code
    lat = Column(Float, nullable=True)                   # NULL in v1 (Decision #7)
    lng = Column(Float, nullable=True)                   # NULL in v1
    created_at = Column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        # remote_scope intentionally part of the uniqueness key (Decision #6).
        UniqueConstraint(
            "kind", "city", "region", "country", "remote_scope",
            name="uq_locations_canonical",
            postgresql_nulls_not_distinct=True,
        ),
    )


class LocationAlias(Base):
    __tablename__ = "location_aliases"

    raw_text = Column(Text, primary_key=True)            # pre-normalized cache key
    source = Column(Text, nullable=False)                # 'llm'|'manual' (manual wins; Decision #10)
    confidence = Column(Float, nullable=True)
    created_at = Column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )


class AliasLocation(Base):
    # join: one alias -> 1..N canonical locations, ordered by `position`.
    __tablename__ = "alias_locations"

    raw_text = Column(
        Text,
        ForeignKey("location_aliases.raw_text", ondelete="CASCADE"),
        primary_key=True,
    )
    normalized_location_id = Column(
        Integer, ForeignKey("locations.id"), primary_key=True
    )
    position = Column(Integer, nullable=False)           # order within the raw string


class JobLocation(Base):
    # job <-> canonical location join (Decision #5: keyed by job alone).
    #
    # NOTE: job_listing_id has NO database FK. job_listings' PK is the COMPOSITE
    # (source_id, id) and there is no UNIQUE/PK constraint on `id` alone, so a
    # single-column FK to job_listings(id) is invalid Postgres. We key
    # job_locations by job_listing_id alone (matches the plan's worked examples
    # and lets Units 5/8 operate with just job_id) and enforce integrity at the
    # application layer. job_listings.id is globally unique in practice
    # (verified: 0 collisions across 44,666 prod rows). normalized_location_id
    # keeps a real FK because locations.id is a single-column PK.
    __tablename__ = "job_locations"

    job_listing_id = Column(Text, nullable=False)
    normalized_location_id = Column(
        Integer, ForeignKey("locations.id"), nullable=False
    )
    is_primary = Column(Boolean, nullable=False, server_default=text("false"))

    __table_args__ = (
        PrimaryKeyConstraint("job_listing_id", "normalized_location_id"),
        Index("idx_job_locations_job_listing_id", "job_listing_id"),
        # Standalone index on the semijoin key used by the open_only
        # location-search path (saved_filters_service.search_locations): the
        # EXISTS subquery filters job_locations by normalized_location_id. The
        # PK leads with job_listing_id, so it can't serve this probe — without
        # this index the open_only path seq-scans the ~54k-row table.
        Index("idx_job_locations_norm_loc", "normalized_location_id"),
    )


class JobCategory(Base):
    # Tiny seeded dimension for the enrichment category facet. Gives display
    # labels + ordering + a real FK target for job_listings.enrichment_category
    # (so the taxonomy is DB-enforced, not just a code convention).
    __tablename__ = "job_categories"

    slug = Column(Text, primary_key=True)                 # 'software_engineering', ...
    label = Column(Text, nullable=False)                  # 'Software Engineering'
    sort_order = Column(Integer, nullable=False, server_default=text("0"))


class JobSubcategory(Base):
    # Tiny seeded dimension for the subcategory facet — display labels,
    # ordering, and the grouping edge the dropdown renders as a tree.
    #
    # `parent_slug` is a real FK onto job_categories.slug: the category the
    # row belongs to (SWE, Hardware, Design, Growth or Business Ops; must match
    # `enrichment_writer.SUBCATEGORIES_BY_CATEGORY`). NOTE the collision of
    # meaning with JobLevel.parent_slug: there it is a FILTER-EXPANSION edge
    # (new_grad expands to entry); here it is purely a GROUPING edge and must
    # never be fed into the level-expansion builder.
    #
    # Deliberately NOT indexed on parent_slug: 42 rows.
    #
    # PHASE 1 SHIPS THIS TABLE EMPTY. Its only consumer is get_facets -> the
    # public dropdown, which the SPA caches for an hour, so seeding it IS the
    # user-visible publish and ships with the UI (SCHEMA-7). An empty dimension
    # makes the day-one "every checkbox returns No jobs found" failure
    # structurally impossible rather than flag-dependent.
    __tablename__ = "job_subcategories"

    slug = Column(Text, primary_key=True)                 # 'backend', 'ai_engineering', ...
    label = Column(Text, nullable=False)                  # 'Backend'
    parent_slug = Column(
        Text, ForeignKey("job_categories.slug"), nullable=False
    )                                                     # e.g. 'software_engineering'
    sort_order = Column(Integer, nullable=False, server_default=text("0"))


class JobLevel(Base):
    # Tiny seeded dimension for the leveling facet. `parent_slug` encodes the
    # hierarchy — the whole system's load-bearing case is new_grad -> entry, so
    # the "entry" filter can expand to {entry, new_grad} from data, not code.
    __tablename__ = "job_levels"

    slug = Column(Text, primary_key=True)                 # 'new_grad','entry','mid',...
    label = Column(Text, nullable=False)
    rank = Column(Integer, nullable=False)                # ordering (new_grad=0 ... manager=5)
    parent_slug = Column(Text, ForeignKey("job_levels.slug"), nullable=True)  # new_grad -> entry


class JobTag(Base):
    # Many-to-many free-form tags. Carries source_id so the key is the COMPOSITE
    # (source_id, job_listing_id, tag): job_listings' PK is (source_id, id) and
    # `id` is NOT globally unique, so keying on job_listing_id alone could
    # clobber/collapse a different source's tags once two sources share an id.
    # Still no FK (the composite PK on job_listings blocks a single-col FK) —
    # integrity at the app layer. Indexed on `tag` for reverse lookup
    # ("all jobs tagged go").
    __tablename__ = "job_tags"

    source_id = Column(Text, nullable=False)
    job_listing_id = Column(Text, nullable=False)
    tag = Column(Text, nullable=False)

    __table_args__ = (
        PrimaryKeyConstraint("source_id", "job_listing_id", "tag"),
        Index("idx_job_tags_tag", "tag"),
        # Serves the keyword filter behind GET /api/jobs/search. That predicate
        # (`_KEYWORD_PREDICATE` in api/services/job_search.py) matched
        # `t.tag ILIKE '%term%'` when this was added (a whole-word `t.tag ~*
        # '\yterm\y'` now, served the same way), and a LEADING wildcard is unservable by the
        # plain btree above — so before this index every keyword term cost one
        # FULL scan of job_tags, de-correlated by the planner into a hashed
        # SubPlan and therefore INDEPENDENT of the page LIMIT. Page 1 pays the
        # predicate twice (the page query and `get_search_counts`' filtered
        # total), on one pooled connection against DB_POOL_TIMEOUT=5s.
        #
        # GIN + gin_trgm_ops rather than a btree variant: trigram is the only
        # index class Postgres can consult for a leading-wildcard ILIKE. Measured
        # at prod scale (76,030 listings / 111,831 tags), the six-term built-in
        # "Software Engineering" list goes from six Seq Scans on job_tags to six
        # Bitmap Index Scans on this index — see migration 536c1cddcd28 for the
        # full before/after table.
        #
        # KNOWN BLIND SPOT, kept here because a future reader will hit it: a term
        # SHORTER THAN THREE CHARACTERS yields no complete trigram, so pg_trgm
        # can extract no index key and the planner correctly falls back to the
        # Seq Scan. `go`, `ai` and `ml` are all real, popular tags. Those terms
        # cost exactly what they cost today; this index neither helps nor hurts
        # them.
        Index(
            "idx_job_tags_tag_trgm",
            "tag",
            postgresql_using="gin",
            postgresql_ops={"tag": "gin_trgm_ops"},
        ),
    )


# --- pg_trgm, as model metadata -------------------------------------------
# Same contract as the job_freshness sync trigger further up this file:
# migration 536c1cddcd28
# installs the extension on the prod deploy path, and this `before_create` hook
# installs it on the create_all-based test/parity bootstrap (api/tests/conftest.py
# and scripts/tests/conftest.py create_all + stamp rather than running migration
# bodies). Without it, create_all would reach `idx_job_tags_tag_trgm` and fail
# with `operator class "gin_trgm_ops" does not exist`, because the operator class
# ships WITH the extension rather than with core.
#
# `before_create` on the specific tables that carry a gin_trgm_ops index, not on
# the whole metadata: the operator class only has to exist by the time those
# tables' indexes are emitted, and hanging it off the tables that need it keeps
# the dependency visible at the point of use. As of Perf Wave 2 there are TWO —
# `job_tags` (idx_job_tags_tag_trgm) and `job_listings`
# (idx_job_listings_search_text_trgm) — and create_all emits them in metadata
# order, so the hook is registered on BOTH: whichever table is created first
# installs the extension and the other's `CREATE EXTENSION IF NOT EXISTS` is a
# harmless no-op. Registering on only one would fail create_all with
# `operator class "gin_trgm_ops" does not exist` whenever that table happened to
# be built second.
#
# WITH SCHEMA public, explicitly. A bare CREATE EXTENSION lands in the first
# entry of search_path, which under PYTEST_SCHEMA is the per-module `test_<hex>`
# schema — and that schema is dropped CASCADE at module teardown, which would
# take gin_trgm_ops down with it and break every later module in the session.
# The test fixtures pin `search_path TO "test_<hex>", public`, so public is
# reachable from the test schema; in prod public IS the schema.
_PG_TRGM_EXTENSION = DDL("CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public")

event.listen(
    JobTag.__table__,
    "before_create",
    _PG_TRGM_EXTENSION.execute_if(dialect="postgresql"),
)
event.listen(
    JobListing.__table__,
    "before_create",
    _PG_TRGM_EXTENSION.execute_if(dialect="postgresql"),
)


class JobEnrichment(Base):
    # 1:1 side table holding the heavy / audit payload so the hot job_listings
    # tuple stays narrow. Keyed by the COMPOSITE (source_id, job_listing_id) —
    # job_listings' PK is (source_id, id) and `id` is NOT globally unique, so
    # keying on job_listing_id alone could clobber a different source's row once
    # two sources share an id. Still no FK (composite PK blocks a single-col FK);
    # integrity at the app layer. Written by the enrichment callback; the
    # filterable facets (category/level/status) live as columns on job_listings,
    # not here.
    __tablename__ = "job_enrichment"

    source_id = Column(Text, nullable=False)
    job_listing_id = Column(Text, nullable=False)
    clean_description = Column(Text, nullable=True)
    classify_confidence = Column(Float, nullable=True)
    classify_reasoning = Column(Text, nullable=True)
    # Mirrors classify_confidence, for the subcategory decision specifically.
    # Separate because the two are produced by different passes (the live
    # classify tick vs the Tier-2 backfill drain) and a single number could
    # not be read as "how sure are we about the specialty".
    subcategory_confidence = Column(Float, nullable=True)
    taxonomy_version = Column(Text, nullable=True)        # provenance for manual re-enrich
    judged = Column(Boolean, nullable=False, server_default=text("false"))
    judge_passed = Column(Boolean, nullable=True)         # NULL not judged | true | false(corrected)
    judge_confidence = Column(Float, nullable=True)
    judge_notes = Column(Text, nullable=True)
    needs_human = Column(Boolean, nullable=False, server_default=text("false"))
    enriched_at = Column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now())
    # Human correction provenance (admin needs-human queue). While
    # human_corrected_at is set, apply_result refuses to overwrite this row's
    # facets — a human label always outlives a later automated re-write; only an
    # explicit admin re-enrich (which clears these) reopens the row to the agent.
    human_corrected_at = Column(TIMESTAMP(timezone=True), nullable=True)
    human_corrected_by = Column(Text, nullable=True)      # admin email (JWT claim)
    # The human's verdict, distinct from the judge's (judged/judge_passed): what
    # the reviewer decided when they resolved a needs-human row. NULL = not yet
    # reviewed | 'corrected' (labels were wrong, human fixed them) |
    # 'confirmed_correct' (row was flagged but the human validated the AI's
    # proposal as-is). Both decisions stamp human_corrected_at (the lock); this
    # column is what lets the learning feed tell a fix from a validated raise.
    human_decision = Column(Text, nullable=True)

    __table_args__ = (
        PrimaryKeyConstraint("source_id", "job_listing_id"),
        Index("idx_job_enrichment_needs_human", "needs_human"),
    )


class EnrichmentTick(Base):
    # One row per enrichment run, recorded by the Decider task through
    # record_tick() (best-effort, idempotent on tick_uuid): per-stage latency,
    # throughput and counters for the admin page. Rows from before 2026-11-29
    # came from the retired laptop enricher. Counters are real columns (not
    # JSONB) so the admin charts can aggregate in SQL; the free-shape payloads
    # (knobs, stage timings, scorecard) stay JSONB.
    __tablename__ = "enrichment_ticks"

    id = Column(Integer, primary_key=True)                # autoincrement surrogate
    tick_uuid = Column(Text, nullable=False)              # idempotency key
    started_at = Column(TIMESTAMP(timezone=True), nullable=False)
    ended_at = Column(TIMESTAMP(timezone=True), nullable=True)
    status = Column(Text, nullable=False)                 # 'ok' | 'error' | 'running'
    notes = Column(Text, nullable=True)
    claimed = Column(Integer, nullable=False, server_default=text("0"))
    cleaned = Column(Integer, nullable=False, server_default=text("0"))
    classified = Column(Integer, nullable=False, server_default=text("0"))
    judged = Column(Integer, nullable=False, server_default=text("0"))
    corrected = Column(Integer, nullable=False, server_default=text("0"))
    needs_human = Column(Integer, nullable=False, server_default=text("0"))
    sent = Column(Integer, nullable=False, server_default=text("0"))
    errors = Column(Integer, nullable=False, server_default=text("0"))
    nulled_facets = Column(Integer, nullable=False, server_default=text("0"))
    duration_s = Column(Float, nullable=True)
    taxonomy_version = Column(Text, nullable=True)
    knobs = Column(JSONB, nullable=True)                  # runtime config snapshot
    stage_timings = Column(JSONB, nullable=True)          # [{stage, ms, items, retries}]
    heartbeat_age_s = Column(Float, nullable=True)
    scorecard = Column(JSONB, nullable=True)              # latest eval scorecard (only when new)
    enricher_version = Column(Text, nullable=True)
    drift_suspected = Column(Boolean, nullable=False, server_default=text("false"))
    received_at = Column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("tick_uuid", name="uq_enrichment_ticks_tick_uuid"),
        Index("idx_enrichment_ticks_started_at", "started_at"),
    )
