"""The digest email as rendered (services/email_digest_render.py, PLAN §5).

Everything here renders a real email through ``render_digest`` /
``digest_subject`` and inspects the output: the subject and preheader, every
link (decoded back through the token verifiers), the unsubscribe headers, the
footer, HTML escaping and the logo fallback. No database.
"""

from __future__ import annotations

import html
import re
from datetime import datetime, timedelta, timezone

import pytest

from api.config import Settings, settings
from api.services.email_digest_render import (
    TaxonomyLabels,
    digest_preheader,
    digest_subject,
    render_digest,
    since_phrase,
)
from api.services.email_digest_selection import DigestJob, UserSearchFilters
from api.services.email_tokens import verify_click_token, verify_unsubscribe_token

# 5pm in Chicago (CST) on 2026-12-01, the run's "now".
NOW = datetime(2026, 12, 1, 23, 0, tzinfo=timezone.utc)
YESTERDAY_5PM = NOW - timedelta(days=1)
SITE = "https://onesecondswe.dev"
CONFIG = Settings(_env_file=None, public_site_url=SITE + "/")
FOOTER = (
    "We only email when more than one new job matches them, and never more than once a day."
)

LABELS = TaxonomyLabels(
    categories={
        "software_engineering": "Software Engineering",
        "product_manager": "Product Manager",
        "business_ops": "Business & Operations",
    },
    subcategories={
        "backend": "Backend",
        "full_stack": "Full Stack",
        "ai_engineering": "AI Engineering",
        "devops_sre": "DevOps & Site Reliability",
        "sales": "Sales",
    },
    levels={"mid": "Mid", "senior": "Senior"},
)


@pytest.fixture(autouse=True)
def clean_tables():
    """No database here: replace conftest's autouse truncation."""
    yield


@pytest.fixture(autouse=True)
def link_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "email_link_secret", "render-test-secret")


def _filters(**overrides: object) -> UserSearchFilters:
    base: dict = {
        "categories": None,
        "subcategories": None,
        "levels": None,
        "companies": None,
        "company_categories": None,
        "locations": None,
        "include": None,
        "exclude": None,
        "owned_source_ids": None,
    }
    base.update(overrides)
    return UserSearchFilters(**base)


def _job(job_id: str, **overrides: object) -> DigestJob:
    base: dict = {
        "source_id": "greenhouse_api",
        "job_id": job_id,
        "title": f"Software Engineer {job_id}",
        "company_id": "openai",
        "company_name": "OpenAI",
        "location": "San Francisco, CA",
        "url": f"https://boards.example.com/openai/jobs/{job_id}?gh_src=x&y=1",
        "posted_at": NOW - timedelta(hours=3),
        "created_at": NOW - timedelta(hours=2),
        "category": "software_engineering",
        "level": "mid",
        "subcategories": ["backend"],
        "classify_confidence": 0.97,
        "subcategory_confidence": 0.95,
        "clears_bar": True,
    }
    base.update(overrides)
    return DigestJob(**base)


def _render(jobs: list[DigestJob], **overrides: object):
    kwargs: dict = {
        "send_id": 4242,
        "user_id": "user-abc",
        "jobs": jobs,
        "total_count": len(jobs),
        "filters": _filters(categories=["software_engineering"], subcategories=["backend"]),
        "labels": LABELS,
        "window_start": YESTERDAY_5PM,
        "now": NOW,
        "config": CONFIG,
    }
    kwargs.update(overrides)
    return render_digest(**kwargs)


def _hrefs(page: str) -> list[str]:
    return [html.unescape(href) for href in re.findall(r'href="([^"]*)"', page)]


# --- subject -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("count", "filters", "subject"),
    [
        (
            5,
            _filters(
                categories=["software_engineering"],
                subcategories=["backend"],
                locations=["San Francisco, CA, US"],
            ),
            "5 new backend jobs in San Francisco",
        ),
        (1, _filters(subcategories=["backend"]), "1 new backend job"),
        # Two specialties: fall back to the one category.
        (
            3,
            _filters(categories=["software_engineering"], subcategories=["backend", "full_stack"]),
            "3 new software engineering jobs",
        ),
        # A non-SWE category skips the subcategory filter, so "backend" would lie.
        (
            4,
            _filters(categories=["product_manager", "software_engineering"], subcategories=["backend"]),
            "4 new jobs",
        ),
        # A non-SWE specialty narrows its own category, so it names the email.
        (3, _filters(categories=["business_ops"], subcategories=["sales"]), "3 new sales jobs"),
        # ...but not once a category it does not belong to rides along whole.
        (
            3,
            _filters(categories=["software_engineering", "business_ops"], subcategories=["sales"]),
            "3 new jobs",
        ),
        (2, _filters(categories=["product_manager"]), "2 new product manager jobs"),
        (7, _filters(), "7 new jobs"),
        # Two locations: no city.
        (7, _filters(locations=["Austin, TX, US", "Dallas, TX, US"]), "7 new jobs"),
        (2, _filters(locations=["United States"]), "2 new jobs in United States"),
        # Acronyms and brand casing survive mid-sentence.
        (2, _filters(subcategories=["ai_engineering"]), "2 new AI engineering jobs"),
        (2, _filters(subcategories=["devops_sre"]), "2 new DevOps & site reliability jobs"),
    ],
)
def test_subject_names_the_one_role_and_the_one_city(count, filters, subject):
    assert digest_subject(count, filters, LABELS) == subject


