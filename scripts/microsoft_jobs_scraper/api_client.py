"""
API client for Microsoft Jobs Eightfold endpoints

Microsoft's career site uses Eightfold ATS which provides JSON APIs
for job search and details. This module handles all API interactions.
"""

import asyncio
import re
import logging
from typing import Dict, Any, Optional, List
from playwright.async_api import Page

from .config import BASE_URL, API_BASE, DOMAIN, LOCATION_FILTER

logger = logging.getLogger(__name__)

# Bound the in-browser fetch. Mirrors the Apple fix — Microsoft uses the
# same page.evaluate(fetch) pattern and is currently healthy, but a future
# Eightfold/edge slowdown would otherwise cause the same silent 90-min
# hang we saw on Apple. See docs/implementations/appleScraperHangFix/PLAN.md.
_FETCH_BROWSER_TIMEOUT_MS = 15_000
_FETCH_OUTER_TIMEOUT_S = 20.0

# JS payload that runs inside the page context. AbortController + setTimeout
# bound the in-page fetch; the Python-side asyncio.wait_for is the
# belt-and-suspenders if the JS abort doesn't propagate.
_FETCH_JS = """
async ({url, timeoutMs, headers}) => {
    const ctrl = new AbortController();
    const t = setTimeout(() => ctrl.abort(), timeoutMs);
    try {
        const r = await fetch(url, { headers, signal: ctrl.signal });
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        return await r.json();
    } finally {
        clearTimeout(t);
    }
}
"""

_JSON_HEADERS = {
    "Accept": "application/json",
    "Content-Type": "application/json",
}


class JobSearchError(Exception):
    """Raised when job search API fails"""
    pass


class JobDetailsFetchError(Exception):
    """Raised when fetching job details fails (network, API, or parsing error)"""
    pass


def _format_location(loc: Any) -> str:
    """
    Format location from various API response formats into a string.

    Handles: string, dict with city/state/country, or list of locations.
    """
    if not loc:
        return ""
    if isinstance(loc, str):
        return loc
    if isinstance(loc, list) and len(loc) > 0:
        return _format_location(loc[0])  # Use first location
    if isinstance(loc, dict):
        parts = [loc.get("city", ""), loc.get("state", ""), loc.get("country", "")]
        return ", ".join(filter(None, parts))
    return str(loc)


async def fetch_search_results(
    page: Page,
    query: str,
    start: int = 0,
    location: str = LOCATION_FILTER
) -> Dict[str, Any]:
    """
    Fetch job search results from Microsoft's Eightfold API

    Args:
        page: Playwright page object (used for making authenticated requests)
        query: Search keyword (e.g., "software engineer")
        start: Pagination offset (0, 10, 20, ...)
        location: Location filter (e.g., "United States")

    Returns:
        Dictionary with search results from API

    Raises:
        JobSearchError: If the API request fails
    """
    # Build API URL with query parameters
    api_url = (
        f"{BASE_URL}{API_BASE}/search"
        f"?domain={DOMAIN}"
        f"&query={query}"
        f"&location={location}"
        f"&start={start}"
    )

    try:
        response = await asyncio.wait_for(
            page.evaluate(
                _FETCH_JS,
                {
                    "url": api_url,
                    "timeoutMs": _FETCH_BROWSER_TIMEOUT_MS,
                    "headers": _JSON_HEADERS,
                },
            ),
            timeout=_FETCH_OUTER_TIMEOUT_S,
        )

        return _parse_search_response(response)

    except asyncio.TimeoutError as e:
        logger.error(
            "Search outer timeout (start=%d) after %.0fs",
            start, _FETCH_OUTER_TIMEOUT_S,
        )
        raise JobSearchError(
            f"Search timed out after {_FETCH_OUTER_TIMEOUT_S}s"
        ) from e
    except Exception as e:
        logger.error(f"Error fetching search results: {e}")
        raise JobSearchError(f"Failed to fetch search results: {e}") from e


_POSITIONS_KEYS = ("positions", "data", "results", "jobs", "hits")


