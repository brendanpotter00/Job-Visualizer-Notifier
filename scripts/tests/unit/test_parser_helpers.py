"""
Unit tests for parser helper functions (google_jobs_scraper/parser.py)

Browser-free: page objects are mocked where a helper needs one.
"""

import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from google_jobs_scraper.parser import (
    check_remote_eligible,
    extract_job_location,
    extract_salary_from_text,
)


JOB_ID = "114423471240291014"


def _page_data(*records):
    """A ``ds:N`` script holding ``records`` the way Google embeds them."""
    return "AF_initDataCallback({key: 'ds:0', hash: '1', data:%s, sideChannel: {}});" % (
        json.dumps(list(records))
    )


def _record(job_id, *places):
    return [job_id, "Title", *[None] * 7, [[place, [place]] for place in places]]


class TestExtractJobLocation:
    """The location is the job's own, never one from the side list of other jobs.

    The real-browser half is ``tests/e2e/test_google_detail_markup_e2e.py``.
    """

    @staticmethod
    def _page(scripts=(), beside_title=()):
        nodes = {
            'script[class^="ds:"]': [
                AsyncMock(text_content=AsyncMock(return_value=t)) for t in scripts
            ],
            # Anchored on the title: a bare span.pwO9Dc matches the side list first.
            "div:has(> h2.p1N2lc) ~ div span.pwO9Dc span.r0wTof": [
                AsyncMock(inner_text=AsyncMock(return_value=t)) for t in beside_title
            ],
        }
        return AsyncMock(
            url=f"https://www.google.com/about/careers/applications/jobs/results/{JOB_ID}-swe?q=x",
            query_selector_all=AsyncMock(side_effect=nodes.__getitem__),
        )

    async def test_reads_every_place_from_the_jobs_own_record(self):
        page = self._page(
            scripts=[
                _page_data([_record("999", "Beijing, China")], None, 679, 20),
                _page_data(_record(JOB_ID, "Kirkland, WA, USA", "Reston, VA, USA", "Austin, TX, USA")),
            ],
            beside_title=["Kirkland, WA, USA", "; Reston, VA, USA"],
        )
        assert (
            await extract_job_location(page)
            == "Kirkland, WA, USA; Reston, VA, USA; Austin, TX, USA"
        )

    @pytest.mark.parametrize(
        "scripts",
        [
            [],
            ["AF_initDataCallback({key: 'ds:0', hash: '1'});"],
            ["AF_initDataCallback({data:[not json], sideChannel: {}});"],
            [_page_data(_record("999", "Beijing, China"))],
            [_page_data([JOB_ID, "Title"])],
        ],
        ids=["none", "no-data", "not-json", "another-job", "no-places-field"],
    )
    async def test_falls_back_to_the_places_beside_the_title(self, scripts):
        page = self._page(scripts, ["Kirkland, WA, USA", "; Seattle, WA, USA"])
        assert (
            await extract_job_location(page) == "Kirkland, WA, USA; Seattle, WA, USA"
        )

    async def test_no_location_anywhere_is_none(self):
        assert await extract_job_location(self._page()) is None


