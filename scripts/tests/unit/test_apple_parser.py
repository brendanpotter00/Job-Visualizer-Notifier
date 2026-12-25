"""
Unit tests for Apple Jobs parser functions (apple_jobs_scraper/parser.py)
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from apple_jobs_scraper.parser import extract_job_id_from_url


class TestExtractJobIdFromUrl:
    """Tests for extract_job_id_from_url function"""

    def test_extract_job_id_with_location_code(self):
        """Extracts ID with location suffix (e.g., 200640732-0836)"""
        url = "/en-us/details/200640732-0836/software-qa-engineer?team=SFTWR"
        assert extract_job_id_from_url(url) == "200640732-0836"

    def test_extract_job_id_without_location_code(self):
        """Extracts ID without location suffix"""
        url = "/en-us/details/114438158/us-specialist-full-time?team=APPST"
        assert extract_job_id_from_url(url) == "114438158"


    def test_extract_job_id_no_match(self):
        """Returns None if no /details/ in URL"""
        assert extract_job_id_from_url("https://jobs.apple.com/en-us/search") is None
        assert extract_job_id_from_url("https://apple.com/careers") is None
        assert extract_job_id_from_url("/en-us/search?location=usa") is None

    def test_extract_job_id_malformed_url(self):
        """Returns None for malformed URL"""
        assert extract_job_id_from_url("not-a-url") is None
        assert extract_job_id_from_url("/en-us/details/") is None  # No ID after /details/
