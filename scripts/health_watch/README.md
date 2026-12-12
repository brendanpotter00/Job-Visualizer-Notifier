# scraper-health-watch — every-3h watchdog runbook

The agentic watchdog for JVN's scrape pipeline, fired **every 3h** by launchd.
The logic lives in `.claude/skills/scraper-health-watch/SKILL.md` (single source
of truth — any Claude session can invoke it interactively). This directory is the
scheduling shell around it.

**What a run does:** read-only SQL against prod (silent-zero/staleness,
**fleet-wide coverage collapse**, mass-closure, worker heartbeat) → if something is
wrong, probe the dead board, research where it moved (subagent), open a fix PR
(**never merges**), and text Brendan via the `message-brendan` skill (SendBlue).
An **active outage** (worker dead, coverage collapse, mass closure) re-alerts on
**every run** until it clears — no 72h self-suppression (that silenced the
2026-08-29 outage after one text). Drift (a single moved board) still dedupes on
its open PR. Healthy runs are silent except a heartbeat log line; one all-clear
text goes out if none has been sent for ~a week, so a silent watchdog is
distinguishable from a healthy system.

## Pieces

| Path | Role |
|---|---|
| `.claude/skills/scraper-health-watch/SKILL.md` | The watchdog procedure (+ `templates/` for the fix migration & PR body) |
| `.claude/commands/health-watch-once.md` | Headless shim the wrapper invokes (`claude -p /health-watch-once`) |
| `scripts/health_watch/wrapper.sh` | launchd entry point: 90-min hard timeout, process-group kill, single-flight lock, heartbeat-advance check, 6h-cooldown failure text that names the cause, sign-in expiry warning |
| `scripts/health_watch/claude_auth.sh` | Sourced by this wrapper **and** `scripts/north_star_loop/wrapper.sh`: loads the Keychain token, reads the sign-in expiry, names a failed run's cause |
| `scripts/health_watch/com.bp.jvn-health-watch.plist.template` | LaunchAgent definition (every 3h — `StartCalendarInterval` array of 8 slots) |
| `scripts/health_watch/install_launch_agent.sh` | Idempotent install/reinstall |

Runtime state (not in the repo):

- `~/Library/Application Support/jvn-health-watch/heartbeat.log` — one line per
  run (any verdict). `tail -1` proves the watchdog ran and what it found.
- `~/Library/Application Support/jvn-health-watch/state.json` — last-texted
  timestamps per alert key + `last_allclear` (weekly all-clear gate).
- `~/Library/Logs/jvn-health-watch.{log,err}` — full run output. **No rotation;
  grows unbounded** (same caveat as job-watcher). claude's own errors (expired
  sign-in, usage limit) land in the `.log`. The wrapper captures claude's output
  in `last-run.{out,err}` (state dir) and copies it into these logs when claude
  exits, so `tail -f` shows a run's output at the end, not live.
- `wrapper-fail-last-text`, `login-expiry-last-text` (state dir) — cooldown
  stamps for the wrapper's own texts (6h and 24h).

## Claude sign-in (one-time setup)

`claude -p` under launchd needs a sign-in. The interactive claude.ai sign-in
ends about every 30 days, and each time the watchdog went blind until someone
signed in again (2026-10-15/16 for ~21h, 2026-11-14, next ~2026-12-13). A
long-lived token from `claude setup-token` replaces it. Do this once, in a
terminal on this Mac:

```sh
claude setup-token        # opens a browser; prints a long-lived token
security add-generic-password -a "$USER" -s claude-code-oauth-token -w
                          # paste the token at the prompt (keeps it out of shell history)
```

