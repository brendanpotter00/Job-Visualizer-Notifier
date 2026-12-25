"""Unit tests for extract_about_section (google_jobs_scraper/parser.py).

Google writes the "About the job" text in <p> tags on some job pages, straight
inside the section's <div> on others, and in a mix of both on the rest. Reading
only the <p> tags stored no description for about one job in six.

Browser-free: the page is mocked. The real-browser half is
``tests/e2e/test_google_about_section_e2e.py``.
"""

from unittest.mock import AsyncMock

import pytest

from google_jobs_scraper.parser import extract_about_section


def _element(text, paragraphs=()):
    return AsyncMock(
        inner_text=AsyncMock(return_value=text),
        query_selector_all=AsyncMock(
            return_value=[AsyncMock(inner_text=AsyncMock(return_value=p)) for p in paragraphs]
        ),
    )


def _page(section_text, paragraphs=()):
    qualifications = _element("Minimum qualifications:")
    about = _element("About the job")
    about.evaluate_handle = AsyncMock(return_value=_element(section_text, paragraphs))
    return AsyncMock(query_selector_all=AsyncMock(return_value=[qualifications, about]))


@pytest.mark.parametrize(
    "section_text, paragraphs, expected",
    [
        ("About the job\nBuild the app.\n\nShip it.", [], "Build the app.\n\nShip it."),
        (
            "About the job\n\nBuild the app.\n\nShip it.",
            ["Build the app.", "Ship it."],
            "Build the app.\n\nShip it.",
        ),
        (
            "About the job\n\nBuild the app.\n\nUS: $174000 - $252000 (USD)",
            ["Build the app."],
            "Build the app.\n\nUS: $174000 - $252000 (USD)",
        ),
        ("About the job\n \nBuild the app.", [""], "Build the app."),
    ],
    ids=["no-paragraphs", "paragraphs", "paragraphs-then-text", "empty-paragraph"],
)
async def test_reads_the_whole_section(section_text, paragraphs, expected):
    assert await extract_about_section(_page(section_text, paragraphs)) == expected


async def test_section_with_only_a_heading_is_none():
    assert await extract_about_section(_page("About the job")) is None


async def test_page_without_the_section_is_none():
    page = AsyncMock(query_selector_all=AsyncMock(return_value=[_element("Responsibilities")]))
    assert await extract_about_section(page) is None
