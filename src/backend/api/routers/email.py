"""The email digest's public endpoints (``/api/email``, PLAN §6 and §7).

- ``GET|HEAD /c/{token}``: the tracked job link. A valid token ALWAYS gets a
  302 to the job URL it signs, even if the job has closed or been deleted (D6);
  an invalid one gets a 302 to the site, never to an unsigned URL (that would
  be an open redirect). A GET logs the click in a ``BackgroundTask`` after the
  response is sent, so a slow or unreachable database never delays a reader;
  HEAD (link checkers) logs nothing.
- ``GET /u/{token}``: a confirm page. A GET never unsubscribes, because mail
  scanners open links.
- ``POST /u/{token}``: unsubscribes. Both the page's button and RFC 8058
  one-click (``List-Unsubscribe=One-Click`` from the mailbox provider) land
  here and get the same 200 page. The body only labels the PostHog
  ``email_unsubscribed`` event (``source`` ``link`` or ``one_click``), sent
  when the POST actually turned daily updates off.
- ``POST /webhook``: Resend's delivery/bounce/complaint webhook.

The site reaches ``/c/`` and ``/u/`` through ``vercel.json`` rewrites
(``onesecondswe.dev/c/<token>`` → Railway ``/api/email/c/<token>``), which
cannot add ``X-Internal-Key``; Resend calls the webhook on Railway directly.
So all three are exempt from that gate (``auth/internal_key.py``): the token
signature, or the Svix signature, is their only auth.
"""

from __future__ import annotations

import html
import logging
from typing import Literal

import psycopg2
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from psycopg2.extensions import connection as Connection
from starlette.concurrency import run_in_threadpool

from ..config import settings
from ..dependencies import get_db, pooled_connection
from ..services.email_links import is_scanner_user_agent, record_email_click, unsubscribe_user
from ..services.email_tokens import ClickToken, verify_click_token, verify_unsubscribe_token
from ..services.posthog_client import capture_user_event
from ..services.rate_limit import (
    client_ip_from_request,
    email_click_rate_limiter,
    email_unsubscribe_rate_limiter,
)
from ..services.resend_webhook import (
    InvalidResendDelivery,
    ResendDelivery,
    ResendWebhookNotConfigured,
    apply_delivery,
    verify_delivery,
)

logger = logging.getLogger(__name__)

router = APIRouter()

# Real Resend events are about a kilobyte.
MAX_WEBHOOK_BODY_BYTES = 1_000_000


# ------------------------------------------------------------------ click


def _redirect(url: str) -> RedirectResponse:
    # no-store: a redirect cached by a browser or CDN would skip the next log.
    return RedirectResponse(url, status_code=302, headers={"Cache-Control": "no-store"})


@router.api_route("/c/{token}", methods=["GET", "HEAD"], include_in_schema=False)
async def follow_click(
    token: str, request: Request, background_tasks: BackgroundTasks
) -> RedirectResponse:
    """302 to the signed job URL (or home for a bad token); log a GET afterwards."""
    click = verify_click_token(token)
    if click is None:
        logger.info("Invalid email click token; redirecting home")
        return _redirect(settings.public_site_url)
    if request.method == "GET":
        ip = client_ip_from_request(request)
        if email_click_rate_limiter.check(ip) is None:
            background_tasks.add_task(_log_click, click, request.headers.get("user-agent"))
        else:
            # The reader still gets the job; only the count is skipped.
            logger.info("Email click from %s over the rate limit; not logged", ip)
    return _redirect(click.url)


def _log_click(click: ClickToken, user_agent: str | None) -> None:
    """Background: write the click row, then mirror it to PostHog. Never raises.

    Runs after the 302 has gone out, on its own pooled connection. A failure is
    logged and dropped; the reader already has their job.
    """
    try:
        with pooled_connection() as conn:
            logged = record_email_click(
                conn,
                send_id=click.send_id,
                source_id=click.source_id,
                job_id=click.job_id,
                scanner_user_agent=is_scanner_user_agent(user_agent),
            )
    except Exception:
        logger.exception("Failed to log the email click on send %s", click.send_id)
        return
    if logged is None:
        return
    capture_user_event(
        "job_apply_clicked",
        logged.auth0_id,
        {
            "source_id": click.source_id,
            "job_id": click.job_id,
            "surface": "email",
            "job_age_seconds": logged.job_age_seconds,
            "email_send_id": click.send_id,
            "suspected_bot": logged.suspected_bot,
        },
    )


