"""Render the daily digest email: subject, preheader, HTML, plain text, headers (PLAN §5).

The look is the approved mockup (``docs/implementations/emailDigest/email-mockup.html``):
tables and inline styles, 600 px wide, up to ``EMAIL_DIGEST_MAX_JOBS`` jobs. The
HTML lives in ``api/templates/email_digest.html`` (the page) and
``email_digest_job.html`` (one job row), filled with :class:`string.Template`.
Jinja2 is not a dependency, so EVERY value is HTML-escaped here before it is
substituted; the templates never see a raw job title, company name or URL.

LINKS. Each job's title and View button go through our signed click redirect,
``<PUBLIC_SITE_URL>/c/<token>`` (``services/email_tokens.py``), which logs the
click and 302s to the posting. The token embeds the send id, which is why the
caller records the ``email_digest_sends`` row before rendering. Unsubscribe is
``<PUBLIC_SITE_URL>/u/<token>``, also sent as ``List-Unsubscribe`` with
``List-Unsubscribe-Post: List-Unsubscribe=One-Click`` (RFC 8058) so Gmail and
Apple Mail show their own button. "See all" and "Edit your filters" go to the
Recent Jobs page (``/jobs``) and ``/saved-filters`` with UTM tags.

LOGOS. ``<PUBLIC_SITE_URL>/logos/icons/<company_id>.png`` for companies in the
committed manifest ``api/data/email_logo_icons.json`` (the backend image has no
``src/frontend``; ``tools/generate_email_logo_manifest.py`` regenerates it), and
a plain initial-letter box for everyone else, so no inbox ever shows a broken
image.

No postal-address line yet: whether CAN-SPAM applies is open (README).
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from string import Template
from urllib.parse import quote
from zoneinfo import ZoneInfo

from psycopg2.extensions import connection as Connection

from ..config import Settings, settings
from .email_digest_selection import DigestJob, UserSearchFilters
from .email_tokens import mint_click_token, mint_unsubscribe_token
from .job_search import subcategory_whole_categories

_API_DIR = Path(__file__).resolve().parents[1]
TEMPLATES_DIR = _API_DIR / "templates"
LOGO_MANIFEST_PATH = _API_DIR / "data" / "email_logo_icons.json"

# D4: one send time for everyone, 5pm in Chicago. The email's dates are said in it.
DIGEST_TZ = ZoneInfo("America/Chicago")

UTM = "utm_source=email&utm_medium=digest"
TEST_SUBJECT_PREFIX = "[TEST] "

# Header chips past this many collapse into "+N more".
_MAX_CHIPS = 8
# A board's raw location string can list a dozen offices.
_MAX_LOCATION_CHARS = 60
# Subcategory labels shown on one job's meta line.
_MAX_JOB_LABELS = 2
# Companies named in the preheader before "and N more".
_PREHEADER_COMPANIES = 3

_CHIP_STYLE = (
    "display:inline-block;border:1px solid #d9d9d6;border-radius:12px;"
    "padding:2px 10px;margin:0 4px 4px 0;"
)
_LOGO_IMG_STYLE = "display:block;border-radius:6px;border:1px solid #ededeb;"
_INITIAL_STYLE = (
    "width:36px;height:36px;background:#f4f4f2;border:1px solid #ededeb;"
    "border-radius:6px;font-family:Helvetica,Arial,sans-serif;font-size:15px;"
    "font-weight:700;color:#555;text-align:center;vertical-align:middle;"
)


# ---------------------------------------------------------------------------
# Inputs: taxonomy labels and the logo manifest
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TaxonomyLabels:
    """Display labels for category, subcategory and level slugs, in display order."""

    categories: Mapping[str, str]
    subcategories: Mapping[str, str]
    levels: Mapping[str, str]

    @staticmethod
    def _label(mapping: Mapping[str, str], slug: str) -> str:
        return mapping.get(slug) or slug.replace("_", " ").title()

    def category(self, slug: str) -> str:
        return self._label(self.categories, slug)

    def subcategory(self, slug: str) -> str:
        return self._label(self.subcategories, slug)

    def level(self, slug: str) -> str:
        return self._label(self.levels, slug)


EMPTY_LABELS = TaxonomyLabels(categories={}, subcategories={}, levels={})


def load_taxonomy_labels(conn: Connection) -> TaxonomyLabels:
    """The labels the site shows, from the seeded taxonomy tables. Read-only."""
    with conn.cursor() as cur:
        cur.execute("SELECT slug, label FROM job_categories ORDER BY sort_order, slug")
        categories = {row["slug"]: row["label"] for row in cur.fetchall()}
        cur.execute(
            "SELECT slug, label FROM job_subcategories ORDER BY sort_order, slug"
        )
        subcategories = {row["slug"]: row["label"] for row in cur.fetchall()}
        cur.execute("SELECT slug, label FROM job_levels ORDER BY rank, slug")
        levels = {row["slug"]: row["label"] for row in cur.fetchall()}
    return TaxonomyLabels(
        categories=categories, subcategories=subcategories, levels=levels
    )


@lru_cache(maxsize=1)
def logo_icon_ids() -> frozenset[str]:
    """Company ids that have ``/logos/icons/<id>.png`` on the site."""
    data = json.loads(LOGO_MANIFEST_PATH.read_text())
    return frozenset(str(icon) for icon in data["icons"])


@lru_cache(maxsize=None)
def _template(name: str) -> Template:
    return Template((TEMPLATES_DIR / name).read_text())


# ---------------------------------------------------------------------------
# Small text helpers
# ---------------------------------------------------------------------------


def _e(value: str) -> str:
    return html.escape(value, quote=True)


def _clip(value: str, limit: int) -> str:
    value = " ".join(value.split())
    return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def _lower_label(label: str) -> str:
    """A label as it reads mid-sentence: "Full Stack" -> "full stack".

    Only plain capitalised words are lowered, so acronyms and brand casing
    survive ("AI Engineering" -> "AI engineering", "DevOps & Site Reliability"
    -> "DevOps & site reliability").
    """
    return re.sub(
        r"[A-Za-z]+",
        lambda m: m.group(0).lower()
        if m.group(0)[0].isupper() and m.group(0)[1:].islower()
        else m.group(0),
        label,
    )


def location_short_name(canonical_name: str) -> str:
    """"San Francisco, CA, US" -> "San Francisco"; "United States" stays."""
    return canonical_name.split(",")[0].strip() or canonical_name


def _ordered(slugs: Iterable[str], mapping: Mapping[str, str]) -> list[str]:
    """``slugs`` in the taxonomy's display order (unknown slugs last, by name)."""
    order = {slug: index for index, slug in enumerate(mapping)}
    return sorted(slugs, key=lambda slug: (order.get(slug, len(order)), slug))


