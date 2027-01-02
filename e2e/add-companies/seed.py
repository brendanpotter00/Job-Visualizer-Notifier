"""What the cases need in the database: boards nobody tracks, and Spotify's open jobs.

The migrations bring every public company, and that list grows: three boards these cases
add by hand have since become public, so adding one answers "already public". They are
switched off here. If another one is published, put it in the list.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from e2e.shared.db.assertions import connect  # noqa: E402

NOT_PUBLIC_HERE = ["atlassian", "cisco", "janestreet"]
MADE_UP = "Seeded Role"


def spotify_titles() -> list[str]:
    """Its real ones when the run is a real one: the live half of AC-06 reads Spotify's own
    site and compares. AC-06a works with any list of 20 or more."""
    titles = []
    if "offline_app" not in os.environ["E2E_APP"]:
        try:
            answer = httpx.get("https://api.lever.co/v0/postings/spotify?mode=json", timeout=15.0)
            answer.raise_for_status()
            titles = sorted({posting["text"] for posting in answer.json()})
        except (httpx.HTTPError, ValueError) as error:
            print(f"made-up titles, since Spotify's board did not answer: {error}")
    return titles if len(titles) >= 20 else [f"{MADE_UP} {n:02d}" for n in range(40)]


if __name__ == "__main__":
    connection = connect(os.environ["E2E_DATABASE_URL"])
    with connection, connection.cursor() as cur:
        cur.execute("UPDATE companies SET enabled = FALSE WHERE id = ANY(%s)", (NOT_PUBLIC_HERE,))
        for number, title in enumerate(spotify_titles()):
            cur.execute(
                "INSERT INTO job_listings (id, title, company, url, source_id, details, created_at,"
                " status, first_seen_at)"
                " VALUES (%s, %s, 'spotify', %s, 'lever_scraper', '{}', now(), 'OPEN', now())"
                " ON CONFLICT DO NOTHING",
                (f"e2e-spotify-{number}", title, f"https://jobs.lever.co/spotify/e2e-{number}"),
            )
    connection.close()