Both wrappers (this one and the north-star loop's) then export it as
`CLAUDE_CODE_OAUTH_TOKEN` before running claude. To replace a token, delete the
item first (`security delete-generic-password -s claude-code-oauth-token`) and
add it again. Check it is picked up: the next run's `.log` says
`claude auth: long-lived token from the Keychain`.

- **No token, or the lookup fails** (item missing, empty, keychain locked after
  a reboot): nothing is exported and claude falls back to the stored claude.ai
  sign-in. An empty value is never exported.
- **Early warning:** while there is no token, the wrapper reads
  `claude auth status` each run. If the sign-in ends within 3 days it texts once
  a day telling you to run `claude setup-token`. A failed or unreadable check
  sends nothing and never blocks the run.
- **The token is never written to the repo, the plist or the logs.** Don't put
  it in the plist template: every agent Bash call can see the environment.
- **Not covered:** usage limits (5-hour and weekly) are shared by every scheduled
  Claude job; a token does not lift them. job-watcher's wrapper lives in its own
  repo and does not use this helper.

## Ops

```sh
sh scripts/health_watch/install_launch_agent.sh          # install / reinstall
launchctl kickstart gui/$(id -u)/com.bp.jvn-health-watch # fire now
launchctl print gui/$(id -u)/com.bp.jvn-health-watch     # status + next fire
launchctl bootout gui/$(id -u)/com.bp.jvn-health-watch   # pause (uninstall)
tail -f ~/Library/Logs/jvn-health-watch.log              # watch a run
tail -5 "$HOME/Library/Application Support/jvn-health-watch/heartbeat.log"
sh scripts/health_watch/wrapper.sh                       # manual headless run
```

Supervised interactive run (recommended after changing the skill): in a Claude
session at the repo root, invoke the `scraper-health-watch` skill and watch it
end-to-end. Drills that exercise the alert path without real findings:
`scraper-health-watch drill unknown`, `drill heartbeat` (texts get a `[DRILL]`
prefix; 72h cooldown per scenario).

## Design notes / caveats

- **Dedupe drift, never an outage:** open PRs labeled `scraper-health` carry a
  machine-readable `Companies:` line; companies already covered by an open PR
  never re-text. **CRITICAL alerts (worker dead, coverage collapse, mass closure,
  prod unreachable) re-text every run** with an escalating duration — no cooldown
  (SKILL.md §4.2). Only informational, known-needs-human alerts (`notfound:*`,
  `close_volume_high:global`, drills, ...) cool down 72h via `state.json`. A
  vendor outage past 3 days carries its day count and current dark-tenant count.
- **`board_empty` texts on a change, not a timer:** a latched company whose
  board is alive but empty texts once, then again only if its frozen OPEN row
  count changes. With 0 OPEN rows (nothing frozen, e.g. corma) it is
  heartbeat-only. Before this it re-texted every 72h forever (~9 identical
  corma texts by 2026-12).
- **Thresholds are fleet-relative, not absolute** (SKILL.md §2 constants). The
  global mass-closure alarm is `greatest(1000, 10 × enabled_companies)` and fires
  only when the OPEN corpus also net-shrank ≥5%; coverage collapse is a fraction
  of the enabled fleet. This is load-bearing: a fixed count silently becomes a
  false alarm as the fleet grows, and a CRITICAL key re-texts every run, so the
  drift arrives as a pager that cannot be snoozed (2026-09-17: fleet 133 → 193
  pushed normal weekday closures to ~780–1040, the fixed `MASS_CLOSE_GLOBAL = 1000`
  paged every 3h while the corpus was growing). The heartbeat line now logs
  `mass_closure=none(<observed>/<threshold>)` on every run so the next such drift
  is visible as a rising ratio long before it pages. **If a threshold starts
  firing on healthy prod, fix the threshold — never mute the check.**
- **Safety boundary:** the skill's §0 hard rules — prod strictly read-only,
  never merge/deploy, repo writes only in a throwaway worktree. The fix
  migration's stale-row close-out executes only when Brendan merges + deploys.
- **Sleep semantics:** `StartCalendarInterval` fires once on wake if the Mac
  slept through a 3h slot; a fully-off Mac skips those slots. The wrapper's 90-min
  cap means a wedged run can never block the next slot's fire (see job-watcher's
  2026-07-26 44h-wedge incident for why this is load-bearing).
- **Failure visibility:** wrapper failures (nonzero exit, or exit 0 without the
  heartbeat advancing) text Brendan at most once per 6h. The text names the
  cause when claude's output shows it: `Claude auth expired - run claude
  setup-token`, `Claude usage limit hit (<limit and reset time>)`, otherwise the
  exit code. If SendBlue itself is
  down, the watchdog is dark — which is exactly what the weekly all-clear text
  makes detectable (its absence over ~a week means check the logs).
- `claude` binary path is hardcoded to `/Users/bpotter/.local/bin/claude` in
  the wrapper (the installer-managed symlink); a Claude Code install-path
  change silently broke job-watcher once. If ticks start failing with
  "binary not found", fix `CLAUDE_BIN` there.
- The scheduled fire runs from the **main checkout** (`PROJECT_DIR`), so
  `/health-watch-once` and the skill resolve from whatever branch is checked
  out there. If that branch predates the watchdog files, the run fails — the
  heartbeat-advance check catches it and the wrapper texts (6h cooldown).
  Keep the main checkout on `main`, or export `JVN_HEALTH_PROJECT_DIR` to a
  checkout that has the files. **Editing the skill only takes effect once the
  main checkout has the new SKILL.md** (merge to `main` + update that checkout,
  or point `JVN_HEALTH_PROJECT_DIR` at a checkout that already has it).
