"""The shared e2e backend, with the four job-board APIs pointed at the local stand-in."""

from __future__ import annotations

import os

from e2e.shared.stack.e2e_app import app

from api.services import ashby_client, gem_client, greenhouse_client, lever_client
from api.tasks import procrastinate_app

_BOARDS_URL = os.environ["E2E_BOARDS_URL"]
greenhouse_client.GREENHOUSE_BASE_URL = f"{_BOARDS_URL}/greenhouse"
ashby_client.ASHBY_BASE_URL = f"{_BOARDS_URL}/ashby"
lever_client.LEVER_BASE_URL = f"{_BOARDS_URL}/lever"
gem_client.GEM_BASE_URL = f"{_BOARDS_URL}/gem"

# A real */30 tick in the middle of a run would count a second miss.
procrastinate_app.periodic_registry.periodic_tasks.clear()

__all__ = ["app"]