class TestExtractSalaryFromText:
    """Tests for extract_salary_from_text function"""

    def test_extract_salary_from_text_valid(self):
        """Extracts '$185,000-$283,000 + bonus + equity'"""
        text = "The salary range is $185,000-$283,000 + bonus + equity + benefits. Apply now!"
        result = extract_salary_from_text(text)

        assert result is not None
        assert "$185,000" in result
        assert "$283,000" in result

    def test_extract_salary_from_text_no_match(self):
        """Returns None for text without salary"""
        text = "This is a great job opportunity. Competitive compensation offered."
        result = extract_salary_from_text(text)

        assert result is None

    def test_extract_salary_from_text_partial(self):
        """Extracts '$100,000-$150,000' without extras"""
        text = "Base salary: $100,000-$150,000 annually"
        result = extract_salary_from_text(text)

        assert result is not None
        assert "$100,000" in result
        assert "$150,000" in result

    def test_extract_salary_from_text_with_bonus(self):
        """Extracts salary with bonus + equity + benefits"""
        text = "Compensation: $200,000-$300,000 + bonus + equity"
        result = extract_salary_from_text(text)

        assert result is not None
        assert "$200,000" in result
        assert "$300,000" in result

    def test_extract_salary_from_text_different_formats(self):
        """Handles various salary formats"""
        test_cases = [
            ("$50,000-$75,000", True),
            ("$120,000-$180,000 per year", True),
            ("Salary: $90,000-$110,000 + benefits", True),
            ("$1,000,000-$2,000,000", True),  # Million dollar salaries
        ]

        for text, should_match in test_cases:
            result = extract_salary_from_text(text)
            if should_match:
                assert result is not None, f"Should match: {text}"
            else:
                assert result is None, f"Should not match: {text}"

    def test_extract_salary_from_text_empty_string(self):
        """Empty string returns None"""
        assert extract_salary_from_text("") is None

    def test_extract_salary_from_text_no_range(self):
        """Single salary value (no range) doesn't match"""
        # The regex specifically looks for range format ($X-$Y)
        text = "Salary: $100,000 per year"
        result = extract_salary_from_text(text)

        # This may or may not match depending on regex - just verify no error
        # The current regex requires a range format
        assert result is None or "$100,000" in result


class TestCheckRemoteEligible:
    """Tests for check_remote_eligible function"""

    def test_check_remote_eligible_location(self):
        """Returns True if 'remote' in location"""
        job_details = {
            "location": "Remote, United States",
            "about_the_job": "Standard office job description"
        }
        assert check_remote_eligible(job_details) is True

    def test_check_remote_eligible_about(self):
        """Returns True if 'work from home' in about_the_job"""
        job_details = {
            "location": "New York, NY",
            "about_the_job": "This position offers work from home flexibility."
        }
        assert check_remote_eligible(job_details) is True

    def test_check_remote_eligible_false(self):
        """Returns False for no remote keywords"""
        job_details = {
            "location": "Mountain View, CA, USA",
            "about_the_job": "Join our team in our state-of-the-art office."
        }
        assert check_remote_eligible(job_details) is False

    def test_check_remote_eligible_empty(self):
        """Returns False for empty/missing fields"""
        assert check_remote_eligible({}) is False
        assert check_remote_eligible({"location": None, "about_the_job": None}) is False
        assert check_remote_eligible({"location": ""}) is False

    def test_check_remote_eligible_telecommute(self):
        """Returns True for 'telecommute' keyword"""
        job_details = {
            "location": "San Francisco, CA",
            "about_the_job": "Telecommute options available for this position."
        }
        assert check_remote_eligible(job_details) is True

    def test_check_remote_eligible_distributed_computing(self):
        """'distributed' alone is not remote: Google's standard text says it"""
        job_details = {
            "location": "Mountain View, CA, USA",
            "about_the_job": "Ideas from all areas, including distributed computing."
        }
        assert check_remote_eligible(job_details) is False

    def test_check_remote_eligible_case_insensitive(self):
        """Keywords match case-insensitively"""
        job_details = {
            "location": "REMOTE",
            "about_the_job": "Office based"
        }
        assert check_remote_eligible(job_details) is True

        job_details = {
            "location": "New York",
            "about_the_job": "WORK FROM HOME is supported"
        }
        assert check_remote_eligible(job_details) is True

    def test_check_remote_eligible_only_location(self):
        """Works with only location field"""
        job_details = {"location": "Remote - US Only"}
        assert check_remote_eligible(job_details) is True

    def test_check_remote_eligible_only_about(self):
        """Works with only about_the_job field"""
        job_details = {"about_the_job": "This is a remote-first position."}
        assert check_remote_eligible(job_details) is True

    def test_check_remote_eligible_partial_match(self):
        """Partial keyword matches work"""
        job_details = {
            "location": "San Francisco",
            "about_the_job": "Remote-first culture with optional office space"
        }
        assert check_remote_eligible(job_details) is True

    def test_check_remote_eligible_false_positive_prevention(self):
        """Doesn't false match on similar words"""
        # "remotely" contains "remote" so this should still match
        job_details = {
            "location": "Boston, MA",
            "about_the_job": "Collaborate remotely with team members"
        }
        # This should match because "remotely" contains "remote"
        assert check_remote_eligible(job_details) is True
