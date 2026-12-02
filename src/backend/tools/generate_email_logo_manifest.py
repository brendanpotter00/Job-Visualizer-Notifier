"""Regenerate ``api/data/email_logo_icons.json``: which companies have an icon.

    cd src/backend && ../../.venv/bin/python tools/generate_email_logo_manifest.py

The digest email shows each job's company icon from
``<PUBLIC_SITE_URL>/logos/icons/<company_id>.png``, the frontend's
``src/frontend/public/logos/icons`` served by Vercel. A missing file would be a
broken image in someone's inbox, so the email draws an initial-letter box for
any company without one. The backend image (``src/backend/Dockerfile``) does not
contain ``src/frontend``, so the list of icons that exist is committed here as
data. ``api/tests/test_email_logo_manifest.py`` fails when the folder and this
file disagree; re-run this script after adding or removing a logo (the
``fetch-company-logo`` skill writes them).

Lives in ``tools/`` rather than ``scripts/`` for the reason given in
``tools/generate_taxonomy_artifact.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

_SRC_BACKEND = Path(__file__).resolve().parents[1]
_REPO_ROOT = _SRC_BACKEND.parents[1]
ICONS_DIR = _REPO_ROOT / "src" / "frontend" / "public" / "logos" / "icons"
MANIFEST_PATH = _SRC_BACKEND / "api" / "data" / "email_logo_icons.json"


def icon_ids(icons_dir: Path = ICONS_DIR) -> list[str]:
    """Company ids with an icon file, sorted."""
    return sorted(path.stem for path in icons_dir.glob("*.png") if path.is_file())


def build_manifest(icons: list[str]) -> dict[str, object]:
    return {
        "_generated_by": "src/backend/tools/generate_email_logo_manifest.py",
        "_source": "src/frontend/public/logos/icons/*.png",
        "icons": icons,
    }


def main() -> None:
    icons = icon_ids()
    MANIFEST_PATH.write_text(json.dumps(build_manifest(icons), indent=2) + "\n")
    print(f"wrote {len(icons)} icon ids to {MANIFEST_PATH}")


if __name__ == "__main__":
    main()
