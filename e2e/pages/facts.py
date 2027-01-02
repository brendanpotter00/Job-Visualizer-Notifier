"""What the database holds, as JSON, for the specs to compare the pages with.

Plain SQL on purpose: a mistake in the backend's own queries must not be in both halves.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from e2e.shared.db.assertions import connect  # noqa: E402

PUBLIC = "SELECT id FROM companies WHERE enabled AND visibility = 'public'"

if __name__ == "__main__":
    connection = connect(os.environ["E2E_DATABASE_URL"])
    with connection.cursor() as cur:

        def rows(query: str) -> list[dict[str, Any]]:
            cur.execute(query)
            return [dict(row) for row in cur.fetchall()]

        facts = {
            "newest": rows(
                "SELECT j.title, c.display_name AS company FROM job_listings j"
                f" JOIN companies c ON c.id = j.company WHERE j.status = 'OPEN' AND c.id IN ({PUBLIC})"
                " ORDER BY j.first_seen_at DESC, j.source_id DESC, j.id DESC LIMIT 5"
            ),
            "company": rows(
                "SELECT c.id, c.display_name AS name, count(*) AS open FROM job_listings j"
                f" JOIN companies c ON c.id = j.company WHERE j.status = 'OPEN' AND c.id IN ({PUBLIC})"
                " GROUP BY c.id ORDER BY abs(count(*) - 50), c.id LIMIT 1"
            )[0],
            "companies": [row["display_name"] for row in rows(f"SELECT display_name FROM companies WHERE id IN ({PUBLIC})")],
            "emails": [row["email"] for row in rows("SELECT email FROM users")],
        }
    connection.close()
    print(json.dumps(facts))
