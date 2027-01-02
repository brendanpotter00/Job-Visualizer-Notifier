# Add Companies — `/add-companies` (`ROUTES.MY_COMPANIES`, flag-gated)

Paste a company's careers URL and track the company behind it: one press, one
outcome (add / one-time discovery / already-public link / refusal). **No new
WebMCP tool covers this** — it is verified by the dedicated `e2e/add-companies`
regression gate, and this file is the cross-reference so a reader knows where the
real coverage lives.

**This file owns the URL half of the box only.** The same input accepts a company
*name*, which takes an entirely different backend path (`POST /api/companies/search-by-name`,
a paid Browserbase Search behind it) with its own gate and its own rules —
[`company-name-search.md`](company-name-search.md).

Page: `src/frontend/src/pages/MyCompaniesPage/` (kept its pre-rename internal name).
Flag: `VITE_CUSTOM_COMPANIES_ENABLED === 'true'` (on in the e2e frontend env) **and**
backend `CUSTOM_COMPANY_SOURCES_ENABLED=true` (set in `env.e2e`). `/add-companies/:id`
(`MY_COMPANY_DETAIL`) and `/my-companies` (`MY_COMPANIES_LEGACY`, a redirect) are the
sub-paths; the same gate covers them.

## Sub-features

- **One-press add** — `POST /api/users/companies` resolves the pasted URL, adds an ATS board
  directly or routes a non-ATS URL into one-time discovery.
- **Already-public dedupe** — three checks (ATS `(ats, board_token)`, careers host, name-in-
  domain) short-circuit to `already_public` and write nothing; `matchKind` decides whether
  "Track anyway" is offered.
- **Discovery checklist / network log / live view** — the five-step setup narration (behind
  `VITE_DISCOVERY_PROGRESS_ENABLED`, also on in the e2e env).
- **Rename, delete/purge, monthly cap, ownership isolation, idempotent re-add,
  `trackAnyway` override.**

## How to get to it (user POV)

Sidebar "Add Companies" (only when the flag is on), route `/add-companies`. Sign-in
required. Signed-out shows the gate.

## Driving it with WebMCP

**There is no WebMCP tool for the add flow** — it is a form-driven, LLM-and-browser-backed
pipeline, not a store/endpoint the 14 tools wrap. Do not try to synthesize it from Tier-3
tools. Instead:

- **Verify it through its own gate:** `e2e/run.sh add-companies` (full), `--fast` (cheap
  subset), `--case AC-06` (one case). See `.claude/skills/e2e-gate/SKILL.md` and
  `e2e/add-companies/CASES.md`.
- **The user cases, mapped to gate cases** (assertions live in `CASES.md` — this only points):

  | User outcome | Gate case(s) |
  |---|---|
  | Careers-host dedupe (script boards), terminal — no way past | AC-01 (Microsoft), AC-02 (Amazon) |
  | Embedded-Workday careers URL adds and harvests | AC-03 (Cisco) |
  | Non-ATS URL → one-time discovery → VERIFIED | AC-04 (Atlassian), AC-05 (Jane Street) |
  | Name-in-domain match, "This isn't the same company" escape hatch | AC-06 / AC-06a (Spotify) |
  | Delete + purge + `ownerlessCount` delta + fresh re-add | AC-07 (Cisco) |
  | The full human add journey (paste → one press → success) | AC-08 (Cisco, UI) |
  | Feature flags off (sources / discovery) → 503 / `no_ats_detected` | AC-09 |
  | Ownership isolation (two users; 403 on jobs, 404 on delete) | AC-10 |
  | Idempotent re-add, zero extra spend | AC-11 (Atlassian) |
  | Server-side `trackAnyway` override still works | AC-12 (Microsoft) |

Two checks that no other section can make are in `e2e/pages/ui/`, and `./local check` runs
them: `live-view-url.spec.ts` (the address of the live view reaches the frame whole) and
`name-search.spec.ts` (a typed name is sent exactly as typed; see
[`company-name-search.md`](company-name-search.md)).

## Gotchas

- **Its coverage is the gate, not this skill.** Run `e2e/run.sh add-companies`.
- **Presence is not liveness.** Measured across the live-view regression, the pre-closers
  commit scored **98.7%** on-screen while the frame painted *"Debugging connection was
  closed"* for the whole session. Never assert an on-screen percentage alone — assert the
  URL is unclipped, and read what the frame rendered.
- **Both flags must be on**, and `./local` and the gates set them:
  `VITE_CUSTOM_COMPANIES_ENABLED` and `CUSTOM_COMPANY_SOURCES_ENABLED`. With either off, the
  page is absent or the API answers 503.
- **Discovery costs a live Claude Haiku call** in the full gate (AC-04/05/06), which reads
  the key from the shell or `.env.local`. `--fast` is $0 and gets no key. `./local` has none
  either, so there a board that needs discovery is not added.
