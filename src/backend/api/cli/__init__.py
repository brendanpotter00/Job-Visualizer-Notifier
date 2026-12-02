"""Owner command-line tools, run inside the backend container.

The image copies ``src/backend/api`` to ``/app/api`` with ``PYTHONPATH=/app``,
so a tool here runs in production as ``python -m api.cli.<module>`` (through
``railway ssh``). None of them imports the FastAPI app or starts a worker.
"""
