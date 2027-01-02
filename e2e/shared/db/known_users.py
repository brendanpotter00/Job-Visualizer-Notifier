"""Make the two named identities of ``shared/auth/mint.py`` existing accounts.

An account the backend sees for the first time is asked the onboarding questions, in a
dialog over every page. That is what ``onboarding`` tests, with identities of its own;
everywhere else the signed-in person already has an account.
"""

from __future__ import annotations

import os

from ..auth.mint import OTHER_USER, PRIMARY_USER
from .assertions import connect

if __name__ == "__main__":
    connection = connect(os.environ["E2E_DATABASE_URL"])
    with connection, connection.cursor() as cur:
        for user in (PRIMARY_USER, OTHER_USER):
            cur.execute(
                "INSERT INTO users (id, auth0_id, email, created_at, updated_at, onboarding_completed_at)"
                " VALUES (%(sub)s, %(sub)s, %(email)s, now(), now(), now())"
                " ON CONFLICT (id) DO UPDATE SET onboarding_completed_at = now()",
                user,
            )
    connection.close()