def _extract_positions_array(data: Dict[str, Any]) -> List[Any]:
    """
    Extract positions array from various API response formats.

    Raises:
        JobSearchError: If no known key holds a list. An empty list is valid and
            means there are no more results.
    """
    # Handle nested structure (e.g., data.positions)
    containers = [data] + [data[k] for k in _POSITIONS_KEYS if isinstance(data.get(k), dict)]
    arrays = [c[k] for c in containers for k in _POSITIONS_KEYS if isinstance(c.get(k), list)]
    if not arrays:
        raise JobSearchError(f"Search response has no positions list (keys: {list(data.keys())})")
    return next((a for a in arrays if a), [])


def _parse_search_response(data: Dict[str, Any]) -> Dict[str, Any]:
    """
    Parse search API response into standardized format.

    Args:
        data: Raw API response

    Returns:
        Parsed response with jobs list and pagination info

    Raises:
        JobSearchError: If there is no positions list, or none of its positions parse
    """
    positions = _extract_positions_array(data)

    logger.debug(f"API response keys: {list(data.keys()) if isinstance(data, dict) else type(data)}")
    logger.debug(f"Found {len(positions)} positions")

    if positions:
        logger.debug(f"First position type: {type(positions[0])}")
        if isinstance(positions[0], dict):
            logger.debug(f"First position keys: {list(positions[0].keys())[:10]}")

    total_count = data.get("totalCount") or data.get("total") or data.get("count") or len(positions)
    jobs = [job for pos in positions if (job := _parse_position_from_search(pos))]
    if positions and not jobs:
        raise JobSearchError(f"None of the {len(positions)} positions could be parsed")

    return {
        "jobs": jobs,
        "total_count": total_count,
        "has_more": len(positions) > 0,
    }


def _get_first_of(data: Dict[str, Any], *keys: str, default: Any = "") -> Any:
    """Return the first non-None value from the given keys, or default."""
    for key in keys:
        value = data.get(key)
        if value is not None:
            return value
    return default


