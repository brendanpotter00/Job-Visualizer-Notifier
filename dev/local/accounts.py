"""The invented people you can sign in as. They exist in local databases only."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast, get_args

Kind = Literal["user", "admin", "pro", "new"]
KINDS: tuple[Kind, ...] = get_args(Kind)
# Not a kind of account: the last "new" one, signing in once more.
AGAIN = "again"


@dataclass(frozen=True)
class Identity:
    """What a sign-in token says about someone."""

    subject: str
    email: str
    given_name: str


def identity(kind: Kind) -> Identity:
    """``new`` is somebody else every time, so it always goes through onboarding."""
    return _named(f"new-{secrets.token_hex(4)}" if kind == "new" else kind)


def sign_in(kind: str, last_new: Path) -> Identity | None:
    """Who signs in. ``last_new`` is the file that remembers the last new account;
    ``None`` when there was none yet."""
    if kind == AGAIN:
        return _named(last_new.read_text()) if last_new.exists() else None
    who = identity(cast(Kind, kind))
    if kind == "new":
        last_new.write_text(who.email.partition("@")[0])
    return who


def _named(name: str) -> Identity:
    # A Google subject counts as a verified address, which the email digest needs.
    return Identity(f"google-oauth2|local-{name}", f"{name}@local.test", f"Local {name}")
