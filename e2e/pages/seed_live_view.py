"""A board that the Pro user is having discovered, with the live view at ARGV[1].

Written by the code that writes it in production, because that code once cut the address
short. Prints {"company": id}.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from e2e.shared.db.assertions import connect  # noqa: E402
from src.backend.api.services import custom_companies_service as service  # noqa: E402
from src.backend.api.services.discovery.progress import (  # noqa: E402
    STEP_OPEN_PAGE,
    ProgressLedger,
)

BOARD = "https://careers.live-view.test/jobs"

if __name__ == "__main__":
    connection = connect(os.environ["E2E_DATABASE_URL"])
    with connection.cursor() as cur:
        cur.execute("SELECT id FROM users WHERE email = 'pro@local.test'")
        user = str(cur.fetchone()["id"])
    company = service.add_discovering_placeholder(
        connection, user_id=user, submitted_url=BOARD, normalized_url=BOARD, display_name="Live View"
    )
    ledger = ProgressLedger(live_view_url=sys.argv[1])
    ledger.start(STEP_OPEN_PAGE)
    written = service.record_discovery_progress(
        connection, user_id=user, normalized_url=BOARD, progress=ledger.snapshot()
    )
    connection.close()
    if not written:
        sys.exit("the progress was not saved")
    print(json.dumps({"company": company["id"]}))
