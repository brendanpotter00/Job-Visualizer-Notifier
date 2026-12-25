#!/bin/bash
# testslot.sh [minutes]: exit when no no-mistakes run on this Mac is in its test step and the
# north-star loop removal (e08aze), which goes before mine, is past it.
DB=~/.no-mistakes/state.sqlite; END=$(( $(date +%s) + ${1:-45}*60 )); free=0
Q="select r.branch||' '||s.status from step_results s join runs r on r.id=s.run_id where s.step_name='test' and r.status in ('running','pending') and (s.status in ('running','fixing') or (r.branch='claude/project-thread-e08aze' and s.status<>'completed'))"
while [ $(date +%s) -lt $END ]; do
  o=$(sqlite3 -readonly $DB "$Q")
  if [ -z "$o" ]; then free=$((free+1)); [ $free -ge 2 ] && { echo "slot free $(date -u +%H:%M:%SZ)"; exit 0; }; else free=0; fi
  sleep 15
done
echo "still busy $(date -u +%H:%M:%SZ)"; echo "$o"
