"""The invented people you can sign in as. They exist in local databases only."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import Literal, get_args

Kind = Literal["user", "admin", "pro", "new"]
KINDS: tuple[Kind, ...] = get_args(Kind)


@dataclass(frozen=True)
class Identity:
    """What a sign-in token says about someone."""

    subject: str
    email: str
    given_name: str


def identity(kind: Kind) -> Identity:
    """``new`` is somebody else every time, so it always goes through onboarding."""
    name = f"new-{secrets.token_hex(4)}" if kind == "new" else kind
    # A Google subject counts as a verified address, which the email digest needs.
    return Identity(f"google-oauth2|local-{name}", f"{name}@local.test", f"Local {name}")
