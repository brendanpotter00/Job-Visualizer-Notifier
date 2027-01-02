"""One board that the normal user added, so that its private page has something to show."""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from e2e.shared.db.assertions import connect  # noqa: E402

BOARD = "u-pages"
TITLES = ("Private Role One", "Private Role Two")

if __name__ == "__main__":
    connection = connect(os.environ["E2E_DATABASE_URL"])
    with connection, connection.cursor() as cur:
        cur.execute(
            "INSERT INTO companies (id, display_name, ats, board_token, visibility, enabled,"
            " health_state, provider_config, created_at)"
            " VALUES (%s, 'Private Board', 'greenhouse', %s, 'user', TRUE, 'healthy', '{}', now())"
            " ON CONFLICT DO NOTHING",
            (BOARD, BOARD),
        )
        cur.execute(
            "INSERT INTO user_companies (user_id, company_id, canonical_source_key)"
            " SELECT id, %s, 'pages' FROM users WHERE email = 'user@local.test' ON CONFLICT DO NOTHING",
            (BOARD,),
        )
        for number, title in enumerate(TITLES):
            cur.execute(
                "INSERT INTO job_listings (id, title, company, url, source_id, details, status,"
                " created_at, first_seen_at)"
                " VALUES (%s, %s, %s, 'https://example.invalid/', %s, '{}', 'OPEN', now(), now())"
                " ON CONFLICT DO NOTHING",
                (f"{BOARD}-{number}", title, BOARD, f"custom:{BOARD}"),
            )
    connection.close()
