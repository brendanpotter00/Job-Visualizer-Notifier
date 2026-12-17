"""Combine every location an ATS lists for a job into one string.

ATS boards often list more than one place for a job. Greenhouse and Gem
send ``offices`` (a list) plus ``location.name``. Ashby sends
``secondaryLocations``. Lever sends ``categories.allLocations``.

The scrapers used to keep only the first one. Greenhouse sorts ``offices``
by name, so a "San Francisco or New York" job was stored as
"Office - New York City" and got no San Francisco tag (Vercel, 2026-12-16).

``normalize_location`` tags a job from ``job_listings.location`` alone, so
every place has to be in that string. The ``"; "`` separator also raises the
over-generation ceiling in ``llm_client.max_plausible_locations``.
"""

from __future__ import annotations

import re
from typing import Iterable, Optional

SEPARATOR = "; "


def _starts_with(long: str, short: str) -> bool:
    """True if ``long`` starts with ``short`` as whole words.

    Whole words so "Sun" is not found at the start of "Sunnyvale". Start only
    so "Mexico" is not lost to "New Mexico".
    """
    return re.match(rf"{re.escape(short)}(?!\w)", long) is not None


def join_locations(candidates: Iterable[object]) -> Optional[str]:
    """Join distinct location strings with ``"; "``, first-seen order.

    Skips non-strings and blanks. Drops a string that repeats another, or
    that a longer one starts with as whole words ("San Francisco, CA" starts
    with "San Francisco"), ignoring case. "Mexico" and "New Mexico" both
    stay. Returns None when nothing is left.
    """
    names = [c.strip() for c in candidates if isinstance(c, str) and c.strip()]

    kept: list[str] = []
    for i, name in enumerate(names):
        key = name.casefold()
        if any(k.casefold() == key for k in kept):
            continue
        if any(
            other.casefold() != key and _starts_with(other.casefold(), key)
            for j, other in enumerate(names)
            if j != i
        ):
            continue
        kept.append(name)
    return SEPARATOR.join(kept) or None