def _clock(at: datetime) -> str:
    """5pm, 5:07pm, 11am."""
    hour = at.hour % 12 or 12
    minutes = f":{at.minute:02d}" if at.minute else ""
    return f"{hour}{minutes}{'am' if at.hour < 12 else 'pm'}"


def since_phrase(window_start: datetime, now: datetime) -> str:
    """When the window opened, in Chicago time: "yesterday at 5:01pm CT"."""
    start = window_start.astimezone(DIGEST_TZ)
    today = now.astimezone(DIGEST_TZ).date()
    if start.date() == today:
        day = "today"
    elif start.date() == today - timedelta(days=1):
        day = "yesterday"
    else:
        day = f"{start.strftime('%b')} {start.day}"
    return f"{day} at {_clock(start)} CT"


def ago(posted_at: datetime, now: datetime) -> str:
    """The site's "3h ago" for the job's posted date."""
    seconds = max(0, int((now - posted_at).total_seconds()))
    if seconds < 3600:
        return f"{max(1, seconds // 60)}m ago"
    if seconds < 86400:
        return f"{seconds // 3600}h ago"
    days = seconds // 86400
    if days < 60:
        return f"{days}d ago"
    return f"{days // 30}mo ago"


def _distinct(values: Iterable[str]) -> list[str]:
    seen: dict[str, None] = {}
    for value in values:
        seen.setdefault(value, None)
    return list(seen)


def company_phrase(jobs: Sequence[DigestJob]) -> str:
    """"OpenAI, Reddit, Slack and 2 more": the companies in listing order."""
    names = _distinct(job.company_name for job in jobs)
    if len(names) <= 1:
        return names[0] if names else ""
    if len(names) <= _PREHEADER_COMPANIES:
        return f"{', '.join(names[:-1])} and {names[-1]}"
    shown = ", ".join(names[:_PREHEADER_COMPANIES])
    return f"{shown} and {len(names) - _PREHEADER_COMPANIES} more"


