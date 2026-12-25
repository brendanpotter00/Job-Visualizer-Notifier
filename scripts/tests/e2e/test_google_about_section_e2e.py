"""Real-DOM pin of Google's "About the job" markup, through a real browser.

Network-free. It needs a browser binary, so it is marked ``e2e`` and runs in
``.github/workflows/scraper-e2e.yml``. The browser-free half is
``tests/unit/test_google_about_section.py``.
"""

import pytest
from playwright.async_api import async_playwright

from google_jobs_scraper.parser import extract_about_section

# The section's shape on live job pages, 2026-12-25, with the text shortened.
_PAGE = """<!doctype html><html><body>
<div class="KwJkGe"><h3>Minimum qualifications:</h3><ul><li>A degree.</li></ul></div>
<div class="aG5W3"><h3>About the job</h3>{about}</div>
<div class="BDNOWe"><h3>Responsibilities</h3><ul><li>Ship weekly.</li></ul></div>
</body></html>"""


@pytest.mark.e2e
@pytest.mark.parametrize(
    "about, expected",
    [
        ("Build the app. <br><br>Ship it.", "Build the app.\n\nShip it."),
        ("<p>Build the app.</p><p>Ship it.</p>", "Build the app.\n\nShip it."),
        ("<p>Build the app.</p>US: $174000<br><br>Ship it.", "Build the app.\n\nUS: $174000\n\nShip it."),
        ("", None),
    ],
    ids=["no-paragraphs", "paragraphs", "paragraphs-then-text", "empty"],
)
async def test_reads_the_whole_section(about, expected):
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            await page.set_content(_PAGE.format(about=about))
            assert await extract_about_section(page) == expected
        finally:
            await browser.close()
