#!/bin/sh
# Usage: replay.sh <version> <run> <set> [replay options...]
# Replays the cases in <set>.cases.json with the reviewer in trees/<version>,
# writing runs/<run>.json, runs/<run>-candidates.json, and runs/<run>.log.
# Every version reads the same configuration, cases, and labels; only the tree
# differs, and the measurement records that tree's commit.
E=$(cd "$(dirname "$0")" && pwd)
version=$1; run=$2; set=$3; shift 3
cd "$E/trees/$version" || exit 2
exec python3 -m prwarden.evaluate \
  --env-file "$E/eval.env" \
  --repositories-file "$E/repositories.json" \
  --cases "$E/$set.cases.json" \
  --labels "$E/$set.labels.json" \
  --candidates "$E/runs/$run-candidates.json" \
  replay --arms "$E/arms.json" --arm opus-code \
  --metrics "$E/runs/$run.json" "$@" > "$E/runs/$run.log" 2>&1
