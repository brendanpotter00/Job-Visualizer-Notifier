#!/bin/bash
# gatewait.sh <run id>: exit when the run needs a decision, its PR is CI-ready, or it ended; then print its status.
DB=~/.no-mistakes/state.sqlite; id=$1
while :; do
  IFS='|' read -r st aw ready pr er <<< "$(sqlite3 -readonly $DB "select status,ifnull(awaiting_agent_since,''),ifnull(ci_ready_at,''),ifnull(pr_url,''),ifnull(error,'') from runs where id='$id'")"
  case "$st" in running|pending) [ -n "$aw$ready" ] && break;; *) break;; esac
  sleep 10
done
echo "status=$st parked_since=$aw ci_ready=$ready pr=$pr error=$er"; no-mistakes axi status --run $id 2>&1