# ------------------------------------------------------------ unsubscribe

_PAGE_HEADERS = {
    "Cache-Control": "no-store",
    # The URL holds the token: never send it on as a Referer.
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex",
    # No scripts, no framing (a framed unsubscribe button is a clickjacking
    # target), and the form may only post back to this origin.
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
        "frame-ancestors 'none'; base-uri 'none'"
    ),
}

_PAGE_STYLE = """
body{margin:0;background:#f4f4f2;color:#1a1a1a;
  font-family:-apple-system,system-ui,"Helvetica Neue",Helvetica,Arial,sans-serif}
main{max-width:440px;margin:64px auto;padding:0 16px}
.card{background:#fff;border:1px solid #e2e2df;border-radius:8px;padding:28px}
.brand{display:flex;align-items:center;gap:10px;margin-bottom:24px;font-weight:700}
.mark{width:32px;height:32px;line-height:32px;text-align:center;background:#0d0d0d;
  color:#f2eee9;border-radius:4px;font-family:Menlo,Consolas,monospace;font-size:15px}
h1{font-size:22px;line-height:28px;margin:0 0 8px}
p{font-size:15px;line-height:22px;color:#555;margin:0 0 20px}
button,.button{display:inline-block;background:#111;color:#fff;border:0;border-radius:6px;
  padding:10px 16px;font:inherit;font-size:14px;font-weight:700;text-decoration:none;
  cursor:pointer}
a{color:#111}
"""


def _page(status_code: int, heading: str, body_html: str) -> HTMLResponse:
    """A tiny standalone page in the site's black-and-white style."""
    title = html.escape(heading)
    document = (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        "<meta name=\"robots\" content=\"noindex\">"
        f"<title>{title} · onesecondswe</title><style>{_PAGE_STYLE}</style></head>"
        "<body><main><div class=\"card\">"
        "<div class=\"brand\"><span class=\"mark\">1s</span>onesecondswe</div>"
        f"<h1>{title}</h1>{body_html}"
        "</div></main></body></html>"
    )
    return HTMLResponse(document, status_code=status_code, headers=_PAGE_HEADERS)


def _jobs_link(text: str) -> str:
    href = html.escape(f"{settings.public_site_url}/jobs", quote=True)
    return f'<a href="{href}">{html.escape(text)}</a>'


def _invalid_link_page() -> HTMLResponse:
    return _page(
        400,
        "This link doesn't work",
        "<p>It may have been cut off when it was copied. You can turn daily job "
        f"updates off or on from {_jobs_link('Recent Jobs')}.</p>",
    )


@router.get("/u/{token}", response_class=HTMLResponse, include_in_schema=False)
async def unsubscribe_page(token: str) -> HTMLResponse:
    """The confirm page. Changes nothing: its button POSTs back to the same path."""
    if verify_unsubscribe_token(token) is None:
        return _invalid_link_page()
    # Relative action: on the site this page is /u/<token> (the Vercel rewrite),
    # on Railway /api/email/u/<token>; either way it posts back to itself.
    action = html.escape(token, quote=True)
    return _page(
        200,
        "Turn off daily job updates?",
        "<p>You'll stop getting the daily email of new jobs that match your "
        "filters.</p>"
        f'<form method="post" action="{action}">'
        "<button type=\"submit\">Turn off daily updates</button></form>",
    )


UnsubscribeSource = Literal["link", "one_click"]

# An RFC 8058 body is ``List-Unsubscribe=One-Click``, a few dozen bytes even as
# multipart; nothing past this is read.
_MAX_UNSUBSCRIBE_BODY_BYTES = 1024


