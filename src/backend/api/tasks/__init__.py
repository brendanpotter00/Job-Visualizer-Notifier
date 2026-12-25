"""Procrastinate task package."""

from .procrastinate_app import procrastinate_app

# Side-effect imports: register tasks on the app singleton.
from . import greenhouse_board  # noqa: F401
from . import ashby_board  # noqa: F401
from . import lever_board  # noqa: F401
from . import gem_board  # noqa: F401
from . import fetch_eightfold_company  # noqa: F401
from . import enqueue_eightfold_fan_out  # noqa: F401
from . import fetch_workday_company  # noqa: F401
from . import enqueue_workday_fan_out  # noqa: F401
from . import fetch_custom_company  # noqa: F401  (registers custom leaf task on app)
from . import claim_custom_companies  # noqa: F401  (registers custom claim periodic task)
from . import enqueue_recipe_fan_out  # noqa: F401  (registers the PUBLISHED recipe-board fan-out)
from . import discover_custom_company  # noqa: F401  (registers E7 discovery leaf task)
from . import reconcile_discovering  # noqa: F401  (registers the wedged-row sweep)
from . import reap_ownerless_companies  # noqa: F401  (registers the ownerless-row sweep)
from . import heartbeat  # noqa: F401  (registers heartbeat + cleanup periodic tasks)
from . import prune_run_logs  # noqa: F401  (registers the queue-job + scrape-run log cleanup)
from . import normalize_location  # noqa: F401
from . import scan_unnormalized  # noqa: F401
from . import send_email_digest  # noqa: F401  (registers the daily email digest periodic task)
from . import enrich_pending  # noqa: F401  (registers the backend Decider periodic task; runs when PERPLEXITY_API_KEY is set)

__all__ = ["procrastinate_app"]