def _parse_position_from_search(pos: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    Parse a single position from search results.

    Microsoft Eightfold API returns positions with fields like:
    id, displayJobId, name, locations, postedTs.

    Args:
        pos: Position data from search API

    Returns:
        Standardized job dictionary or None
    """
    if not isinstance(pos, dict):
        logger.warning(f"Position is not a dict: {type(pos)}")
        return None

    position_id = str(pos.get("id", ""))
    if not position_id:
        logger.warning(f"Position missing 'id' field. Available keys: {list(pos.keys())[:5]}")
        return None

    try:
        return {
            "id": position_id,
            "job_number": _get_first_of(pos, "displayJobId", "jobNumber", "requisitionId"),
            "title": _get_first_of(pos, "name", "title"),
            "location": _format_location(pos.get("locations") or pos.get("location")),
            "posted_date": _get_first_of(pos, "postedTs", "postedDate", "createdTs"),
            "job_url": f"{BASE_URL}/careers/apply?pid={position_id}",
            "company": "microsoft",
        }
    except Exception as e:
        logger.warning(f"Error parsing position {position_id}: {e}")
        return None


async def fetch_job_details(page: Page, position_id: str) -> Dict[str, Any]:
    """
    Fetch job details from Microsoft's position details API

    Args:
        page: Playwright page object
        position_id: Microsoft position ID (e.g., "1970393556642428")

    Returns:
        Dictionary with detailed job information

    Raises:
        JobDetailsFetchError: If the API request fails
    """
    api_url = (
        f"{BASE_URL}{API_BASE}/position_details"
        f"?position_id={position_id}"
        f"&domain={DOMAIN}"
    )

    try:
        response = await asyncio.wait_for(
            page.evaluate(
                _FETCH_JS,
                {
                    "url": api_url,
                    "timeoutMs": _FETCH_BROWSER_TIMEOUT_MS,
                    "headers": _JSON_HEADERS,
                },
            ),
            timeout=_FETCH_OUTER_TIMEOUT_S,
        )

        return _parse_details_response(response, position_id)

    except asyncio.TimeoutError as e:
        logger.error(
            "Detail fetch outer timeout for job %s after %.0fs",
            position_id, _FETCH_OUTER_TIMEOUT_S,
        )
        raise JobDetailsFetchError(
            f"Detail fetch timed out for job {position_id} after {_FETCH_OUTER_TIMEOUT_S}s"
        ) from e
    except Exception as e:
        logger.error(f"Error fetching job details for {position_id}: {e}")
        raise JobDetailsFetchError(f"Failed to fetch details for job {position_id}: {e}") from e


def _parse_details_response(data: Dict[str, Any], position_id: str) -> Dict[str, Any]:
    """
    Parse position details API response.

    Args:
        data: Raw API response
        position_id: The position ID for reference

    Returns:
        Standardized job details dictionary
    """
    # Handle nested response structure - API wraps response in "data" or "position"
    pos = data.get("data") or data.get("position") or data

    # Extract qualifications
    min_quals = parse_qualifications(_get_first_of(pos, "minimumQualifications", "minQualifications"))
    pref_quals = parse_qualifications(_get_first_of(pos, "preferredQualifications", "prefQualifications"))

    # Fallback to requirements field for minimum qualifications
    if not min_quals and "requirements" in pos:
        requirements = pos["requirements"]
        min_quals = parse_qualifications(requirements) if isinstance(requirements, str) else requirements

    return {
        "title": _get_first_of(pos, "title", "name"),
        "position_id": position_id,
        "job_number": _get_first_of(pos, "jobNumber", "requisitionId"),
        "description": _get_first_of(pos, "description", "jobDescription"),
        "responsibilities": _get_first_of(pos, "responsibilities", "jobResponsibilities"),
        "minimum_qualifications": min_quals,
        "preferred_qualifications": pref_quals,
        "location": _format_location(pos.get("location")),
        "salary_range": extract_salary(pos),
        "work_site": _get_first_of(pos, "workSite", "workLocation", "remoteType"),
        "travel": _get_first_of(pos, "travel", "travelPercentage"),
        "profession": _get_first_of(pos, "profession", "category", "jobFamily"),
        "discipline": _get_first_of(pos, "discipline", "subCategory"),
        "role_type": _get_first_of(pos, "roleType", "employmentType"),
        "employment_type": _get_first_of(pos, "employmentType", "jobType"),
        "posted_on": _get_first_of(pos, "postedDate", "datePosted"),
        "raw_api_response": data,
    }


def parse_qualifications(text: Optional[str]) -> List[str]:
    """
    Parse qualifications text into a list

    Handles newline-separated or HTML-formatted qualification lists.

    Args:
        text: Qualifications string (may contain newlines or HTML)

    Returns:
        List of individual qualification strings
    """
    if not text:
        return []

    if isinstance(text, list):
        return [str(q).strip() for q in text if str(q).strip()]

    # Remove HTML tags if present
    clean_text = re.sub(r"<[^>]+>", "\n", text)

    # Split by newlines and bullet points
    lines = re.split(r"[\n\r]+|(?:^|\n)\s*[\u2022\u2023\u25E6\u2043\u2219\-\*]\s*", clean_text)

    # Filter empty lines and clean up
    return [line.strip() for line in lines if line.strip()]


def extract_salary(data: Dict[str, Any]) -> Optional[str]:
    """
    Extract salary range from API response

    Args:
        data: Raw API response data

    Returns:
        Salary range string (e.g., "$141,800 - $258,600") or None
    """
    # Check common salary field names
    for key in ("salaryRange", "salary", "basePay"):
        if data.get(key):
            return str(data[key])

    # Check for min/max salary fields
    min_sal = data.get("minSalary") or data.get("salaryMin")
    max_sal = data.get("maxSalary") or data.get("salaryMax")

    if min_sal and max_sal:
        if isinstance(min_sal, (int, float)):
            return f"${min_sal:,} - ${max_sal:,}"
        return f"{min_sal} - {max_sal}"

    return None


def get_apply_url(position_id: str) -> str:
    """
    Build application URL for a job

    Args:
        position_id: Microsoft position ID

    Returns:
        Application URL
    """
    return f"{BASE_URL}/careers/apply?pid={position_id}"
