"""Unit tests for the Workday fetch + transform service."""

from __future__ import annotations

import asyncio
import logging
import ssl
from datetime import datetime, timezone
from typing import Any

import httpx
import pytest

from api.services import workday_client
from api.services.workday_client import (
    SOURCE_ID,
    WorkdayBlockedError,
    WorkdayRateLimitedError,
    WORKDAY_MAX_PAGES,
    WORKDAY_PAGE_SIZE,
    _parse_workday_date,
    _validate_provider_config,
    fetch_jobs,
    read_locations,
    transform_to_job_listings,
    workday_http_client,
)

pytestmark = pytest.mark.asyncio


PROVIDER_CONFIG_NVIDIA: dict[str, Any] = {
    "base_url": "https://nvidia.wd5.myworkdayjobs.com",
    "tenant_slug": "nvidia",
    "career_site_slug": "NVIDIAExternalCareerSite",
    "default_facets": {
        "locationHierarchy1": ["2fcb99c455831013ea52fb338f2932d8"],
    },
}

PROVIDER_CONFIG_SLACK: dict[str, Any] = {
    "base_url": "https://salesforce.wd12.myworkdayjobs.com",
    "tenant_slug": "salesforce",
    "career_site_slug": "Slack",
}


def _instant(value: str) -> datetime:
    """An ISO string as the moment it names, ignoring how it is spelled."""
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def _job(idx: int, **overrides: Any) -> dict[str, Any]:
    base = {
        "title": f"Software Engineer {idx}",
        "externalPath": f"/job/US-CA-Santa-Clara/Software-Engineer-{idx}_JR{idx:04d}",
        "locationsText": "Santa Clara, CA",
        "postedOn": "Posted Today",
        "bulletFields": [f"JR{idx:04d}"],
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# fetch_jobs — POST + pagination
# ---------------------------------------------------------------------------

class TestFetchJobsPagination:
    async def test_single_page_under_limit_returns_all_jobs(self) -> None:
        """Total = 5, all returned in one page → no second call."""
        call_count = {"n": 0}

        def handler(req: httpx.Request) -> httpx.Response:
            call_count["n"] += 1
            body = req.read()
            # POST body must contain limit/offset/searchText/appliedFacets.
            import json
            parsed = json.loads(body)
            assert parsed["limit"] == WORKDAY_PAGE_SIZE
            assert parsed["offset"] == 0
            assert parsed["searchText"] == ""
            assert parsed["appliedFacets"] == PROVIDER_CONFIG_NVIDIA["default_facets"]
            jobs = [_job(i) for i in range(5)]
            return httpx.Response(200, json={"total": 5, "jobPostings": jobs})

        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http:
            result = await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)

        assert len(result) == 5
        assert call_count["n"] == 1

    async def test_multi_page_paginates_until_total_reached(self) -> None:
        """Total = 25 in pages of 20 → two calls (offset 0, then 20)."""
        offsets_seen: list[int] = []

        def handler(req: httpx.Request) -> httpx.Response:
            import json
            parsed = json.loads(req.read())
            offset = parsed["offset"]
            offsets_seen.append(offset)
            if offset == 0:
                jobs = [_job(i) for i in range(20)]
            elif offset == 20:
                jobs = [_job(20 + i) for i in range(5)]
            else:
                pytest.fail(f"unexpected offset {offset}")
            return httpx.Response(200, json={"total": 25, "jobPostings": jobs})

        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http:
            result = await fetch_jobs(PROVIDER_CONFIG_SLACK, http)

        assert len(result) == 25
        assert offsets_seen == [0, 20]

    async def test_empty_first_page_stops_immediately(self) -> None:
        """Total=0, empty page → return []."""
        call_count = {"n": 0}

        def handler(req: httpx.Request) -> httpx.Response:
            call_count["n"] += 1
            return httpx.Response(200, json={"total": 0, "jobPostings": []})

        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http:
            result = await fetch_jobs(PROVIDER_CONFIG_SLACK, http)

        assert result == []
        assert call_count["n"] == 1

    async def test_default_facets_absent_sends_empty_object(self) -> None:
        """Companies without default_facets POST appliedFacets={}."""
        captured: dict[str, Any] = {}

        def handler(req: httpx.Request) -> httpx.Response:
            import json
            captured["body"] = json.loads(req.read())
            return httpx.Response(200, json={"total": 0, "jobPostings": []})

        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http:
            await fetch_jobs(PROVIDER_CONFIG_SLACK, http)

        assert captured["body"]["appliedFacets"] == {}

    async def test_cap_breach_logs_error_and_returns_partial(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Total >> cap × page_size → stop at cap, ERROR log, return partial.

        The cap is a backstop; it must not raise. The caller still
        records a normal scrape_runs row (the pagination ceiling isn't
        an "error" in the retryable sense — just a "look at this" signal).
        """
        import logging

        def handler(req: httpx.Request) -> httpx.Response:
            # Always return a non-empty page so we keep paginating until
            # the cap stops us.
            import json
            parsed = json.loads(req.read())
            offset = parsed["offset"]
            jobs = [_job(offset + i) for i in range(WORKDAY_PAGE_SIZE)]
            # Claim a giant total so the loop wants to keep going.
            return httpx.Response(
                200,
                json={
                    "total": WORKDAY_MAX_PAGES * WORKDAY_PAGE_SIZE * 10,
                    "jobPostings": jobs,
                },
            )

        transport = httpx.MockTransport(handler)
        with caplog.at_level(logging.ERROR, logger="api.services.workday_client"):
            async with httpx.AsyncClient(transport=transport) as http:
                result = await fetch_jobs(PROVIDER_CONFIG_SLACK, http)

        assert len(result) == WORKDAY_MAX_PAGES * WORKDAY_PAGE_SIZE
        cap_errors = [
            r for r in caplog.records
            if "pagination cap hit" in r.getMessage()
        ]
        assert len(cap_errors) == 1, (
            f"expected exactly one ERROR for cap-breach, got {len(cap_errors)}"
        )

    async def test_http_error_raises(self) -> None:
        def handler(req: httpx.Request) -> httpx.Response:
            return httpx.Response(503, text="Workday Down")

        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http:
            with pytest.raises(httpx.HTTPStatusError):
                await fetch_jobs(PROVIDER_CONFIG_SLACK, http)

    async def test_missing_jobPostings_raises_value_error(self) -> None:
        def handler(req: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"total": 0})  # no jobPostings

        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http:
            with pytest.raises(ValueError, match="jobPostings"):
                await fetch_jobs(PROVIDER_CONFIG_SLACK, http)

    async def test_missing_total_raises_value_error(self) -> None:
        def handler(req: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"jobPostings": []})  # no total

        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http:
            with pytest.raises(ValueError, match="'total'"):
                await fetch_jobs(PROVIDER_CONFIG_SLACK, http)

    async def test_non_dict_payload_raises_value_error(self) -> None:
        def handler(req: httpx.Request) -> httpx.Response:
            # Some misconfigured tenant might return an array root.
            return httpx.Response(200, json=[])

        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http:
            with pytest.raises(ValueError, match="not a dict"):
                await fetch_jobs(PROVIDER_CONFIG_SLACK, http)


class TestValidateProviderConfig:
    def test_valid_config_does_not_raise(self) -> None:
        _validate_provider_config(PROVIDER_CONFIG_NVIDIA)
        _validate_provider_config(PROVIDER_CONFIG_SLACK)

    @pytest.mark.parametrize("missing_key", ["base_url", "tenant_slug", "career_site_slug"])
    def test_missing_required_key_raises(self, missing_key: str) -> None:
        cfg = dict(PROVIDER_CONFIG_SLACK)
        del cfg[missing_key]
        with pytest.raises(ValueError, match=missing_key):
            _validate_provider_config(cfg)

    def test_empty_required_value_raises(self) -> None:
        cfg = dict(PROVIDER_CONFIG_SLACK, tenant_slug="")
        with pytest.raises(ValueError, match="tenant_slug"):
            _validate_provider_config(cfg)

    def test_non_dict_raises(self) -> None:
        with pytest.raises(ValueError, match="must be a dict"):
            _validate_provider_config("not a dict")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# transform_to_job_listings
# ---------------------------------------------------------------------------

class TestTransform:
    def test_happy_path_preserves_required_fields(self) -> None:
        raw = [_job(1)]
        result = transform_to_job_listings(
            "nvidia", raw, PROVIDER_CONFIG_NVIDIA, now="2026-05-19T15:00:00+00:00",
        )
        assert len(result) == 1
        listing = result[0]

        # The transformer prefers the bulletFields requisition id.
        assert listing.id == "JR0001"
        assert listing.title == "Software Engineer 1"
        assert listing.company == "nvidia"
        assert listing.location == "Santa Clara, CA"
        assert listing.source_id == SOURCE_ID == "workday_api"
        assert listing.status == "OPEN"
        # URL: base_url + /career_site_slug + /details/ + last externalPath segment.
        assert listing.url == (
            "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite/details/"
            "Software-Engineer-1_JR0001"
        )

    def test_falls_back_to_externalPath_last_segment_when_no_bulletFields(self) -> None:
        raw = [_job(2, bulletFields=[])]
        result = transform_to_job_listings(
            "nvidia", raw, PROVIDER_CONFIG_NVIDIA, now="2026-05-19T15:00:00+00:00",
        )
        assert result[0].id == "Software-Engineer-2_JR0002"

    def test_pinned_jobs_keep_their_own_requisition_ids(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Intel puts "Spotlight Job" in front of a pinned job's requisition id.
        Taking the first entry gave all 24 pinned jobs one id, so 23 were lost."""
        raw = [
            _job(1, bulletFields=["Spotlight Job", "JR0288669"],
                 externalPath="/job/US-New-Mexico-Albuquerque/"
                              "Sort-Test-Module-Engineering-Manager_JR0288669"),
            # The path can carry a "-1" after the requisition id.
            _job(2, bulletFields=["Spotlight Job", "JR0289044"],
                 externalPath="/job/US-Oregon-Hillsboro/"
                              "XMLNAME-3DIC-Device-Development-Engineer_JR0289044-1"),
            _job(3),
        ]
        with caplog.at_level(logging.WARNING, logger="api.services.workday_client"):
            result = transform_to_job_listings(
                "intel", raw, PROVIDER_CONFIG_NVIDIA, now="2026-12-24T15:00:00+00:00",
            )
        assert [r.id for r in result] == ["JR0288669", "JR0289044", "JR0003"]
        assert not caplog.records

    @pytest.mark.parametrize(
        ("bullet_fields", "path_tail"),
        [
            # Real shapes from the tracked boards on 2026-12-24. Every id must
            # stay the first entry: a changed id closes and re-adds the job.
            pytest.param(["JR-202621240", "Exempt"],
                         "Manufacturing-Automation-Engineer---Cobots_JR-202621240",
                         id="gm-label-after-id"),
            pytest.param(["R1002483"], "Full-stack-Engineer-5_R1002483-2",
                         id="capitalone-path-suffix"),
            pytest.param(["2034844"], "MBIST-DFT-Design-and-Verification-Engineer_2034844",
                         id="cisco-numeric"),
            pytest.param(["H226SPE10"], "Senior-Principal-Software-Engineer_R0047786",
                         id="snap-id-not-in-path"),
            pytest.param(["H226MCP10.2"], "Manager--Client-Partner_H226MCP102-1",
                         id="snap-id-spelled-differently-in-path"),
            # Not seen live: a second entry that is only part of the path's id.
            pytest.param(["H226SPE10", "47786"],
                         "Senior-Principal-Software-Engineer_R0047786",
                         id="partial-match-is-not-a-match"),
        ],
    )
    def test_first_bullet_stays_the_id_when_no_later_one_matches_the_path(
        self, bullet_fields: list[str], path_tail: str
    ) -> None:
        raw = [_job(1, bulletFields=bullet_fields,
                    externalPath=f"/job/Somewhere/{path_tail}")]
        result = transform_to_job_listings(
            "nvidia", raw, PROVIDER_CONFIG_NVIDIA, now="2026-12-24T15:00:00+00:00",
        )
        assert [r.id for r in result] == [bullet_fields[0]]

    def test_skips_posting_with_missing_title(self) -> None:
        raw = [
            _job(1, title=""),
            _job(2),
            _job(3, title=None),
        ]
        result = transform_to_job_listings(
            "nvidia", raw, PROVIDER_CONFIG_NVIDIA, now="2026-05-19T15:00:00+00:00",
        )
        ids = [r.id for r in result]
        assert ids == ["JR0002"]

    def test_skips_posting_with_missing_externalPath(self) -> None:
        raw = [_job(1, externalPath=None), _job(2)]
        result = transform_to_job_listings(
            "nvidia", raw, PROVIDER_CONFIG_NVIDIA, now="2026-05-19T15:00:00+00:00",
        )
        assert [r.id for r in result] == ["JR0002"]

    def test_drops_generic_location_count(self) -> None:
        """`"3 Locations"` is a count, not a real location — drop it."""
        raw = [
            _job(1, locationsText="3 Locations"),
            _job(2, locationsText="1 Location"),
            _job(3, locationsText="Mountain View, CA"),
        ]
        result = transform_to_job_listings(
            "nvidia", raw, PROVIDER_CONFIG_NVIDIA, now="2026-05-19T15:00:00+00:00",
        )
        # Same order as input; verify None / preserved.
        assert result[0].location is None
        assert result[1].location is None
        assert result[2].location == "Mountain View, CA"
        # The count is kept aside: it marks a job whose own page has the places.
        assert result[0].details["locations_text"] == "3 Locations"
        assert "locations_text" not in result[2].details

    def test_details_jsonb_has_all_keys_with_documented_defaults(self) -> None:
        raw = [_job(1)]
        result = transform_to_job_listings(
            "nvidia", raw, PROVIDER_CONFIG_NVIDIA, now="2026-05-19T15:00:00+00:00",
        )
        d = result[0].details
        # Documented shape — every key should be present so the frontend
        # backendScraperTransformer can read uniformly across providers.
        assert set(d.keys()) == {
            "team", "secondary_locations", "employment_type",
            "is_remote_eligible", "compensation_summary", "published_at",
            "description_html", "experience_level", "tags",
        }
        assert d["secondary_locations"] == []
        assert d["tags"] == []
        # `published_at` should track posted_on.
        assert d["published_at"] == result[0].posted_on

    def test_unparseable_postedOn_stores_none_and_errors(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        import logging
        raw = [_job(1, postedOn="Garbage Workday Date")]
        with caplog.at_level(logging.ERROR, logger="api.services.workday_client"):
            result = transform_to_job_listings(
                "nvidia", raw, PROVIDER_CONFIG_NVIDIA, now="2026-05-19T15:00:00+00:00",
            )
        assert result[0].posted_on is None
        assert any(
            "data quality issue" in r.getMessage() and "postedOn" in r.getMessage()
            for r in caplog.records
        )

    def test_plus_bucket_stores_none_without_erroring(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """The `30+` bucket is expected, not a data-quality failure.

        Two things at once: the row survives with `posted_on = None`, and
        it does NOT log an ERROR. 42.3% of open prod Workday rows sit in
        this bucket, so an ERROR here would be a per-tick log flood that
        buries the genuinely-unparseable case above.
        """
        import logging
        raw = [_job(1, postedOn="Posted 30+ Days Ago")]
        with caplog.at_level(logging.ERROR, logger="api.services.workday_client"):
            result = transform_to_job_listings(
                "nvidia", raw, PROVIDER_CONFIG_NVIDIA, now="2026-05-19T15:00:00+00:00",
            )
        # Per-row degradation only — the row is still emitted, still OPEN.
        assert len(result) == 1
        assert result[0].posted_on is None
        assert result[0].details["published_at"] is None
        assert [r.getMessage() for r in caplog.records if r.levelname == "ERROR"] == []

    def test_first_seen_at_is_the_board_date_while_the_rest_share_now(self) -> None:
        """``first_seen_at`` is the EFFECTIVE POSTED DATE (POSTED-DATE-PLAN §2).

        Previously this asserted all three equalled the injected ``now``. Under
        D9 ``first_seen_at`` follows ``postedOn`` instead — for Workday that is
        the 57.7% of rows carrying a real relative date.

        Asserted against ``posted_on`` rather than a literal because the ``now``
        seam does NOT reach the date parser: ``_parse_workday_date`` takes no
        reference instant, so ``"Posted Today"`` resolves against the wall clock
        while ``created_at`` is the injected value. That pre-existing asymmetry
        is why a hard-coded date here would be a calendar-dependent flake.
        """
        r = transform_to_job_listings(
            "nvidia", [_job(1)], PROVIDER_CONFIG_NVIDIA,
            now="2026-05-19T15:00:00+00:00",
        )[0]

        assert r.posted_on is not None, "'Posted Today' is a real date, not a bucket"
        # Compared as INSTANTS: this client writes "...T00:00:00.000Z" while the
        # shared helper emits "+00:00". Both are the same moment and both are
        # equally valid input to a TIMESTAMPTZ; a string compare here would fail
        # on spelling and say nothing about the behaviour under test.
        assert _instant(r.first_seen_at) == _instant(r.posted_on)
        assert r.last_seen_at == r.created_at == "2026-05-19T15:00:00+00:00"
        assert r.first_seen_at != r.created_at

    def test_the_30_plus_bucket_seeds_first_sight_not_a_fabricated_date(self) -> None:
        """§3, and the whole Workday trust story in one assertion.

        ``"Posted 30+ Days Ago"`` is a bucket BOUNDARY. U5a made
        ``_parse_workday_date`` return None for it; U3 must therefore land those
        rows — 42.3% of open Workday rows — on first sight. The failure this
        guards is subtle and silent: seeding ``now - 31d`` would look like a
        perfectly ordinary posting date and nothing downstream could tell.
        """
        r = transform_to_job_listings(
            "nvidia", [_job(2, postedOn="Posted 30+ Days Ago")], PROVIDER_CONFIG_NVIDIA,
            now="2026-05-19T15:00:00+00:00",
        )[0]

        assert r.posted_on is None
        assert r.first_seen_at == r.created_at == "2026-05-19T15:00:00+00:00"

    def test_pagination_drift_dedupes_and_logs_info(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Two postings with identical (id, title, externalPath) are
        pagination drift — keep one, log INFO, do NOT log WARN."""
        import logging
        raw = [_job(1), _job(1)]
        with caplog.at_level(logging.INFO, logger="api.services.workday_client"):
            result = transform_to_job_listings(
                "nvidia", raw, PROVIDER_CONFIG_NVIDIA,
                now="2026-05-19T15:00:00+00:00",
            )
        assert len(result) == 1
        assert result[0].id == "JR0001"
        info_records = [
            r for r in caplog.records
            if r.levelno == logging.INFO and "pagination-drift" in r.getMessage()
        ]
        assert len(info_records) == 1
        assert "1 pagination-drift duplicate(s)" in info_records[0].getMessage()
        warn_records = [r for r in caplog.records if r.levelno >= logging.WARNING]
        assert not warn_records, (
            f"unexpected WARN/ERROR logs on pagination drift: "
            f"{[r.getMessage() for r in warn_records]}"
        )

    def test_id_fallback_collision_dedupes_and_logs_warn(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Two postings with empty bulletFields whose externalPath last
        segment matches but with DIFFERENT titles/urls — id-fallback
        chain collapsed two distinct positions. Keep first, log WARN."""
        import logging
        # Both fall back to externalPath last segment. Same segment, but
        # the rest of the path differs so the constructed urls differ.
        raw = [
            _job(1, bulletFields=[],
                 title="Software Engineer A",
                 externalPath="/job/US-CA-Santa-Clara/dup-slug"),
            _job(2, bulletFields=[],
                 title="Software Engineer B",
                 externalPath="/job/US-NY-New-York/dup-slug"),
        ]
        with caplog.at_level(logging.WARNING, logger="api.services.workday_client"):
            result = transform_to_job_listings(
                "nvidia", raw, PROVIDER_CONFIG_NVIDIA,
                now="2026-05-19T15:00:00+00:00",
            )
        assert len(result) == 1
        # Kept entry is the first one seen.
        assert result[0].id == "dup-slug"
        assert result[0].title == "Software Engineer A"
        warn_records = [
            r for r in caplog.records
            if r.levelno == logging.WARNING and "id collision" in r.getMessage()
        ]
        assert len(warn_records) == 1
        msg = warn_records[0].getMessage()
        # Both (title, url) pairs must be present in the WARN payload
        # so the collision is investigable from logs alone.
        assert "Software Engineer A" in msg
        assert "Software Engineer B" in msg

    def test_distinct_jobs_pass_through_with_no_dedup_logs(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Two genuinely distinct postings → 2 listings, no dedup logs."""
        import logging
        raw = [_job(1), _job(2)]
        with caplog.at_level(logging.INFO, logger="api.services.workday_client"):
            result = transform_to_job_listings(
                "nvidia", raw, PROVIDER_CONFIG_NVIDIA,
                now="2026-05-19T15:00:00+00:00",
            )
        assert {r.id for r in result} == {"JR0001", "JR0002"}
        drift_or_collision = [
            r for r in caplog.records
            if "pagination-drift" in r.getMessage() or "id collision" in r.getMessage()
        ]
        assert not drift_or_collision, (
            f"unexpected dedup logs on distinct inputs: "
            f"{[r.getMessage() for r in drift_or_collision]}"
        )


# ---------------------------------------------------------------------------
# _parse_workday_date — must match frontend `parseWorkdayDate`
# ---------------------------------------------------------------------------

class TestParseWorkdayDate:
    NOW = datetime(2026, 5, 19, 15, 30, 0, tzinfo=timezone.utc)
    TODAY_MIDNIGHT = "2026-05-19T00:00:00.000Z"
    YESTERDAY_MIDNIGHT = "2026-05-18T00:00:00.000Z"

    def test_today(self) -> None:
        assert _parse_workday_date("Posted Today", now=self.NOW) == self.TODAY_MIDNIGHT

    def test_yesterday(self) -> None:
        assert _parse_workday_date("Posted Yesterday", now=self.NOW) == self.YESTERDAY_MIDNIGHT

    def test_n_days_ago(self) -> None:
        # "Posted N Days Ago" IS a date — an exact day offset. This is the
        # 57.7% of prod Workday rows that keep an accurate posted date.
        assert _parse_workday_date("Posted 3 Days Ago", now=self.NOW) == "2026-05-16T00:00:00.000Z"
        assert _parse_workday_date("Posted 30 Days Ago", now=self.NOW) == "2026-04-19T00:00:00.000Z"

    @pytest.mark.parametrize(
        "bucket",
        ["Posted 30+ Days Ago", "Posted 7+ Days Ago", "posted 30+ days ago"],
    )
    def test_n_plus_days_ago_is_a_bucket_not_a_date(self, bucket: str) -> None:
        # "N+ Days Ago" is the label of Workday's open-ended oldest bucket,
        # not a posting date. We used to answer `today - (N + 1)`, which
        # invented a precise timestamp — 42.3% of open prod Workday rows all
        # claiming to be exactly 31 days old, sliding forward daily.
        # NULL is the honest answer; the caller falls back to first sight.
        assert _parse_workday_date(bucket, now=self.NOW) is None

    def test_plus_bucket_does_not_fall_back_to_now(self) -> None:
        # The failure mode that matters: a rejected bucket must NOT quietly
        # become "today". None, and only None.
        out = _parse_workday_date("Posted 30+ Days Ago", now=self.NOW)
        assert out is None
        assert out != self.TODAY_MIDNIGHT

    def test_case_insensitive(self) -> None:
        assert _parse_workday_date("posted TODAY", now=self.NOW) == self.TODAY_MIDNIGHT
        assert _parse_workday_date("POSTED 5 DAYS AGO", now=self.NOW) == "2026-05-14T00:00:00.000Z"

    def test_singular_day(self) -> None:
        # Workday sometimes returns "1 Day Ago" — singular.
        assert _parse_workday_date("Posted 1 Day Ago", now=self.NOW) == "2026-05-18T00:00:00.000Z"

    @pytest.mark.parametrize("bad", [None, "", "   ", "completely opaque"])
    def test_unparseable_returns_none(self, bad: Any) -> None:
        # Per feedback_correctness_over_dont_crash.md: unparseable
        # values land as NULL, NOT as a fake "now()" timestamp that
        # would silently land on today's row in the visualization.
        assert _parse_workday_date(bad, now=self.NOW) is None

    def test_non_string_returns_none(self) -> None:
        assert _parse_workday_date(42, now=self.NOW) is None  # type: ignore[arg-type]
        assert _parse_workday_date(True, now=self.NOW) is None  # type: ignore[arg-type]

    def test_iso_string_passes_through(self) -> None:
        # If a tenant ever ships an actual ISO timestamp, honor it.
        out = _parse_workday_date("2026-01-15T14:30:00Z", now=self.NOW)
        assert out == "2026-01-15T14:30:00.000Z"

    def test_a_subsecond_iso_string_is_still_a_valid_timestamp(self) -> None:
        """The ISO branch with microseconds — the shape that used to be unstorable.

        ``datetime.fromisoformat`` keeps whatever precision the board sent, and the old
        ``.isoformat().replace("+00:00", ".000Z")`` appended a SECOND fractional part to
        it: ``2026-01-15T14:30:00.789000.000Z``. Postgres rejects that outright, and
        ``upsert_jobs_batch`` writes the whole harvest in one statement with no per-row
        fallback — so one such row fails the entire tenant's batch, not just itself.
        """
        out = _parse_workday_date("2026-01-15T14:30:00.789000Z", now=self.NOW)
        assert out == "2026-01-15T14:30:00.789Z"
        assert out.count(".") == 1

    def test_an_offset_iso_string_is_converted_not_string_patched(self) -> None:
        """A non-UTC offset must be MOVED to UTC, not have its suffix swapped.

        ``+02:00`` never contained the literal the old ``replace`` was hunting for, so
        this depended entirely on ``astimezone`` having already run. Pinned so the
        conversion cannot be dropped as "the replace handles it".
        """
        assert (
            _parse_workday_date("2026-01-15T14:30:00+02:00", now=self.NOW)
            == "2026-01-15T12:30:00.000Z"
        )

    @pytest.mark.parametrize(
        "raw",
        [
            "Posted Today",
            "Posted Yesterday",
            "Posted 3 Days Ago",
            "2026-01-15T14:30:00Z",
            "2026-01-15T14:30:00.789000Z",
            "2026-01-15T14:30:00.000001Z",
            "2026-01-15T14:30:00+02:00",
            "2026-01-15",
        ],
    )
    def test_every_branch_emits_a_timestamp_postgres_accepts(self, raw: str, db_conn) -> None:
        """The invariant that actually matters, checked against a real Postgres.

        Not "the string looks right" — ``posted_on`` is written straight into a
        ``timestamptz`` column, so the only question is whether the server parses it.
        The cast is the whole test; it raises ``DataError`` on the old output.
        """
        out = _parse_workday_date(raw, now=self.NOW)
        assert out is not None
        cur = db_conn.cursor()
        try:
            cur.execute("SELECT %s::timestamptz AS t", (out,))
            assert cur.fetchone()["t"] is not None
        finally:
            # The connection is module-scoped, and a rejected cast aborts the whole
            # transaction — without this the FIRST bad value would cascade into every
            # later test on this fixture and hide which one actually caught it.
            db_conn.rollback()

    def test_naive_now_is_treated_as_utc(self) -> None:
        # Tests pass `now=datetime(...)` without tzinfo on some
        # platforms; the helper must not crash.
        naive = datetime(2026, 5, 19, 15, 30, 0)
        assert _parse_workday_date("Posted Today", now=naive) == self.TODAY_MIDNIGHT


# ---------------------------------------------------------------------------
# fetch_jobs — 429 handling (retry in place, Retry-After, pod cooldown)
# ---------------------------------------------------------------------------

class TestFetchJobsRateLimit:
    @pytest.fixture(autouse=True)
    def _no_sleep(self, monkeypatch: pytest.MonkeyPatch) -> list[float]:
        slept: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            slept.append(seconds)

        monkeypatch.setattr(workday_client.asyncio, "sleep", fake_sleep)
        self.slept = slept
        return slept

    async def test_429_then_200_retries_and_honors_retry_after(self) -> None:
        calls = {"n": 0}

        def handler(req: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            if calls["n"] == 1:
                return httpx.Response(429, headers={"Retry-After": "7"})
            return httpx.Response(200, json={"total": 1, "jobPostings": [_job(1)]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            result = await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)

        assert len(result) == 1
        assert calls["n"] == 2
        assert self.slept == [7.0]

    async def test_retry_after_is_capped(self) -> None:
        calls = {"n": 0}

        def handler(req: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            if calls["n"] == 1:
                return httpx.Response(429, headers={"Retry-After": "3600"})
            return httpx.Response(200, json={"total": 0, "jobPostings": []})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)

        assert self.slept == [workday_client.WORKDAY_429_MAX_SLEEP_SECONDS]

    async def test_persistent_429_raises_after_bounded_retries(self) -> None:
        calls = {"n": 0}

        def handler(req: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            return httpx.Response(429)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            with pytest.raises(WorkdayRateLimitedError):
                await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)

        assert calls["n"] == workday_client.WORKDAY_429_MAX_RETRIES + 1
        # No Retry-After → jittered exponential backoff, each under its ceiling.
        assert len(self.slept) == workday_client.WORKDAY_429_MAX_RETRIES
        for attempt, s in enumerate(self.slept):
            assert 0 <= s <= workday_client.WORKDAY_429_BACKOFF_BASE_SECONDS * 2 ** attempt

    async def test_cooldown_short_circuits_same_pod_only(self) -> None:
        hosts: list[str] = []

        def handler(req: httpx.Request) -> httpx.Response:
            hosts.append(req.url.host)
            if req.url.host.endswith("wd5.myworkdayjobs.com"):
                return httpx.Response(429)
            return httpx.Response(200, json={"total": 0, "jobPostings": []})

        other_tenant_same_pod = {
            "base_url": "https://acme.wd5.myworkdayjobs.com",
            "tenant_slug": "acme",
            "career_site_slug": "External",
        }
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            with pytest.raises(WorkdayRateLimitedError):
                await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)
            n_after_trip = len(hosts)

            # Same pod, different tenant: fails fast, zero requests.
            with pytest.raises(WorkdayRateLimitedError, match="cooling down"):
                await fetch_jobs(other_tenant_same_pod, http)
            assert len(hosts) == n_after_trip

            # Different pod (wd12): unaffected.
            assert await fetch_jobs(PROVIDER_CONFIG_SLACK, http) == []
            assert len(hosts) == n_after_trip + 1

    async def test_cooldown_expires(self) -> None:
        workday_client._cooldown_until["wd5.myworkdayjobs.com"] = 0.0  # in the past

        def handler(req: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"total": 0, "jobPostings": []})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            assert await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http) == []
        assert "wd5.myworkdayjobs.com" not in workday_client._cooldown_until

    async def test_rate_limited_error_is_an_httpx_error(self) -> None:
        # Existing `except httpx.HTTPError` handlers in the tasks must catch it.
        assert issubclass(WorkdayRateLimitedError, httpx.HTTPError)

    async def test_pod_key(self) -> None:
        assert (
            workday_client._pod_key("https://nvidia.wd5.myworkdayjobs.com/wday/cxs/x/y/jobs")
            == "wd5.myworkdayjobs.com"
        )
        assert workday_client._pod_key("https://jobs.example.com/a") == "jobs.example.com"

    async def test_retry_after_http_date(self) -> None:
        resp = httpx.Response(429, headers={"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"})
        assert workday_client._retry_after_seconds(resp) == 0.0
        assert workday_client._retry_after_seconds(httpx.Response(429)) is None
        bad = httpx.Response(429, headers={"Retry-After": "soon"})
        assert workday_client._retry_after_seconds(bad) is None


# ---------------------------------------------------------------------------
# Non-2xx diagnostics — who issued the block, Cloudflare or Workday?
# ---------------------------------------------------------------------------

class TestNon2xxDiagnostics:
    @pytest.fixture(autouse=True)
    def _no_sleep(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def fake_sleep(seconds: float) -> None:
            return None

        monkeypatch.setattr(workday_client.asyncio, "sleep", fake_sleep)

    async def _diag_records(
        self, caplog: pytest.LogCaptureFixture, response: httpx.Response
    ) -> list[Any]:
        import logging

        def handler(req: httpx.Request) -> httpx.Response:
            return response

        with caplog.at_level(logging.WARNING, logger="api.services.workday_client"):
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                with pytest.raises(httpx.HTTPError):
                    await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)
        return [r for r in caplog.records if "non-2xx" in r.getMessage()]

    async def test_cloudflare_challenge_429_is_logged_with_headers_and_body(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        response = httpx.Response(
            429,
            headers=[
                ("Server", "cloudflare"),
                ("CF-RAY", "abc123-IAH"),
                ("cf-mitigated", "challenge"),
                ("Retry-After", "30"),
                ("Set-Cookie", "__cf_bm=SECRETVALUE; path=/; HttpOnly"),
                ("Set-Cookie", "other=ALSOSECRET"),
                ("Authorization", "Bearer SECRETTOKEN"),
            ],
            text="<html><title>Just a moment...</title></html>",
        )
        records = await self._diag_records(caplog, response)

        # Every challenged try is logged: page 1 gets its full set of tries.
        assert len(records) == workday_client.WORKDAY_CHALLENGE_FIRST_PAGE_ATTEMPTS
        msg = records[0].getMessage()
        assert records[0].levelname == "WARNING"
        assert "status=429" in msg
        assert "blocker=cloudflare" in msg
        assert "host=nvidia.wd5.myworkdayjobs.com" in msg
        assert "'cf-ray': 'abc123-IAH'" in msg
        assert "'cf-mitigated': 'challenge'" in msg
        assert "'retry-after': '30'" in msg
        assert "'set-cookie': '__cf_bm, other'" in msg
        assert "Just a moment" in msg
        # Secrets never logged.
        assert "SECRETVALUE" not in msg
        assert "ALSOSECRET" not in msg
        assert "SECRETTOKEN" not in msg

    async def test_cloudflare_headers_alone_do_not_mean_cloudflare_blocked(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        # Workday is behind Cloudflare: Server/CF-RAY are on every response.
        # A 429 that reached Workday's origin carries x-wd-request-id.
        response = httpx.Response(
            429,
            headers={
                "Server": "cloudflare",
                "CF-RAY": "abc123-IAH",
                "x-wd-request-id": "VPS|00000000-0000-0000-0000-000000000000",
            },
            json={"errorCode": "TOO_MANY_REQUESTS"},
        )
        msg = (await self._diag_records(caplog, response))[0].getMessage()
        assert "blocker=workday" in msg

    async def test_body_is_truncated_and_unknown_without_markers(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        response = httpx.Response(503, text="x" * 5000)
        records = await self._diag_records(caplog, response)
        assert len(records) == 1  # non-429: logged once, no retry
        msg = records[0].getMessage()
        assert "status=503" in msg
        assert "blocker=unknown" in msg
        assert "x" * 1000 in msg
        assert "x" * 1001 not in msg

    async def test_success_is_not_logged(self, caplog: pytest.LogCaptureFixture) -> None:
        import logging

        def handler(req: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"total": 0, "jobPostings": []})

        with caplog.at_level(logging.WARNING, logger="api.services.workday_client"):
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)
        assert not [r for r in caplog.records if "non-2xx" in r.getMessage()]

    def test_cloudflare_rate_limit_error_page_body(self) -> None:
        resp = httpx.Response(429, text="error code: 1015")
        assert workday_client._diag_blocker(resp, resp.text) == "cloudflare"


# ---------------------------------------------------------------------------
# TLS context and Cloudflare challenge ≠ rate limit
# ---------------------------------------------------------------------------

_CHALLENGE_HEADERS = {
    "Server": "cloudflare",
    "cf-mitigated": "challenge",
}


def _challenge() -> httpx.Response:
    return httpx.Response(
        429, headers=_CHALLENGE_HEADERS,
        text="<html><title>Just a moment...</title></html>",
    )


class TestWorkdayHttpClient:
    def test_tls_context_uses_openssl_default_ciphers_and_still_verifies(self) -> None:
        ctx = workday_client._tls_context()
        assert ctx.verify_mode == ssl.CERT_REQUIRED
        assert ctx.check_hostname
        stock = httpx.create_ssl_context()
        # A wider list than Python's stock one: that stock fingerprint is what
        # Workday's Cloudflare challenges (2026-11-16/17).
        assert len(ctx.get_ciphers()) > len(stock.get_ciphers())
        assert workday_client._tls_context() is ctx

    async def test_client_is_direct_and_uses_the_tls_context(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        calls: list[dict[str, Any]] = []

        class _Recorder(httpx.AsyncClient):
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                calls.append(kwargs)
                super().__init__(*args, **kwargs)

        monkeypatch.setattr(workday_client.httpx, "AsyncClient", _Recorder)
        async with workday_http_client():
            pass
        assert calls == [{"verify": workday_client._tls_context()}]


class TestCloudflareChallenge:
    @pytest.fixture(autouse=True)
    def _no_sleep(self, monkeypatch: pytest.MonkeyPatch) -> None:
        slept: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            slept.append(seconds)

        monkeypatch.setattr(workday_client.asyncio, "sleep", fake_sleep)
        self.slept = slept

    def _counting(self, *responses: httpx.Response) -> tuple[dict[str, int], Any]:
        calls = {"n": 0}

        def handler(req: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            return responses[min(calls["n"], len(responses)) - 1]

        return calls, handler

    async def test_persistent_challenge_on_page_one_raises_after_its_tries(
        self,
    ) -> None:
        calls, handler = self._counting(_challenge())
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            with pytest.raises(WorkdayBlockedError) as exc_info:
                await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)

        tries = workday_client.WORKDAY_CHALLENGE_FIRST_PAGE_ATTEMPTS
        assert calls["n"] == tries
        # One jittered sleep between tries, none after the last.
        assert len(self.slept) == tries - 1
        for s in self.slept:
            assert (
                workday_client.WORKDAY_CHALLENGE_MIN_SLEEP_SECONDS
                <= s
                <= workday_client.WORKDAY_CHALLENGE_MAX_SLEEP_SECONDS
            )
        assert workday_client._cooldown_until == {}
        msg = str(exc_info.value)
        assert "Cloudflare challenge" in msg
        assert "nvidia.wd5.myworkdayjobs.com" in msg
        assert "out of tries" in msg

        # The pod is not cooled down: another tenant on wd5 still fetches.
        ok_calls = {"n": 0}

        def ok(req: httpx.Request) -> httpx.Response:
            ok_calls["n"] += 1
            return httpx.Response(200, json={"total": 0, "jobPostings": []})

        async with httpx.AsyncClient(transport=httpx.MockTransport(ok)) as http:
            other_tenant_same_pod = {
                "base_url": "https://acme.wd5.myworkdayjobs.com",
                "tenant_slug": "acme",
                "career_site_slug": "External",
            }
            assert await fetch_jobs(other_tenant_same_pod, http) == []
        assert ok_calls["n"] == 1

    async def test_403_challenge_is_blocked_too(self) -> None:
        calls, handler = self._counting(
            httpx.Response(403, headers=_CHALLENGE_HEADERS, text="Just a moment..."),
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            with pytest.raises(WorkdayBlockedError):
                await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)
        assert calls["n"] == workday_client.WORKDAY_CHALLENGE_FIRST_PAGE_ATTEMPTS

    @pytest.mark.parametrize("status", [503, 520, 400])
    async def test_cf_mitigated_header_is_blocked_at_any_status(self, status: int) -> None:
        # e.g. the legacy 503 "Just a moment" interstitial.
        calls, handler = self._counting(
            httpx.Response(status, headers=_CHALLENGE_HEADERS, text="Just a moment..."),
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            with pytest.raises(WorkdayBlockedError):
                await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)
        assert calls["n"] == workday_client.WORKDAY_CHALLENGE_FIRST_PAGE_ATTEMPTS

    async def test_challenge_body_without_header_counts_only_on_403_429(self) -> None:
        calls, handler = self._counting(httpx.Response(503, text="Just a moment..."))
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            with pytest.raises(httpx.HTTPStatusError):
                await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)

        calls, handler = self._counting(httpx.Response(403, text="Just a moment..."))
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            with pytest.raises(WorkdayBlockedError):
                await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)

    @pytest.mark.parametrize("body", ["error code: 1015", "<title>You are being rate limited</title>"])
    async def test_cloudflare_1015_is_a_rate_limit_not_a_block(self, body: str) -> None:
        calls, handler = self._counting(
            httpx.Response(429, headers={"Server": "cloudflare"}, text=body),
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            with pytest.raises(WorkdayRateLimitedError) as exc_info:
                await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)

        assert not isinstance(exc_info.value, WorkdayBlockedError)
        assert calls["n"] == workday_client.WORKDAY_429_MAX_RETRIES + 1
        assert "wd5.myworkdayjobs.com" in workday_client._cooldown_until

    async def test_cloudflare_5xx_error_page_is_not_a_challenge(self) -> None:
        # 52x origin-down pages carry Cloudflare markup but say nothing about
        # our IP: a plain HTTPStatusError, so Procrastinate still re-runs it.
        calls, handler = self._counting(
            httpx.Response(522, text='<div id="cf-error-details">timed out</div>'),
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            with pytest.raises(httpx.HTTPStatusError):
                await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)
        assert calls["n"] == 1

    async def test_plain_429_still_retries_then_cools_down_the_pod(self) -> None:
        calls, handler = self._counting(
            httpx.Response(429, headers={"x-wd-request-id": "VPS|0"}),
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            with pytest.raises(WorkdayRateLimitedError) as exc_info:
                await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)

        assert not isinstance(exc_info.value, WorkdayBlockedError)
        assert calls["n"] == workday_client.WORKDAY_429_MAX_RETRIES + 1
        assert "wd5.myworkdayjobs.com" in workday_client._cooldown_until

    async def test_blocked_error_is_a_rate_limited_error(self) -> None:
        assert issubclass(WorkdayBlockedError, WorkdayRateLimitedError)


class TestReadLocations:
    """A job in several places: the list says "3 Locations", its page names them."""

    @pytest.fixture(autouse=True)
    def _no_sleep(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def _instant_sleep(_seconds: float) -> None:
            return None

        monkeypatch.setattr(workday_client.asyncio, "sleep", _instant_sleep)
        workday_client._cooldown_until.clear()

    @staticmethod
    def _listings(*ids: int) -> list[Any]:
        return transform_to_job_listings(
            "nvidia", [_job(i, locationsText="3 Locations") for i in ids],
            PROVIDER_CONFIG_NVIDIA,
        )

    @staticmethod
    def _job_page(*places: str) -> httpx.Response:
        # Shape of a real CXS job page (Salesforce JR373810, 2026-12-24).
        return httpx.Response(200, json={"jobPostingInfo": {
            "title": "Software Engineer",
            "location": places[0],
            "additionalLocations": list(places[1:]),
        }})

    async def test_reads_every_place_with_one_get_of_the_jobs_own_page(self) -> None:
        requests: list[tuple[str, str]] = []

        def handler(req: httpx.Request) -> httpx.Response:
            requests.append((req.method, str(req.url)))
            return self._job_page("Austin, TX", "New York, NY", "Remote - US")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            found = await read_locations(PROVIDER_CONFIG_NVIDIA, self._listings(1), http)

        assert found == {"JR0001": "Austin, TX; New York, NY; Remote - US"}
        assert requests == [(
            "GET",
            "https://nvidia.wd5.myworkdayjobs.com/wday/cxs/nvidia/"
            "NVIDIAExternalCareerSite/job/Software-Engineer-1_JR0001",
        )]

    @pytest.mark.parametrize("bad", [
        httpx.Response(404, json={"errorCode": "S21"}),
        httpx.Response(200, text="<html>Workday is currently unavailable</html>"),
        httpx.Response(200, json={"jobPostingInfo": {"title": "No places"}}),
        httpx.Response(200, json=[]),
    ])
    async def test_one_bad_page_skips_only_that_job(self, bad: httpx.Response) -> None:
        def handler(req: httpx.Request) -> httpx.Response:
            return bad if "JR0001" in str(req.url) else self._job_page("Austin, TX")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            found = await read_locations(
                PROVIDER_CONFIG_NVIDIA, self._listings(1, 2), http
            )
        assert found == {"JR0002": "Austin, TX"}

    async def test_a_challenge_that_lasts_ends_the_reads_and_keeps_what_was_read(
        self,
    ) -> None:
        asked: list[str] = []

        def handler(req: httpx.Request) -> httpx.Response:
            asked.append(str(req.url)[-6:])
            return self._job_page("Austin, TX") if len(asked) == 1 else _challenge()

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            found = await read_locations(
                PROVIDER_CONFIG_NVIDIA, self._listings(1, 2, 3), http
            )
        assert found == {"JR0001": "Austin, TX"}
        assert "JR0003" not in asked

    async def test_reads_stop_when_their_time_is_up(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(workday_client, "WORKDAY_LOCATION_READ_SECONDS", 0.05)

        async def handler(req: httpx.Request) -> httpx.Response:
            if "JR0002" in str(req.url):
                await asyncio.Event().wait()  # hangs until cancelled
            return self._job_page("Austin, TX")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            found = await read_locations(
                PROVIDER_CONFIG_NVIDIA, self._listings(1, 2, 3), http
            )
        assert found == {"JR0001": "Austin, TX"}


def _page(offset: int, total: int) -> httpx.Response:
    jobs = [_job(offset + i) for i in range(min(WORKDAY_PAGE_SIZE, total - offset))]
    return httpx.Response(200, json={"total": total, "jobPostings": jobs})


class TestChallengeRetry:
    """A Cloudflare challenge is retried in place, within per-page tries and a
    per-run sleep budget (2026-12-01 recurrence)."""

    @pytest.fixture(autouse=True)
    def _no_sleep(self, monkeypatch: pytest.MonkeyPatch) -> None:
        slept: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            slept.append(seconds)

        monkeypatch.setattr(workday_client.asyncio, "sleep", fake_sleep)
        self.slept = slept

    @staticmethod
    def _by_offset(script: dict[int, list[str]], total: int) -> tuple[list[int], Any]:
        """Handler that answers each offset from its script ("X" = challenge,
        "." = page) and then with the page once the script runs out."""
        import json

        offsets: list[int] = []

        def handler(req: httpx.Request) -> httpx.Response:
            offset = json.loads(req.read())["offset"]
            offsets.append(offset)
            steps = script.get(offset, [])
            if steps and steps.pop(0) == "X":
                return _challenge()
            return _page(offset, total)

        return offsets, handler

    async def test_challenge_then_200_recovers_the_page(
        self, caplog: pytest.LogCaptureFixture,
    ) -> None:
        offsets, handler = self._by_offset({0: ["X", "X"], 20: ["X"]}, total=40)
        with caplog.at_level(logging.INFO, logger="api.services.workday_client"):
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                result = await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)

        assert len(result) == 40
        assert offsets == [0, 0, 0, 20, 20]
        # Three challenge sleeps; the inter-page delay is 0 under the conftest.
        challenge_sleeps = [s for s in self.slept if s > 0]
        assert len(challenge_sleeps) == 3
        assert workday_client._cooldown_until == {}

        messages = [r.getMessage() for r in caplog.records]
        retries = [m for m in messages if m.startswith("workday_challenge_retry")]
        assert len(retries) == 3
        assert "page=1 try=1/6" in retries[0]
        assert "page=2 try=1/3" in retries[2]
        summary = [m for m in messages if m.startswith("workday_challenge_summary")]
        assert len(summary) == 1
        assert "outcome=ok" in summary[0]
        assert "challenges=3 retries=3 recovered=2 exhausted=0" in summary[0]

    async def test_persistent_challenge_on_a_later_page_raises_after_fewer_tries(
        self, caplog: pytest.LogCaptureFixture,
    ) -> None:
        tries = workday_client.WORKDAY_CHALLENGE_LATER_PAGE_ATTEMPTS
        offsets, handler = self._by_offset({20: ["X"] * 100}, total=60)
        with caplog.at_level(logging.INFO, logger="api.services.workday_client"):
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                with pytest.raises(WorkdayBlockedError, match="out of tries"):
                    await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)

        assert offsets == [0] + [20] * tries
        assert workday_client._cooldown_until == {}
        summary = [
            r.getMessage() for r in caplog.records
            if r.getMessage().startswith("workday_challenge_summary")
        ]
        assert len(summary) == 1
        assert "outcome=blocked" in summary[0]
        assert f"challenges={tries} retries={tries - 1} recovered=0 exhausted=1" in summary[0]

    async def test_run_budget_exhausted_raises_even_with_tries_left(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Every page is challenged once, then passes. Each retry sleeps the
        # maximum, so the 240s budget covers exactly 12 retries.
        monkeypatch.setattr(
            workday_client.random, "uniform", lambda a, b: b,
        )
        budget = workday_client.WORKDAY_CHALLENGE_SLEEP_BUDGET_SECONDS
        max_sleep = workday_client.WORKDAY_CHALLENGE_MAX_SLEEP_SECONDS
        covered = int(budget // max_sleep)
        total = (covered + 5) * WORKDAY_PAGE_SIZE
        script = {o: ["X"] for o in range(0, total, WORKDAY_PAGE_SIZE)}
        offsets, handler = self._by_offset(script, total=total)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            with pytest.raises(WorkdayBlockedError, match="out of budget"):
                await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)

        challenge_sleeps = [s for s in self.slept if s > 0]
        assert challenge_sleeps == [max_sleep] * covered
        assert sum(challenge_sleeps) <= budget
        # `covered` pages recovered (2 requests each), then one challenged try.
        assert len(offsets) == covered * 2 + 1

    async def test_last_sleep_is_clamped_to_the_budget_left(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(workday_client, "WORKDAY_CHALLENGE_SLEEP_BUDGET_SECONDS", 30.0)
        monkeypatch.setattr(workday_client.random, "uniform", lambda a, b: 20.0)
        script = {0: ["X"], 20: ["X"], 40: ["X"]}
        offsets, handler = self._by_offset(script, total=60)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            with pytest.raises(WorkdayBlockedError, match="out of budget"):
                await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)

        # 20s, then the 10s left, then under the 5s minimum: give up.
        assert [s for s in self.slept if s > 0] == [20.0, 10.0]
        assert offsets == [0, 0, 20, 20, 40]

    async def test_no_retry_starts_after_the_run_window(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Page 1 recovers; by page 2 the run's retry window has passed, so its
        # challenge ends the run without another retry.
        clock = {"now": 1000.0}
        monkeypatch.setattr(workday_client.time, "monotonic", lambda: clock["now"])
        window = workday_client.WORKDAY_CHALLENGE_RETRY_WINDOW_SECONDS
        script = {0: ["X"], 20: ["X"]}
        offsets, inner = self._by_offset(script, total=40)

        def handler(req: httpx.Request) -> httpx.Response:
            response = inner(req)
            if len(offsets) == 2:  # page 1 just passed on its retry
                clock["now"] += window
            return response

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            with pytest.raises(WorkdayBlockedError, match="out of time"):
                await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)

        assert offsets == [0, 0, 20]
        assert len([s for s in self.slept if s > 0]) == 1

    async def test_budget_is_per_run_not_per_process(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # A run that spent its whole budget does not starve the next run.
        monkeypatch.setattr(workday_client, "WORKDAY_CHALLENGE_SLEEP_BUDGET_SECONDS", 30.0)
        monkeypatch.setattr(workday_client.random, "uniform", lambda a, b: 20.0)
        offsets, handler = self._by_offset({0: ["X"] * 100}, total=20)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            with pytest.raises(WorkdayBlockedError, match="out of budget"):
                await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)
        assert self.slept == [20.0, 10.0]

        offsets, handler = self._by_offset({0: ["X"]}, total=20)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            assert len(await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)) == 20
        assert offsets == [0, 0]
        assert self.slept == [20.0, 10.0, 20.0]


_PROXY_SECRET = "s3cr3t-pw"
_PROXY_URL = f"http://user:{_PROXY_SECRET}@gw.proxy.example:823"


class TestWorkdayProxy:
    """WORKDAY_PROXY_URL sends only the WORKDAY_PROXY_PODS pods (default wd1,
    wd5) through a residential proxy; every other pod stays direct."""

    @pytest.fixture(autouse=True)
    def _no_sleep(self, monkeypatch: pytest.MonkeyPatch) -> None:
        slept: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            slept.append(seconds)

        monkeypatch.setattr(workday_client.asyncio, "sleep", fake_sleep)
        self.slept = slept

    @staticmethod
    def _set_proxy(
        monkeypatch: pytest.MonkeyPatch,
        url: str | None = _PROXY_URL,
        pods: str | None = None,
    ) -> None:
        from pydantic import SecretStr

        settings = workday_client.settings
        monkeypatch.setattr(
            settings, "workday_proxy_url", SecretStr(url) if url is not None else None,
        )
        if pods is not None:
            monkeypatch.setattr(settings, "workday_proxy_pods", pods)

    @staticmethod
    def _proxied_transport(client: httpx.AsyncClient, url: str) -> bool:
        import httpcore

        transport = client._transport_for_url(httpx.URL(url))
        return isinstance(getattr(transport, "_pool", None), httpcore.AsyncHTTPProxy)

    def test_default_pods_are_wd1_and_wd5(self) -> None:
        assert workday_client._proxy_pods() == (
            "wd1.myworkdayjobs.com", "wd5.myworkdayjobs.com",
        )

    async def test_unset_means_everything_direct(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    ) -> None:
        self._set_proxy(monkeypatch, url=None)
        with caplog.at_level(logging.INFO, logger="api.services.workday_client"):
            async with workday_http_client() as http:
                assert not self._proxied_transport(
                    http, "https://nvidia.wd5.myworkdayjobs.com/x",
                )
        assert not workday_client._is_proxied("https://nvidia.wd5.myworkdayjobs.com/x")
        assert "Workday egress=direct" in caplog.text

    @pytest.mark.parametrize("blank", ["", "   "])
    async def test_blank_url_means_direct(
        self, monkeypatch: pytest.MonkeyPatch, blank: str,
    ) -> None:
        self._set_proxy(monkeypatch, url=blank)
        assert workday_client._proxy_url() is None
        assert not workday_client._is_proxied("https://intel.wd1.myworkdayjobs.com/x")

    async def test_only_the_listed_pods_go_through_the_proxy(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._set_proxy(monkeypatch)
        proxied = [
            "https://nvidia.wd5.myworkdayjobs.com/wday/cxs/nvidia/x/jobs",
            "https://intel.wd1.myworkdayjobs.com/wday/cxs/intel/x/jobs",
            "https://SNAPCHAT.WD1.myworkdayjobs.com/x",
        ]
        direct = [
            "https://capitalone.wd12.myworkdayjobs.com/x",
            "https://expedia.wd108.myworkdayjobs.com/x",
            # Look-alikes: not a subdomain of a proxied pod.
            "https://wd5.myworkdayjobs.com/x",
            "https://x.wd5.myworkdayjobs.com.attacker.example/x",
            "https://xwd5.myworkdayjobs.com/x",
        ]
        async with workday_http_client() as http:
            for url in proxied:
                assert self._proxied_transport(http, url), url
                assert workday_client._is_proxied(url), url
            for url in direct:
                assert not self._proxied_transport(http, url), url
                assert not workday_client._is_proxied(url), url

    async def test_pods_are_configurable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._set_proxy(monkeypatch, pods=" WD12.myworkdayjobs.com. , ,")
        assert workday_client._proxy_pods() == ("wd12.myworkdayjobs.com",)
        async with workday_http_client() as http:
            assert self._proxied_transport(http, "https://capitalone.wd12.myworkdayjobs.com/x")
            assert not self._proxied_transport(http, "https://nvidia.wd5.myworkdayjobs.com/x")

    async def test_empty_pod_list_means_direct(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._set_proxy(monkeypatch, pods=" , ")
        async with workday_http_client() as http:
            assert not self._proxied_transport(http, "https://nvidia.wd5.myworkdayjobs.com/x")
        assert not workday_client._is_proxied("https://nvidia.wd5.myworkdayjobs.com/x")

    async def test_proxied_transports_keep_the_tls_context(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Stock ciphers were challenged through a residential proxy too
        # (2026-11-17), so the tunnelled TLS must use _tls_context.
        self._set_proxy(monkeypatch)
        calls: list[dict[str, Any]] = []

        class _Recorder(httpx.AsyncHTTPTransport):
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                calls.append(kwargs)
                super().__init__(*args, **kwargs)

        monkeypatch.setattr(workday_client.httpx, "AsyncHTTPTransport", _Recorder)
        async with workday_http_client():
            pass
        assert len(calls) == 2  # one per proxied pod
        for kwargs in calls:
            assert kwargs == {"proxy": _PROXY_URL, "verify": workday_client._tls_context()}

    async def test_logs_proxy_host_never_the_credentials(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    ) -> None:
        self._set_proxy(monkeypatch)
        with caplog.at_level(logging.INFO, logger="api.services.workday_client"):
            async with workday_http_client():
                pass
        assert (
            "Workday egress=proxy host=gw.proxy.example "
            "pods=wd1.myworkdayjobs.com,wd5.myworkdayjobs.com" in caplog.text
        )
        assert _PROXY_SECRET not in caplog.text

    @pytest.mark.parametrize(
        "bad", [f"ftp://user:{_PROXY_SECRET}@h:1", f"http://user:{_PROXY_SECRET}@h:notaport"],
    )
    def test_invalid_proxy_url_error_hides_the_credentials(
        self, monkeypatch: pytest.MonkeyPatch, bad: str,
    ) -> None:
        self._set_proxy(monkeypatch, url=bad)
        with pytest.raises(ValueError) as exc_info:
            workday_http_client()
        assert "WORKDAY_PROXY_URL is not a valid proxy URL" in str(exc_info.value)
        assert _PROXY_SECRET not in str(exc_info.value)
        assert exc_info.value.__cause__ is None
        assert exc_info.value.__suppress_context__

    def _fresh_clients(
        self, monkeypatch: pytest.MonkeyPatch, handler: Any,
    ) -> list[httpx.AsyncClient]:
        built: list[httpx.AsyncClient] = []

        def fake_build() -> httpx.AsyncClient:
            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            built.append(client)
            return client

        monkeypatch.setattr(workday_client, "_build_client", fake_build)
        return built

    async def test_proxied_challenge_retry_uses_a_fresh_client_each_try(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    ) -> None:
        self._set_proxy(monkeypatch)
        import json

        script = {0: ["X", "X"], 20: ["X"]}
        shared: list[int] = []
        fresh: list[int] = []

        def respond(offset: int) -> httpx.Response:
            steps = script.get(offset, [])
            if steps and steps.pop(0) == "X":
                return _challenge()
            return _page(offset, 40)

        def shared_handler(req: httpx.Request) -> httpx.Response:
            offset = json.loads(req.read())["offset"]
            shared.append(offset)
            return respond(offset)

        def fresh_handler(req: httpx.Request) -> httpx.Response:
            offset = json.loads(req.read())["offset"]
            fresh.append(offset)
            return respond(offset)

        built = self._fresh_clients(monkeypatch, fresh_handler)
        with caplog.at_level(logging.INFO, logger="api.services.workday_client"):
            async with httpx.AsyncClient(transport=httpx.MockTransport(shared_handler)) as http:
                result = await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)

        assert len(result) == 40
        # Every retry after a challenge is on its own new client (a new tunnel,
        # a new exit IP). The one that passed page 1 carries page 2, so page 2
        # never goes back to the challenged shared client.
        assert shared == [0]
        assert fresh == [0, 0, 20, 20]
        assert len(built) == 3
        assert all(c.is_closed for c in built)
        messages = [r.getMessage() for r in caplog.records]
        retries = [m for m in messages if m.startswith("workday_challenge_retry")]
        assert len(retries) == 3 and all(m.endswith("egress=proxy") for m in retries)
        summary = [m for m in messages if m.startswith("workday_challenge_summary")]
        assert summary and summary[0].endswith("egress=proxy")

    async def test_proxied_client_that_passed_carries_the_next_pages(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._set_proxy(monkeypatch)
        import json

        shared: list[int] = []
        fresh: list[int] = []

        def shared_handler(req: httpx.Request) -> httpx.Response:
            shared.append(json.loads(req.read())["offset"])
            return _challenge()

        def fresh_handler(req: httpx.Request) -> httpx.Response:
            offset = json.loads(req.read())["offset"]
            fresh.append(offset)
            return _page(offset, 60)

        built = self._fresh_clients(monkeypatch, fresh_handler)
        async with httpx.AsyncClient(transport=httpx.MockTransport(shared_handler)) as http:
            result = await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)
            assert not http.is_closed  # the caller's client is the caller's to close

        assert len(result) == 60
        assert shared == [0]
        assert fresh == [0, 20, 40]
        assert len(built) == 1 and built[0].is_closed

    async def test_proxied_page_gets_more_tries_with_short_sleeps(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    ) -> None:
        self._set_proxy(monkeypatch)
        import json

        def handler(req: httpx.Request) -> httpx.Response:
            offset = json.loads(req.read())["offset"]
            return _page(offset, 60) if offset == 0 else _challenge()

        built = self._fresh_clients(monkeypatch, handler)
        tries = workday_client.WORKDAY_CHALLENGE_PROXY_ATTEMPTS
        assert tries > workday_client.WORKDAY_CHALLENGE_LATER_PAGE_ATTEMPTS
        with caplog.at_level(logging.INFO, logger="api.services.workday_client"):
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                with pytest.raises(WorkdayBlockedError, match="out of tries"):
                    await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)

        challenge_sleeps = [s for s in self.slept if s > 0]
        assert len(challenge_sleeps) == tries - 1
        assert all(
            workday_client.WORKDAY_CHALLENGE_PROXY_MIN_SLEEP_SECONDS
            <= s <= workday_client.WORKDAY_CHALLENGE_PROXY_MAX_SLEEP_SECONDS
            for s in challenge_sleeps
        )
        assert len(built) == tries - 1
        assert all(c.is_closed for c in built)
        summary = [
            r.getMessage() for r in caplog.records
            if r.getMessage().startswith("workday_challenge_summary")
        ]
        assert f"challenges={tries} retries={tries - 1} recovered=0 exhausted=1" in summary[0]

    async def test_direct_pod_retries_on_the_shared_client_even_with_a_proxy(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._set_proxy(monkeypatch)
        built = self._fresh_clients(monkeypatch, lambda req: _page(0, 1))
        calls = {"n": 0}

        def handler(req: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            return _challenge() if calls["n"] == 1 else _page(0, 20)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            result = await fetch_jobs(PROVIDER_CONFIG_SLACK, http)  # wd12

        assert len(result) == 20
        assert calls["n"] == 2
        assert built == []

    async def test_blocked_error_names_the_egress_not_the_credentials(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._set_proxy(monkeypatch)
        self._fresh_clients(monkeypatch, lambda req: _challenge())

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req: _challenge()),
        ) as http:
            with pytest.raises(WorkdayBlockedError) as exc_info:
                await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)

        assert "egress=proxy" in str(exc_info.value)
        assert _PROXY_SECRET not in str(exc_info.value)

    # -- Bad exits that are not challenges (2026-12-16 logs: ConnectError,
    # ProxyError 502, "Server disconnected", ReadTimeout and plain 403 pages,
    # each of which used to fail the whole run on its first occurrence).

    @staticmethod
    def _plain_403() -> httpx.Response:
        # No cf-mitigated header and no Cloudflare marker: not a challenge.
        return httpx.Response(
            403, text="<html><style>body{font-family:Roboto}</style>Forbidden</html>",
        )

    @pytest.mark.parametrize(
        "error",
        [
            httpx.ConnectError(""),
            httpx.RemoteProtocolError("Server disconnected without sending a response."),
            httpx.ProxyError("502 NO_HOST_CONNECTION"),
            httpx.ReadTimeout(""),
        ],
        ids=lambda e: type(e).__name__,
    )
    async def test_proxied_transport_error_retries_on_a_fresh_client(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
        error: httpx.TransportError,
    ) -> None:
        self._set_proxy(monkeypatch)
        import json

        shared: list[int] = []
        fresh: list[int] = []

        def shared_handler(req: httpx.Request) -> httpx.Response:
            shared.append(json.loads(req.read())["offset"])
            raise error

        def fresh_handler(req: httpx.Request) -> httpx.Response:
            offset = json.loads(req.read())["offset"]
            fresh.append(offset)
            return _page(offset, 40)

        built = self._fresh_clients(monkeypatch, fresh_handler)
        with caplog.at_level(logging.INFO, logger="api.services.workday_client"):
            async with httpx.AsyncClient(transport=httpx.MockTransport(shared_handler)) as http:
                result = await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)

        assert len(result) == 40
        assert shared == [0]
        assert fresh == [0, 20]  # the client that passed carries page 2
        assert len(built) == 1 and built[0].is_closed
        messages = [r.getMessage() for r in caplog.records]
        retries = [m for m in messages if m.startswith("workday_challenge_retry")]
        assert len(retries) == 1
        assert f"kind={type(error).__name__}" in retries[0]
        summary = [m for m in messages if m.startswith("workday_challenge_summary")]
        assert "challenges=0 retries=1 recovered=1 exhausted=0 bad_exits=1" in summary[0]

    async def test_proxied_plain_403_retries_on_a_fresh_client(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._set_proxy(monkeypatch)
        import json

        shared: list[int] = []

        def shared_handler(req: httpx.Request) -> httpx.Response:
            shared.append(json.loads(req.read())["offset"])
            return self._plain_403()

        built = self._fresh_clients(
            monkeypatch, lambda req: _page(json.loads(req.read())["offset"], 20),
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(shared_handler)) as http:
            assert len(await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)) == 20

        assert shared == [0]
        assert len(built) == 1

    async def test_challenges_and_bad_exits_share_the_page_tries(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    ) -> None:
        self._set_proxy(monkeypatch)
        tries = workday_client.WORKDAY_CHALLENGE_PROXY_ATTEMPTS
        calls = {"n": 0}

        def handler(req: httpx.Request) -> httpx.Response:
            # Cycle through every kind of bad try; the page never passes.
            calls["n"] += 1
            kind = calls["n"] % 3
            if kind == 0:
                return _challenge()
            if kind == 1:
                raise httpx.ConnectError("")
            return self._plain_403()

        built = self._fresh_clients(monkeypatch, handler)
        with caplog.at_level(logging.INFO, logger="api.services.workday_client"):
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                with pytest.raises(httpx.HTTPError):
                    await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)

        # One budget of tries for the page, whatever mix of failures used it.
        assert calls["n"] == tries
        assert len(built) == tries - 1
        assert all(c.is_closed for c in built)
        summary = [
            r.getMessage() for r in caplog.records
            if r.getMessage().startswith("workday_challenge_summary")
        ]
        assert f"retries={tries - 1} recovered=0 exhausted=1" in summary[0]

    async def test_proxied_transport_error_out_of_tries_is_raised_as_itself(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._set_proxy(monkeypatch)

        def handler(req: httpx.Request) -> httpx.Response:
            raise httpx.RemoteProtocolError("Server disconnected without sending a response.")

        built = self._fresh_clients(monkeypatch, handler)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            with pytest.raises(httpx.RemoteProtocolError):
                await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)

        assert len(built) == workday_client.WORKDAY_CHALLENGE_PROXY_ATTEMPTS - 1
        assert all(c.is_closed for c in built)

    async def test_proxied_403_out_of_tries_is_a_plain_http_error(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # A 403 that never clears is still an ordinary HTTPStatusError, so the
        # task's retry strategy treats it as before (not as a Cloudflare block).
        self._set_proxy(monkeypatch)
        self._fresh_clients(monkeypatch, lambda req: self._plain_403())

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req: self._plain_403()),
        ) as http:
            with pytest.raises(httpx.HTTPStatusError) as exc_info:
                await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)

        assert not isinstance(exc_info.value, WorkdayRateLimitedError)
        assert exc_info.value.response.status_code == 403

    async def test_direct_pod_never_retries_a_transport_error_or_a_403(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Only proxied pods have a bad exit to swap; a direct failure is ours.
        self._set_proxy(monkeypatch, url=None)
        built = self._fresh_clients(monkeypatch, lambda req: _page(0, 1))
        calls = {"n": 0}

        def connect_error(req: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            raise httpx.ConnectError("")

        async with httpx.AsyncClient(transport=httpx.MockTransport(connect_error)) as http:
            with pytest.raises(httpx.ConnectError):
                await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)
        assert calls["n"] == 1

        calls["n"] = 0

        def forbidden(req: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            return self._plain_403()

        async with httpx.AsyncClient(transport=httpx.MockTransport(forbidden)) as http:
            with pytest.raises(httpx.HTTPStatusError):
                await fetch_jobs(PROVIDER_CONFIG_NVIDIA, http)
        assert calls["n"] == 1
        assert built == []