def test_a_test_send_subject_is_prefixed():
    assert (
        digest_subject(2, _filters(subcategories=["backend"]), LABELS, test_mode=True)
        == "[TEST] 2 new backend jobs"
    )


def test_the_subject_counts_every_cleared_job_not_just_the_listed_ones():
    rendered = _render([_job("1"), _job("2")], total_count=14)
    assert rendered.subject == "14 new backend jobs"
    assert "14 new jobs match your filters" in rendered.html
    assert "+12 more" in rendered.html
    assert "+12 more." in rendered.text


# --- preheader ---------------------------------------------------------------


def test_preheader_names_three_companies_then_counts_the_rest():
    jobs = [
        _job("1", company_name="OpenAI"),
        _job("2", company_name="OpenAI"),
        _job("3", company_name="Reddit"),
        _job("4", company_name="Slack"),
        _job("5", company_name="Stripe"),
        _job("6", company_name="Figma"),
    ]
    assert (
        digest_preheader(jobs, since_phrase(YESTERDAY_5PM, NOW))
        == "OpenAI, Reddit, Slack and 2 more, new since yesterday at 5pm CT."
    )


@pytest.mark.parametrize(
    ("names", "phrase"),
    [
        (["OpenAI"], "OpenAI"),
        (["OpenAI", "Reddit"], "OpenAI and Reddit"),
        (["OpenAI", "Reddit", "Slack"], "OpenAI, Reddit and Slack"),
    ],
)
def test_preheader_with_three_or_fewer_companies(names, phrase):
    jobs = [_job(str(i), company_name=name) for i, name in enumerate(names)]
    assert digest_preheader(jobs, "today at 9am CT") == f"{phrase}, new since today at 9am CT."


def test_the_preheader_is_the_hidden_first_text_of_the_email():
    rendered = _render([_job("1"), _job("2", company_name="Reddit", company_id="reddit")])
    hidden = re.search(r'<div style="display:none;[^"]*">([^<]*)</div>', rendered.html)
    assert hidden is not None
    assert html.unescape(hidden.group(1)) == rendered.preheader
    assert rendered.preheader == "OpenAI and Reddit, new since yesterday at 5pm CT."


def test_since_phrase_says_the_time_in_chicago():
    assert since_phrase(NOW - timedelta(hours=1), NOW) == "today at 4pm CT"
    assert since_phrase(YESTERDAY_5PM + timedelta(minutes=7), NOW) == "yesterday at 5:07pm CT"
    assert since_phrase(NOW - timedelta(days=6), NOW) == "Nov 25 at 5pm CT"


# --- links and headers -------------------------------------------------------


def test_every_job_link_is_a_signed_click_link_for_this_send_and_job():
    jobs = [_job("1"), _job("2", source_id="ashby_api", url="https://jobs.example.com/b")]
    rendered = _render(jobs)
    click_links = [href for href in _hrefs(rendered.html) if "/c/" in href]
    # Title and View for each job, nothing else.
    assert click_links == [
        rendered.click_urls[0],
        rendered.click_urls[0],
        rendered.click_urls[1],
        rendered.click_urls[1],
    ]
    for job, url in zip(jobs, rendered.click_urls):
        assert url.startswith(f"{SITE}/c/")
        token = verify_click_token(url.removeprefix(f"{SITE}/c/"))
        assert token is not None
        assert (token.send_id, token.source_id, token.job_id, token.url) == (
            4242,
            job.source_id,
            job.job_id,
            job.url,
        )
        assert url in rendered.text
    # The posting's own URL never appears unwrapped: every click is counted.
    assert jobs[0].url not in rendered.html
    assert jobs[0].url not in rendered.text


def test_see_all_edit_filters_and_unsubscribe_links():
    rendered = _render([_job("1"), _job("2")])
    hrefs = _hrefs(rendered.html)
    assert f"{SITE}/jobs?utm_source=email&utm_medium=digest" in hrefs
    assert f"{SITE}/saved-filters?utm_source=email&utm_medium=digest" in hrefs
    assert rendered.unsubscribe_url in hrefs
    assert rendered.unsubscribe_url.startswith(f"{SITE}/u/")
    token = verify_unsubscribe_token(rendered.unsubscribe_url.removeprefix(f"{SITE}/u/"))
    assert token is not None and token.user_id == "user-abc"
    # No email address in any link, and nothing points at a path we do not serve.
    for href in hrefs:
        assert "@" not in href
        assert href.startswith(f"{SITE}/c/") or href in {
            f"{SITE}/jobs?utm_source=email&utm_medium=digest",
            f"{SITE}/saved-filters?utm_source=email&utm_medium=digest",
            rendered.unsubscribe_url,
        }
    for line in (
        f"See all your matches on onesecondswe: {SITE}/jobs?utm_source=email&utm_medium=digest",
        f"Edit your filters: {SITE}/saved-filters?utm_source=email&utm_medium=digest",
        f"Unsubscribe: {rendered.unsubscribe_url}",
    ):
        assert line in rendered.text