async def _unsubscribe_source(request: Request) -> UnsubscribeSource:
    """``one_click`` for a mailbox provider's RFC 8058 POST, else ``link``.

    The confirm page's form has no fields, so its button POSTs an empty body;
    a one-click POST carries the ``List-Unsubscribe=One-Click`` pair (as
    ``application/x-www-form-urlencoded`` or ``multipart/form-data``). This
    only labels the PostHog event: both unsubscribe. A dependency so the route
    itself stays sync; it reads at most ``_MAX_UNSUBSCRIBE_BODY_BYTES``.
    """
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) >= _MAX_UNSUBSCRIBE_BODY_BYTES:
            break
    lowered = bytes(body[:_MAX_UNSUBSCRIBE_BODY_BYTES]).lower()
    if b"list-unsubscribe" in lowered and b"one-click" in lowered:
        return "one_click"
    return "link"


@router.post("/u/{token}", response_class=HTMLResponse, include_in_schema=False)
def unsubscribe(
    token: str,
    request: Request,
    source: UnsubscribeSource = Depends(_unsubscribe_source),
) -> HTMLResponse:
    """Turn off daily updates for the token's user. The page button and one-click.

    Only a POST that actually turned them off is mirrored to PostHog as
    ``email_unsubscribed`` (best-effort, after the write has committed); a
    repeat unsubscribe, or one for a deleted account, captures nothing.
    """
    ip = client_ip_from_request(request)
    if email_unsubscribe_rate_limiter.check(ip) is not None:
        logger.info("Unsubscribe from %s over the rate limit", ip)
        return _page(429, "Too many requests", "<p>Wait a minute and try again.</p>")
    target = verify_unsubscribe_token(token)
    if target is None:
        return _invalid_link_page()
    try:
        with pooled_connection() as conn:
            unsubscribed_auth0_id = unsubscribe_user(conn, target.user_id)
    except (psycopg2.Error, RuntimeError):
        logger.exception("Unsubscribe failed for user %s", target.user_id)
        return _page(
            500,
            "Something went wrong",
            "<p>Your daily job updates are unchanged. Try again in a minute.</p>",
        )
    if unsubscribed_auth0_id is not None:
        capture_user_event("email_unsubscribed", unsubscribed_auth0_id, {"source": source})
    return _page(
        200,
        "You're unsubscribed",
        f"<p>Turn it back on from {_jobs_link('Recent Jobs')}.</p>",
    )


# --------------------------------------------------------------- webhook


async def _verified_delivery(request: Request) -> ResendDelivery:
    """Read and verify the body. A dependency so it runs before get_db: this route is public."""
    if not settings.email_webhook_configured:
        raise HTTPException(status_code=503, detail="Email webhook is not configured.")
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_WEBHOOK_BODY_BYTES:
        raise HTTPException(status_code=413, detail="Payload too large")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_WEBHOOK_BODY_BYTES:  # chunked, or a lying Content-Length
            raise HTTPException(status_code=413, detail="Payload too large")
    try:
        return verify_delivery(bytes(body), request.headers)
    except ResendWebhookNotConfigured:
        logger.error("RESEND_WEBHOOK_SECRET is set but is not a usable Svix secret")
        raise HTTPException(status_code=503, detail="Email webhook is not configured.")
    except InvalidResendDelivery:
        raise HTTPException(status_code=400, detail="Invalid webhook signature")


@router.post("/webhook", include_in_schema=False)
async def resend_webhook(
    delivery: ResendDelivery = Depends(_verified_delivery),
    conn: Connection = Depends(get_db),
) -> dict[str, bool]:
    """Resend → us. 400 on a bad signature; 500 (Resend retries) if applying fails.

    Replays and event types we do not act on get a 200 so they are not retried.
    """
    try:
        await run_in_threadpool(apply_delivery, conn, delivery)
    except Exception:
        logger.exception(
            "Resend webhook %s (%s) failed; Resend will retry",
            delivery.svix_id,
            delivery.event.get("type"),
        )
        raise HTTPException(status_code=500, detail="Webhook processing failed")
    return {"received": True}