# ---------------------------------------------------------------------------
# Subject, preheader, chips
# ---------------------------------------------------------------------------


def _subject_label(filters: UserSearchFilters, labels: TaxonomyLabels) -> str | None:
    """One subcategory, else one category, else no label.

    A subcategory names the email only while it narrows every listed job: a
    selected category the slug does not belong to stays whole
    (``subcategory_whole_categories``), so with Product Manager also selected
    "backend" would be wrong for the PM jobs.
    """
    categories = filters.categories or []
    subcategories = filters.subcategories or []
    if len(subcategories) == 1 and not subcategory_whole_categories(
        categories, subcategories
    ):
        return labels.subcategory(subcategories[0])
    if len(categories) == 1:
        return labels.category(categories[0])
    return None


def digest_subject(
    count: int,
    filters: UserSearchFilters,
    labels: TaxonomyLabels,
    *,
    test_mode: bool = False,
) -> str:
    """"5 new backend jobs in San Francisco" (PLAN §5).

    ``count`` is every job that cleared the bar, not just the ones listed.
    The city is added only when the search has exactly one location.
    """
    label = _subject_label(filters, labels)
    noun = "job" if count == 1 else "jobs"
    subject = f"{count} new {_lower_label(label)} {noun}" if label else f"{count} new {noun}"
    locations = filters.locations or []
    if len(locations) == 1:
        subject += f" in {location_short_name(locations[0])}"
    return (TEST_SUBJECT_PREFIX + subject) if test_mode else subject


def digest_preheader(jobs: Sequence[DigestJob], since: str) -> str:
    """The inbox preview line: "OpenAI, Reddit, Slack and 2 more, new since …"."""
    companies = company_phrase(jobs)
    return f"{companies}, new since {since}." if companies else f"New since {since}."


def filter_chips(filters: UserSearchFilters, labels: TaxonomyLabels) -> list[str]:
    """The header's filter chips, as the mockup shows them."""
    chips = [labels.category(slug) for slug in _ordered(filters.categories or [], labels.categories)]
    chips += [
        labels.subcategory(slug)
        for slug in _ordered(filters.subcategories or [], labels.subcategories)
    ]
    if filters.levels:
        chips.append(
            " · ".join(labels.level(slug) for slug in _ordered(filters.levels, labels.levels))
        )
    chips += [location_short_name(name) for name in filters.locations or []]
    if len(chips) > _MAX_CHIPS:
        chips = chips[: _MAX_CHIPS - 1] + [f"+{len(chips) - _MAX_CHIPS + 1} more"]
    return chips


# ---------------------------------------------------------------------------
# One job
# ---------------------------------------------------------------------------


def _job_labels(
    job: DigestJob, filters: UserSearchFilters, labels: TaxonomyLabels
) -> list[str]:
    """Level, then the specialty that matched (or the job's own, or its category)."""
    shown: list[str] = []
    if job.level:
        shown.append(labels.level(job.level))
    subcategories = job.subcategories or []
    wanted = set(filters.subcategories or [])
    matched = [slug for slug in subcategories if slug in wanted] or subcategories
    if matched:
        shown += [labels.subcategory(slug) for slug in matched[:_MAX_JOB_LABELS]]
    elif job.category:
        shown.append(labels.category(job.category))
    return shown


def _logo_html(job: DigestJob, site: str) -> str:
    if job.company_id in logo_icon_ids():
        src = f"{site}/logos/icons/{quote(job.company_id, safe='')}.png"
        return (
            f'<img src="{_e(src)}" width="36" height="36" alt="{_e(job.company_name)}"'
            f' style="{_LOGO_IMG_STYLE}">'
        )
    initial = next((ch.upper() for ch in job.company_name if ch.isalnum()), "?")
    return (
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>'
        f'<td width="36" height="36" align="center" valign="middle" style="{_INITIAL_STYLE}">'
        f"{_e(initial)}</td></tr></table>"
    )


@dataclass(frozen=True)
class _JobView:
    job: DigestJob
    click_url: str
    company_line: str
    meta_line: str


# ---------------------------------------------------------------------------
# The whole email
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RenderedDigest:
    """One rendered digest, ready for :class:`~.email_sender.EmailSender`."""

    subject: str
    preheader: str
    html: str
    text: str
    # List-Unsubscribe and List-Unsubscribe-Post.
    headers: dict[str, str]
    unsubscribe_url: str
    see_all_url: str
    edit_filters_url: str
    # The tracked link of each listed job, in order.
    click_urls: list[str]


