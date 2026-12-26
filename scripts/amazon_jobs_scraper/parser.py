"""
Pure helpers for Amazon job data.

Amazon's careers site is served entirely from a JSON endpoint, so — unlike the
Google and Apple packages — there is no HTML list/detail page to parse here.
What remains are the URL helpers every scraper package exposes, kept in
``parser.py`` so the package shape stays uniform across scrapers.
"""

import re
from typing import Optional

# Canonical job paths look like /en/jobs/10496449/software-development-engineer
_JOB_ID_RE = re.compile(r"/jobs/(\d+)")


def extract_job_id_from_url(url: str) -> Optional[str]:
    """Pull the numeric requisition id out of an Amazon job URL.

    Used as the fallback id source in ``transform_to_job_model`` when a card
    somehow arrives without one.
    """
    if not url:
        return None
    match = _JOB_ID_RE.search(url)
    return match.group(1) if match else None
