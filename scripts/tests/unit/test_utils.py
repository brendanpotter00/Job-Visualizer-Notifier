"""
Unit tests for utility functions (google_jobs_scraper/utils.py)
"""

import pytest
from datetime import datetime

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from google_jobs_scraper.utils import (
    should_include_job,
    extract_job_id_from_url,
    get_iso_timestamp
)
from google_jobs_scraper.config import (
    INCLUDE_TITLE_KEYWORDS as GOOGLE_INCLUDE_KEYWORDS,
    EXCLUDE_TITLE_KEYWORDS as GOOGLE_EXCLUDE_KEYWORDS,
)
from shared.utils import title_matches_keyword


class TestTitleMatchesKeyword:
    """Direct unit tests for the shared title_matches_keyword helper.

    Pins BOTH branches independently of the scraper filters:
    - "intern" is whole-word matched (not a substring), accepting the real
      forms intern/interns/internship/internships but rejecting false friends
      like internet/international/internal and verb forms interned/interning.
    - "HR" is whole-word matched too (see TestHrExcludeKeyword).
    - Every OTHER keyword keeps plain case-insensitive SUBSTRING matching. The
      substring assertions are the regression-catcher: if someone later makes
      all keywords whole-word, "ML" in "HTML Designer" would stop matching and
      these tests fail loudly.
    """

    # --- Whole-word "intern" branch -------------------------------------

    def test_intern_real_forms_match(self):
        # Exact base word plus the accepted plural/ship variants.
        assert title_matches_keyword("intern", "Software Engineering Intern") is True
        assert title_matches_keyword("intern", "Backend Interns Cohort") is True
        assert title_matches_keyword("intern", "Quant Internship") is True
        # Fully plural variant (intern + ship + s) must be covered explicitly.
        assert title_matches_keyword("intern", "Summer Internships Program") is True

    def test_intern_false_friends_do_not_match(self):
        # Words that merely contain "intern" as a substring must NOT match.
        assert title_matches_keyword("intern", "Internet Policy Lead") is False
        assert title_matches_keyword("intern", "International Tax Analyst") is False
        assert title_matches_keyword("intern", "Internal Communications Partner") is False

    def test_intern_verb_forms_do_not_match(self):
        # "interned" / "interning" are not the accepted noun forms.
        assert title_matches_keyword("intern", "Previously Interned Here") is False
        assert title_matches_keyword("intern", "Currently Interning Engineer") is False

    def test_intern_word_boundary_punctuation_and_hyphen(self):
        # Trailing-comma and leading-hyphen still bound the whole word.
        assert title_matches_keyword("intern", "Software Engineer, Intern") is True
        assert title_matches_keyword("intern", "Co-Intern") is True

    # --- Substring-fallback branch (regression-catcher) -----------------

    def test_other_keyword_matches_as_substring(self):
        # The whole that fails loudly if all keywords become whole-word.
        assert title_matches_keyword("ML", "HTML Designer") is True
        assert title_matches_keyword("software", "Senior Software Engineer") is True

    def test_other_keyword_non_substring_returns_false(self):
        assert title_matches_keyword("python", "Data Scientist") is False


class TestShouldIncludeJob:
    """Tests for should_include_job function"""

    @pytest.fixture
    def include_keywords(self):
        return ["software", "engineer", "developer", "data"]

    @pytest.fixture
    def exclude_keywords(self):
        return ["recruiter", "sales", "manager", "intern"]

    def test_should_include_job_matches_include(self, include_keywords, exclude_keywords):
        """Title with include keyword returns True"""
        assert should_include_job("Software Engineer", include_keywords, exclude_keywords) is True
        assert should_include_job("Data Scientist", include_keywords, exclude_keywords) is True
        assert should_include_job("Senior Developer", include_keywords, exclude_keywords) is True

    def test_should_include_job_exclude_takes_priority(self, include_keywords, exclude_keywords):
        """Exclude wins over include when both match"""
        # "Software Recruiter" has both "software" (include) and "recruiter" (exclude)
        # Exclude should win
        assert should_include_job("Software Recruiter", include_keywords, exclude_keywords) is False
        assert should_include_job("Sales Software Developer", include_keywords, exclude_keywords) is False

    def test_should_include_job_no_match(self, include_keywords, exclude_keywords):
        """No matching keywords returns False"""
        assert should_include_job("Product Designer", include_keywords, exclude_keywords) is False
        assert should_include_job("Marketing Analyst", include_keywords, exclude_keywords) is False

    def test_should_include_job_partial_match(self, include_keywords, exclude_keywords):
        """Partial keyword matches work (substring matching)"""
        # "software" is in "software-engineer"
        assert should_include_job("software-engineer-iii", include_keywords, exclude_keywords) is True
        # "developer" is in "developers"
        assert should_include_job("Android Developers Team Lead", include_keywords, exclude_keywords) is True