def test_one_click_unsubscribe_headers():
    rendered = _render([_job("1"), _job("2")])
    assert rendered.headers == {
        "List-Unsubscribe": f"<{rendered.unsubscribe_url}>",
        "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
    }


def test_rendering_refuses_without_the_link_secret(monkeypatch: pytest.MonkeyPatch):
    from api.services.email_tokens import EmailLinkSecretMissing

    monkeypatch.setattr(settings, "email_link_secret", None)
    with pytest.raises(EmailLinkSecretMissing):
        _render([_job("1"), _job("2")])


# --- body ----------------------------------------------------------------------


def test_footer_copy_is_the_approved_text_and_has_no_postal_line():
    rendered = _render([_job("1"), _job("2")])
    assert FOOTER in rendered.html
    assert FOOTER in rendered.text
    assert "Postal" not in rendered.html
    assert "CAN-SPAM" not in rendered.html


def _chips(rendered) -> list[str]:
    """The header pills, in order (each is a <span> with the chip style)."""
    return re.findall(r'<span style="display:inline-block;[^"]*">([^<]*)</span>', rendered.html)


def test_no_new_since_line_under_the_headline():
    """Removed at the owner's request (2026-12-02): the headline stands alone.
    The window still shows in the inbox preview line."""
    rendered = _render([_job("1"), _job("2")])
    assert "New since" not in rendered.html
    assert "New since" not in rendered.text
    assert rendered.preheader.endswith("new since yesterday at 5pm CT.")


def test_the_header_shows_at_most_four_pills_counting_the_more_pill():
    filters = _filters(
        categories=["software_engineering", "product_manager"],
        subcategories=["backend", "full_stack", "ai_engineering", "devops_sre"],
        locations=["San Francisco, CA"],
    )
    rendered = _render([_job("1"), _job("2")], filters=filters)
    assert _chips(rendered) == [
        "Software Engineering",
        "Product Manager",
        "Backend",
        "+4 more",
    ]
    assert "+4 more" in rendered.text


def test_four_filters_fit_without_a_more_pill():
    filters = _filters(categories=["software_engineering"], subcategories=["backend", "full_stack", "ai_engineering"])
    chips = _chips(_render([_job("1"), _job("2")], filters=filters))
    assert len(chips) == 4
    assert not any(chip.endswith(" more") for chip in chips)


def test_a_job_row_shows_company_location_age_level_and_specialty():
    rendered = _render([_job("1"), _job("2", posted_at=NOW - timedelta(days=2))])
    assert "OpenAI · San Francisco, CA" in rendered.html
    assert "3h ago · Mid · Backend" in rendered.html
    assert "2d ago · Mid · Backend" in rendered.html
    # The header chips are the filters the email was built from.
    for chip in ("Software Engineering", "Backend"):
        assert f">{chip}</span>" in rendered.html


def test_every_job_and_company_string_is_html_escaped():
    nasty = _job(
        "1",
        title='<script>alert("x")</script> & Sons',
        company_id="evil-co",
        company_name='Evil "Corp" <b>',
        location="<img src=x onerror=alert(1)>",
        url='https://jobs.example.com/a?x="><script>',
    )
    rendered = _render([nasty, _job("2")])
    assert "<script>" not in rendered.html
    assert "<img src=x" not in rendered.html
    assert '"Corp"' not in rendered.html
    assert "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt; &amp; Sons" in rendered.html
    assert "Evil &quot;Corp&quot; &lt;b&gt;" in rendered.html
    # The plain-text part is text, so it carries the strings as they are.
    assert '<script>alert("x")</script> & Sons' in rendered.text


def test_a_company_with_an_icon_gets_its_logo_and_one_without_gets_its_initial():
    rendered = _render(
        [
            _job("1", company_id="openai", company_name="OpenAI"),
            _job("2", company_id="no-icon-co", company_name="zeta labs"),
        ]
    )
    logos = re.findall(r'<img src="([^"]*)"', rendered.html)
    assert logos == [f"{SITE}/logos/icons/openai.png"]
    assert re.search(r">Z</td>", rendered.html), "the initial-letter box is missing"
    assert "no-icon-co.png" not in rendered.html


def test_lists_jobs_in_the_order_given():
    jobs = [_job(str(i), title=f"Role number {i}") for i in range(3)]
    rendered = _render(jobs)
    positions = [rendered.html.index(f"Role number {i}") for i in range(3)]
    assert positions == sorted(positions)


def test_an_email_needs_at_least_one_job():
    with pytest.raises(ValueError):
        _render([])
