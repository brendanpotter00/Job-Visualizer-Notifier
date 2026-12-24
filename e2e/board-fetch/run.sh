#!/usr/bin/env bash
# e2e/run.sh board-fetch [--fast] [--case BF-03] [--refresh-db] [--keep-up]
#
# Backend :8209 -> pytest, which also serves the stand-in boards on :8210 -> down.
# COSTS $0, always: no LLM, no proxy, no host but this machine.
# --fast skips the cases marked slow (they wait for a real retry).

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
PY="$REPO_ROOT/.venv/bin/python"

FAST=0
CASE=""
REFRESH_DB=0
KEEP_UP=0
while [ $# -gt 0 ]; do
  case "$1" in
    --fast) FAST=1; shift ;;
    --case) CASE="$2"; shift 2 ;;
    --refresh-db) REFRESH_DB=1; shift ;;
    --keep-up) KEEP_UP=1; shift ;;
    *) echo "board-fetch/run.sh: unknown arg $1" >&2; exit 2 ;;
  esac
done

echo "board-fetch: COST — \$0. No LLM call, no proxy, no network beyond this machine."

export E2E_BACKEND_PORT=8209
export E2E_BACKEND_URL="http://127.0.0.1:${E2E_BACKEND_PORT}"
export E2E_BOARDS_PORT=8210
export E2E_BOARDS_URL="http://127.0.0.1:${E2E_BOARDS_PORT}"
export E2E_TARGET_DB="jobscraper_e2e_board_fetch"
export E2E_EXPECTED_DB="$E2E_TARGET_DB"
export E2E_DATABASE_URL="postgresql://postgres:postgres@localhost:5432/${E2E_TARGET_DB}"
export E2E_ENV_FILE="$SCRIPT_DIR/env.board_fetch"
export E2E_PID_DIR="$SCRIPT_DIR/.pids"
export E2E_DB_SCHEMA_ONLY=1
export E2E_SKIP_FRONTEND=1
export E2E_BLANK_ANTHROPIC_KEY=1
export E2E_APP_MODULE="e2e.board-fetch.stack_app:app"
if [ -z "${E2E_SOURCE_DB:-}" ]; then
  if docker exec "${E2E_PG_CONTAINER:-jobscraper-postgres}" psql -U postgres -Atc \
       "SELECT 1 FROM pg_database WHERE datname='jobscraper_pr243'" 2>/dev/null | grep -q 1; then
    export E2E_SOURCE_DB="jobscraper_pr243"
  else
    export E2E_SOURCE_DB="jobscraper"
  fi
fi
echo "board-fetch: schema source $E2E_SOURCE_DB (read-only)"

LOCK_DIR="${TMPDIR:-/tmp}/jvn-e2e-$(printf '%s' "$REPO_ROOT" | shasum | cut -c1-12)/board-fetch.lock"
mkdir -p "$(dirname "$LOCK_DIR")"
if ! mkdir "$LOCK_DIR" 2>/dev/null; then
  OTHER_PID="$(cat "$LOCK_DIR/pid" 2>/dev/null || true)"
  if [ -n "$OTHER_PID" ] && ps -p "$OTHER_PID" -o pid= >/dev/null 2>&1; then
    echo "board-fetch: REFUSING TO START — another run (pid $OTHER_PID) holds :8209/:8210." >&2
    exit 2
  fi
  echo "board-fetch: clearing a stale run lock left by pid ${OTHER_PID:-unknown}"
  rm -rf "$LOCK_DIR"
  mkdir "$LOCK_DIR" || { echo "board-fetch: could not take the run lock" >&2; exit 2; }
fi
echo $$ > "$LOCK_DIR/pid"

RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)"
export E2E_ARTIFACTS_DIR="$SCRIPT_DIR/artifacts/$RUN_ID"
mkdir -p "$E2E_ARTIFACTS_DIR/stack" "$E2E_ARTIFACTS_DIR/cases"
START_TS=$(date +%s)
INTERRUPTED=0

cleanup() {
  local rc=$?
  if [ "$KEEP_UP" = "1" ]; then
    echo "board-fetch: --keep-up given; leaving the backend on :8209"
  else
    bash "$REPO_ROOT/e2e/shared/stack/stack_down.sh" || true
  fi
  "$PY" "$REPO_ROOT/e2e/write_summary.py" \
    --artifacts-dir "$E2E_ARTIFACTS_DIR" --section board-fetch \
    --elapsed-seconds "$(( $(date +%s) - START_TS ))" --exit-code "$rc" \
    --blocked "" --interrupted "$INTERRUPTED" --fast "$FAST" \
    || echo "board-fetch: write_summary.py failed (non-fatal)" >&2
  echo "board-fetch: summary written to $E2E_ARTIFACTS_DIR/summary.md"
  rm -rf "$LOCK_DIR"
  exit "$rc"
}
trap cleanup EXIT
trap 'INTERRUPTED=1; echo "board-fetch: ABORTED by a signal" >&2; exit 130' INT TERM

STACK_UP_ARGS=(--artifacts-dir "$E2E_ARTIFACTS_DIR/stack")
[ "$REFRESH_DB" = "1" ] && STACK_UP_ARGS+=(--refresh)
bash "$REPO_ROOT/e2e/shared/stack/stack_up.sh" "${STACK_UP_ARGS[@]}" || exit 1

PYTEST_ARGS=(-v --timeout=120)
if [ -n "$CASE" ]; then
  PYTEST_ARGS+=(-k "$(echo "$CASE" | tr '[:upper:]' '[:lower:]' | tr -d '-')")
elif [ "$FAST" = "1" ]; then
  PYTEST_ARGS+=(-m "not slow")
fi
"$PY" -m pytest "$SCRIPT_DIR/api" "${PYTEST_ARGS[@]}" --junitxml="$E2E_ARTIFACTS_DIR/pytest-junit.xml" || exit 1
