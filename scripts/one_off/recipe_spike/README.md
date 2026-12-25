# Recipe spike: what each site taught us

Notes from the August 2026 spike (ClickUp E7 / 7.2): can a one-time agent pass
produce a scrape recipe that replays with no AI in the loop? It can. The report is
`docs/spikes/2026-08-browser-agent-discovery.md`, and the production code is
`src/backend/api/services/recipe_runner.py` and `recipe_schema.py`.

`captures/*/FINDINGS.md` holds the evidence for each site. Tesla's is the most
instructive.

The harness (`capture.py`, `replay.py`, `recipe_schema.py`, `test_invariants.py`,
`recipes/`) is gone from the tree, though the notes still name it. Read it with
`git show 724924e4:scripts/one_off/recipe_spike/<name>`.
