"""Real-DOM pin of Google's job page markup, through a real Playwright engine.

A Google job page lists ~20 other jobs before the job itself, and those cards
share the job's own location classes. Reading the first match gave 447 of 514
open Google jobs a wrong location (measured 2026-12-24).

Serves ``fixtures/job_detail_page.html`` at a job URL, so it is network-free and
deterministic. It needs a browser binary, so it is marked ``e2e`` and runs in
``.github/workflows/scraper-e2e.yml``. The browser-free half is
``TestExtractJobLocation`` in ``tests/unit/test_parser_helpers.py``.
"""

import pytest
from playwright.async_api import async_playwright

from google_jobs_scraper.parser import extract_job_location

JOB_URL = (
    "https://www.google.com/about/careers/applications/jobs/results/"
    "114423471240291014-software-engineer-iii-cloud?location=United%20States"
)


@pytest.mark.e2e
async def test_location_comes_from_the_job_not_the_side_list(html_fixture):
    html = html_fixture("job_detail_page.html")
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            await page.route(
                "**/*", lambda route: route.fulfill(body=html, content_type="text/html")
            )
            await page.goto(JOB_URL)

            # ROOT-CAUSE PIN: the bare class matches a side-list card first.
            first = await page.query_selector("span.pwO9Dc")
            assert "Beijing" in await first.inner_text()

            # The job's own record has the place hidden behind "+1 more".
            assert await extract_job_location(page) == (
                "Mountain View, CA, USA; San Francisco, CA, USA; New York, NY, USA"
            )

            # Without that record: the two places beside the title.
            await page.evaluate("document.querySelector('script').remove()")
            assert await extract_job_location(page) == (
                "Mountain View, CA, USA; San Francisco, CA, USA"
            )

            # With neither, nothing: never a neighbour's location.
            await page.evaluate("document.querySelector('.op1BBf').remove()")
            assert await extract_job_location(page) is None
        finally:
            await browser.close()
