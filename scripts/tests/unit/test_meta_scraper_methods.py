"""Unit tests for MetaJobsScraper's synchronous helper methods."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from shared.constants import SourceId
from shared.models import JobListing
from shared.posted_date import effective_posted_date
from meta_jobs_scraper.config import INCLUDE_TITLE_KEYWORDS
from meta_jobs_scraper.scraper import MetaJobsScraper


def _card(job_id="j1", title="Software Engineer, Infra", location="Menlo Park, CA"):
    return {
        "id": job_id,
        "title": title,
        "location": location,
        "department": "Infrastructure — Data Platform",
        "job_url": f"https://www.metacareers.com/profile/job_details/{job_id}",
        "company": "meta",
        "raw": {"id": job_id, "title": title},
    }


class TestIdentity:

    def test_source_id(self, meta_scraper):
        assert meta_scraper.SOURCE_ID == SourceId.META == "meta_scraper"

    def test_search_queries(self, meta_scraper):
        assert meta_scraper.get_search_queries() == ["all"]

    def test_defaults(self):
        s = MetaJobsScraper()
        assert s.headless is True
        assert s.detail_scrape is False


class TestTransformToJobModel:
    def test_core_fields(self, meta_scraper):
        job = meta_scraper.transform_to_job_model(_card())
        assert isinstance(job, JobListing)
        assert job.id == "j1"
        assert job.title == "Software Engineer, Infra"
        assert job.company == "meta"
        assert job.location == "Menlo Park, CA"
        assert job.url == "https://www.metacareers.com/profile/job_details/j1"
        assert job.source_id == SourceId.META
        assert job.status == "OPEN"

    def test_posted_on_is_none(self, meta_scraper):
        """Meta's list query carries no posted date."""
        assert meta_scraper.transform_to_job_model(_card()).posted_on is None

    def test_first_seen_at_is_effective_posted_date(self, meta_scraper):
        job = meta_scraper.transform_to_job_model(_card())
        # posted_on is None ⇒ effective date is first sight (created_at)
        assert job.first_seen_at == job.created_at
        assert job.first_seen_at == effective_posted_date(None, job.created_at)

    def test_details_shape(self, meta_scraper):
        job = meta_scraper.transform_to_job_model(_card())
        assert job.details["description"] is None
        assert job.details["department"] == "Infrastructure — Data Platform"
        assert job.details["apply_url"] == "https://www.metacareers.com/profile/job_details/j1"
        assert job.details["raw"] == {"id": "j1", "title": "Software Engineer, Infra"}

    def test_details_scraped_false(self, meta_scraper):
        assert meta_scraper.transform_to_job_model(_card()).details_scraped is False


class TestDeduplicateJobs:
    def test_dedupes_by_id_returns_joblistings(self, meta_scraper):
        cards = [_card("j1"), _card("j1"), _card("j2")]
        jobs = meta_scraper.deduplicate_jobs(cards)
        assert all(isinstance(j, JobListing) for j in jobs)
        assert [j.id for j in jobs] == ["j1", "j2"]

    def test_skips_blank_ids(self, meta_scraper):
        jobs = meta_scraper.deduplicate_jobs([{"id": "", "title": "x"}, _card("j9")])
        assert [j.id for j in jobs] == ["j9"]


class TestFilterJob:
    @pytest.mark.parametrize("title", [
        "Software Engineer, Infrastructure",
        "Data Scientist, Ads",
        "Security Engineer, Privacy",
    ])
    def test_keeps_technical(self, meta_scraper, title):
        assert meta_scraper.filter_job(title) is True

    @pytest.mark.parametrize("title", [
        "Technical Recruiter",
        "Account Executive, Reality Labs",
        "Human Resources Business Partner",
        "Content Moderator, Trust and Safety",
    ])
    def test_drops_non_technical(self, meta_scraper, title):
        assert meta_scraper.filter_job(title) is False

    def test_threat_is_not_matched_by_hr(self, meta_scraper):
        """Regression: bare substring "HR" matches T-h-r-eat."""
        assert meta_scraper.filter_job("Software Engineer, Threat Intelligence") is True


class TestFilterJobInterns:
    """Intern postings are kept, and "intern" matches only as a whole word.

    The intern-only titles contain no other include keyword (asserted first,
    with a plain substring check), so they are dropped if "intern" leaves
    INCLUDE_TITLE_KEYWORDS. The false friends would pass a naive substring
    match on "intern"; whole-word matching must drop them.
    """

    @staticmethod
    def _has_no_other_include_keyword(title):
        lowered = title.lower()
        return not any(
            kw.lower() in lowered for kw in INCLUDE_TITLE_KEYWORDS if kw != "intern"
        )

    @pytest.mark.parametrize("title", [
        "PhD Intern",
        "Quant Internship",
        "Summer Interns Program",
        "Summer Internships",
        # Live titles from the real board (2026-11-27):
        "Signal Integrity Intern",
    ])
    def test_keeps_intern_only_titles(self, meta_scraper, title):
        assert self._has_no_other_include_keyword(title), title
        assert meta_scraper.filter_job(title) is True


    @pytest.mark.parametrize("title", [
        "Internet Policy Lead",
        "Internal Communications Partner",
        "International Growth Strategist",
    ])
    def test_drops_intern_false_friends(self, meta_scraper, title):
        assert self._has_no_other_include_keyword(title), title
        assert meta_scraper.filter_job(title) is False

    @pytest.mark.parametrize("title", [
        "Recruiting Intern",
        "Human Resources Intern",
    ])
    def test_exclude_still_beats_intern(self, meta_scraper, title):
        assert meta_scraper.filter_job(title) is False


class TestFilterLocation:
    """The US filter against Meta's REAL ``City, ST`` location format.

    Meta writes ``Menlo Park, CA`` (never ``…, United States``), joins multiple
    locations with ``, ``, marks US remote as ``Remote, US``, and spells non-US
    countries out in full. The old ``"United States"`` substring matched none of
    these and silently dropped every job — these cases pin the real format.
    """

    @pytest.mark.parametrize("loc", [
        "Menlo Park, CA",                       # single City, ST
        "Washington, DC",                       # DC
        "Lebanon, IN",                          # Indiana (a 2-letter that is also a word)
        "Remote, US",                           # US remote
        "Menlo Park, CA, New York, NY",         # multiple US locations joined
        "London, UK, Menlo Park, CA",           # mixed US + non-US counts as US
        "Menlo Park, Florida",                  # spelled-out state name
    ])
    def test_keeps_us(self, meta_scraper, loc):
        assert meta_scraper.filter_location(loc) is True

    @pytest.mark.parametrize("loc", [
        "London, UK",
        "Singapore",
        "Bangalore, India",                     # India spelled out, NOT the code IN
        "Remote, UK",                           # non-US remote is dropped
        "Tbilisi, Georgia",                     # the COUNTRY Georgia, not the US state
    ])
    def test_drops_non_us(self, meta_scraper, loc):
        assert meta_scraper.filter_location(loc) is False

    def test_missing_location_is_dropped(self, meta_scraper):
        assert meta_scraper.filter_location(None) is False
        assert meta_scraper.filter_location("") is False

    def test_case_insensitive(self, meta_scraper):
        assert meta_scraper.filter_location("AUSTIN, TX") is True
        assert meta_scraper.filter_location("menlo park, ca") is True