def render_digest(
    *,
    send_id: int,
    user_id: str,
    jobs: Sequence[DigestJob],
    total_count: int,
    filters: UserSearchFilters,
    labels: TaxonomyLabels,
    window_start: datetime,
    now: datetime,
    config: Settings | None = None,
    test_mode: bool = False,
) -> RenderedDigest:
    """Render one digest for ``send_id`` (already recorded) listing ``jobs``.

    ``total_count`` is every job that cleared the bar (the subject and headline
    say it); ``jobs`` is the newest few of them, the ones listed. Mints the
    click and unsubscribe tokens, so ``EMAIL_LINK_SECRET`` must be set
    (:class:`~.email_tokens.EmailLinkSecretMissing` otherwise).
    """
    if not jobs:
        raise ValueError("a digest lists at least one job")
    cfg = config if config is not None else settings
    site = cfg.public_site_url
    since = since_phrase(window_start, now)

    unsubscribe_url = f"{site}/u/{mint_unsubscribe_token(user_id=user_id)}"
    see_all_url = f"{site}/jobs?{UTM}"
    edit_filters_url = f"{site}/saved-filters?{UTM}"

    views = []
    for job in jobs:
        token = mint_click_token(
            send_id=send_id, source_id=job.source_id, job_id=job.job_id, job_url=job.url
        )
        company_line = job.company_name
        if job.location:
            company_line += f" · {_clip(job.location, _MAX_LOCATION_CHARS)}"
        meta = [ago(job.posted_at, now), *_job_labels(job, filters, labels)]
        views.append(
            _JobView(
                job=job,
                click_url=f"{site}/c/{token}",
                company_line=company_line,
                meta_line=" · ".join(meta),
            )
        )

    subject = digest_subject(total_count, filters, labels, test_mode=test_mode)
    preheader = digest_preheader(jobs, since)
    headline = (
        f"{_plural(total_count, 'new job')} "
        f"{'matches' if total_count == 1 else 'match'} your filters"
    )
    window_line = f"New since {since}."
    chips = filter_chips(filters, labels)
    more = total_count - len(jobs)

    row_template = _template("email_digest_job.html")
    rows = []
    for index, view in enumerate(views):
        rows.append(
            row_template.substitute(
                bottom_border="border-bottom:1px solid #ededeb;" if index == len(views) - 1 else "",
                logo=_logo_html(view.job, site),
                click_url=_e(view.click_url),
                title=_e(view.job.title),
                company_line=_e(view.company_line),
                meta_line=_e(view.meta_line),
            )
        )

    page = _template("email_digest.html").substitute(
        title=_e(subject),
        preheader=_e(preheader),
        headline=_e(headline),
        window_line=_e(window_line),
        chips="".join(f'<span style="{_CHIP_STYLE}">{_e(chip)}</span>' for chip in chips),
        job_rows="".join(rows),
        more_line=(
            f'<div style="font-size:13px;line-height:18px;color:#555;margin-bottom:6px;">'
            f"{_e(f'+{more} more')}</div>"
            if more > 0
            else ""
        ),
        see_all_url=_e(see_all_url),
        edit_filters_url=_e(edit_filters_url),
        unsubscribe_url=_e(unsubscribe_url),
    )

    text_lines = [headline, window_line]
    if chips:
        text_lines.append("Your filters: " + " · ".join(chips))
    text_lines.append("")
    for view in views:
        text_lines += [view.job.title, view.company_line, view.meta_line, view.click_url, ""]
    if more > 0:
        text_lines.append(f"+{more} more.")
    text_lines += [
        f"See all your matches on onesecondswe: {see_all_url}",
        "",
        "You're getting this because you saved filters on onesecondswe. We only email "
        "when more than one new job matches them, and never more than once a day.",
        f"Edit your filters: {edit_filters_url}",
        f"Unsubscribe: {unsubscribe_url}",
    ]

    return RenderedDigest(
        subject=subject,
        preheader=preheader,
        html=page,
        text="\n".join(text_lines) + "\n",
        headers={
            "List-Unsubscribe": f"<{unsubscribe_url}>",
            "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        },
        unsubscribe_url=unsubscribe_url,
        see_all_url=see_all_url,
        edit_filters_url=edit_filters_url,
        click_urls=[view.click_url for view in views],
    )
