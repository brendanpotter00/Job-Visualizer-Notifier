"""Check the daily email digest in production, on the owner's own inbox.

    python -m api.cli.email_digest_simulate simulate --date YYYY-MM-DD
        [--email ADDR | --user-id ID] [--send] [--force]
    python -m api.cli.email_digest_simulate resubscribe (--email ADDR | --user-id ID)

Run in the backend container, where ``/app`` (holding ``api`` and ``scripts``)
is on the path::

    railway ssh --service Job-Visualizer-Notifier -- \\
        python -m api.cli.email_digest_simulate simulate --date 2026-12-01 --user-id ID --send

Locally, from ``src/backend``, put the repo root on the path for ``scripts``:
``PYTHONPATH=../.. ../../.venv/bin/python -m api.cli.email_digest_simulate``.

``simulate`` builds the digest the 5pm America/Chicago run would send on
``--date`` (the 24 hours before that day's 5pm), with the run's own selection
code. It is a dry run unless ``--send``, which sends it through the configured
Resend sender as an admin send-test does (``test_mode``, a ``[TEST]`` subject),
so the real run is untouched. ``--force`` sends even when fewer than
``EMAIL_DIGEST_MIN_JOBS`` jobs clear the bar (never with none).
``resubscribe`` turns daily updates back on through the Recent Jobs toggle's
own code path (PostHog ``email_resubscribed``, ``source: "cli"``).

Only accounts whose stored address is in ``EMAIL_DIGEST_TEST_RECIPIENTS``,
though the daily run itself goes to everyone eligible. Without ``--email`` / ``--user-id``,
``simulate`` prints one line for every address in that list: an address with no
account gets a ``refused`` (``unknown_user``) line, and its exit 2 wins even when
another line sent. Pass ``--user-id`` to act on one account only.

Output: one JSON object per line on stdout, one per recipient; logs go to
stderr. Exit 0 when everything asked for happened, 1 when a send failed, 2 when
refused (safety rules, configuration, input), 3 when ``--send`` sent nothing
because too few jobs cleared the bar. Full reference:
``docs/implementations/emailDigest/PROD-CHECK.md``.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections.abc import Sequence
from datetime import date, datetime


def _date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a YYYY-MM-DD date: {value!r}") from None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m api.cli.email_digest_simulate",
        description=(
            "Simulate the daily email digest for an EMAIL_DIGEST_TEST_RECIPIENTS"
            " address, or resubscribe one. Prints one JSON object per recipient."
        ),
    )
    commands = parser.add_subparsers(dest="command", required=True)

    simulate = commands.add_parser(
        "simulate",
        help="build (and with --send, send) the digest the 5pm CT run would send on a date",
        description=(
            "Dry run by default: prints the subject, recipient and jobs, writes nothing."
        ),
    )
    simulate.add_argument(
        "--date",
        type=_date,
        required=True,
        metavar="YYYY-MM-DD",
        help="the run's America/Chicago date; the window is the 24 hours before its 5pm",
    )
    who = simulate.add_mutually_exclusive_group()
    who.add_argument("--email", help="the account's address (must be a test recipient)")
    who.add_argument("--user-id", help="the account's users.id (its address must be a test recipient)")
    simulate.add_argument(
        "--send",
        action="store_true",
        help="send it as a test digest (test_mode, [TEST] subject) through Resend",
    )
    simulate.add_argument(
        "--force",
        action="store_true",
        help="allow a send with fewer than EMAIL_DIGEST_MIN_JOBS jobs (never with none)",
    )

    resubscribe = commands.add_parser(
        "resubscribe",
        help="turn daily updates back on, as the Recent Jobs toggle does",
    )
    target = resubscribe.add_mutually_exclusive_group(required=True)
    target.add_argument("--email", help="the account's address (must be a test recipient)")
    target.add_argument("--user-id", help="the account's users.id (its address must be a test recipient)")
    return parser


def _json_default(value: object) -> str:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    raise TypeError(f"{type(value).__name__} is not JSON serializable")


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command; returns the exit code (see the module docstring)."""
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        stream=sys.stderr,
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # Imported here, not at the top: the services import the scraper package
    # (``scripts``), which a bare local shell may not have on its path, and
    # ``--help`` should work anywhere.
    from ..config import settings
    from . import digest_simulation as sim

    sim.start_posthog(settings)
    results: list[sim.CliResult] = []
    try:
        conn = sim.connect(settings)
        try:
            if args.command == "simulate":
                results = sim.simulate(
                    conn,
                    run_date=args.date,
                    email=args.email,
                    user_id=args.user_id,
                    send=args.send,
                    force=args.force,
                    config=settings,
                )
            else:
                results = sim.resubscribe(
                    conn, email=args.email, user_id=args.user_id, config=settings
                )
        finally:
            conn.close()
    except Exception as exc:
        # The database was unreachable, or a bug: still one line for the caller.
        logging.getLogger(__name__).exception("%s failed", args.command)
        results = [
            sim.CliResult(
                {
                    "command": args.command,
                    "status": "failed",
                    "error": f"{type(exc).__name__}: {exc}"[:500],
                },
                sim.EXIT_FAILED,
            )
        ]
    finally:
        # Before printing and exiting: the SDK sends from a background thread.
        sim.flush_posthog()

    for result in results:
        print(json.dumps(result.payload, default=_json_default), flush=True)
    return sim.exit_code(results)


if __name__ == "__main__":
    sys.exit(main())
