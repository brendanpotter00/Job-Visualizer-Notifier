"""Shared JWT-claims type.

Lives in its own module (rather than in ``auth.dependencies`` or ``auth.jwt``)
so the validators (``jwt.py``, ``google_jwt.py``) and the FastAPI dependencies
(``dependencies.py``) can all import it without an import cycle — ``jwt.py`` and
``google_jwt.py`` already import each other, so the claims type can't live in
either of them.
"""

from collections.abc import Mapping
from typing import Any, TypedDict


class TokenClaims(TypedDict, total=False):
    sub: str
    email: str
    given_name: str | None
    family_name: str | None
    picture: str | None
    # Whether the identity provider verified ``email``. Google ID tokens carry
    # it natively; Auth0 access tokens carry it from the post-login Action
    # "Add Profile Claims to Access Token" (version 2). Older tokens may not
    # have it at all — read it through ``email_verified_claim``.
    email_verified: bool


def email_verified_claim(claims: Mapping[str, Any]) -> bool | None:
    """The token's ``email_verified`` claim, or ``None`` when it has none.

    ``None`` means "this token does not say", which is different from
    ``False``: the user row keeps whatever it already knew. A JSON boolean is
    taken as is; the strings ``"true"`` / ``"false"`` (some Google tokens have
    used them) are accepted too. Anything else counts as absent rather than
    being guessed.
    """
    value = claims.get("email_verified")
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered == "true":
            return True
        if lowered == "false":
            return False
    return None