class TestHrExcludeKeyword:
    """"HR" drops HR jobs, not titles that merely contain the letters."""

    @pytest.mark.parametrize("title", [
        "Software Engineer, Chrome",
        "Security Software Engineer, Threat Detection",
        "Software Engineer, Synchronization",
        "Software Engineer, Christmas Campaigns",
    ])
    def test_words_containing_hr_do_not_match(self, title):
        assert title_matches_keyword("HR", title) is False
        assert should_include_job(title, GOOGLE_INCLUDE_KEYWORDS, GOOGLE_EXCLUDE_KEYWORDS) is True

    @pytest.mark.parametrize("title", [
        "HR Systems Engineer",
        "Software Engineer, HR",
        "hr/payroll software developer",
        "HRIS Systems Engineer",
        "HRBP, Software Engineering",
        "HRMS Software Engineer",
    ])
    def test_hr_titles_are_excluded(self, title):
        assert title_matches_keyword("HR", title) is True
        assert should_include_job(title, GOOGLE_INCLUDE_KEYWORDS, GOOGLE_EXCLUDE_KEYWORDS) is False


class TestGoogleConfigIncludesInterns:
    """Intern postings must pass the real Google config filter (not be dropped)."""

    def _included(self, title):
        return should_include_job(title, GOOGLE_INCLUDE_KEYWORDS, GOOGLE_EXCLUDE_KEYWORDS)

    def test_intern_titles_are_included(self):
        # Standard SWE intern title (also matches "software"/"engineer")
        assert self._included("Software Engineer Intern") is True
        # Titles whose ONLY matching include keyword is the whole word "intern"
        assert self._included("STEP Intern") is True
        assert self._included("PhD Intern") is True


class TestExtractJobIdFromUrl:
    """Tests for extract_job_id_from_url function"""

    def test_extract_job_id_from_url_valid(self):
        """Extracts ID before first hyphen"""
        url = "https://www.google.com/about/careers/applications/jobs/results/114423471240291014-software-engineer-iii-cloud"
        assert extract_job_id_from_url(url) == "114423471240291014"

    def test_extract_job_id_from_url_no_match(self):
        """Returns None if no /jobs/results/ in URL"""
        assert extract_job_id_from_url("https://www.google.com/about/careers") is None
        assert extract_job_id_from_url("https://example.com/job/12345") is None
        assert extract_job_id_from_url("not-a-url") is None

    def test_extract_job_id_from_url_relative(self):
        """Works with relative URLs (requires leading slash)"""
        assert extract_job_id_from_url("/jobs/results/12345-test") == "12345"
        assert extract_job_id_from_url("/jobs/results/67890-another-job") == "67890"


class TestGetIsoTimestamp:
    """Tests for get_iso_timestamp function"""

    def test_get_iso_timestamp_format(self):
        """Returns valid ISO 8601 with Z suffix"""
        timestamp = get_iso_timestamp()

        # Should end with Z
        assert timestamp.endswith("Z")

        # Should be parseable as ISO format (without the Z)
        iso_part = timestamp.rstrip("Z")
        try:
            datetime.fromisoformat(iso_part)
            parsed = True
        except ValueError:
            parsed = False

        assert parsed is True

    def test_get_iso_timestamp_is_recent(self):
        """Timestamp is close to current time (within 1 second)"""
        before = datetime.utcnow()
        timestamp = get_iso_timestamp()
        after = datetime.utcnow()

        # Parse the timestamp
        iso_part = timestamp.rstrip("Z")
        ts_datetime = datetime.fromisoformat(iso_part)

        # Should be between before and after
        assert before <= ts_datetime <= after
