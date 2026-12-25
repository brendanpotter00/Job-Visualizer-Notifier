#!/bin/bash
# labset.sh <sha> <attempts>: wait for every Lab run of a commit, save job and step times, rerun, repeat.
R=brendanpotter00/Job-Visualizer-Notifier; SHA=$1; N=$2; O=$(dirname $0)/set; mkdir -p $O
until [ "$(gh run list -R $R --commit $SHA --json workflowName --jq '[.[]|select(.workflowName|startswith("Lab "))]|length')" = 4 ]; do sleep 5; done
gh run list -R $R --commit $SHA --json databaseId,workflowName --jq '.[]|select(.workflowName|startswith("Lab "))|[.databaseId,(.workflowName|sub("Lab ";""))]|@tsv' > $O/runs.tsv
for a in $(seq 1 $N); do
  [ $a -gt 1 ] && { while read -r id n; do gh run rerun -R $R $id < /dev/null; done < $O/runs.tsv; sleep 20; }
  while read -r id n; do
    until [ "$(gh api repos/$R/actions/runs/$id --jq '"\(.run_attempt) \(.status)"' < /dev/null)" = "$a completed" ]; do sleep 10; done
    gh api "repos/$R/actions/runs/$id/attempts/$a/jobs?per_page=50" < /dev/null > $O/$n-$a.json
    echo "$n attempt $a: $(gh api repos/$R/actions/runs/$id --jq .conclusion < /dev/null)"
  done < $O/runs.tsv
done
