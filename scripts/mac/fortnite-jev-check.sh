#!/usr/bin/env bash
# Cross-check Claude's Fortnite genre calls with Jev on a 10-island sample.
# Evidence is each island's own page text, already saved in the git-ignored
# benchmark-runs/fortnite-jev-check/islands.json. Jev is capped at $1.00 in this check's own ledger
# (the owner approved $1 on 2026-11-12).
#
#   scripts/mac/fortnite-jev-check.sh
source "$(dirname "$0")/common.sh"

WORKDIR="benchmark-runs/fortnite-jev-check"
JEV_CAP="${GAMETAGGER_JEV_CAP_USD:-1.00}"
if [[ ! -f "$WORKDIR/islands.json" ]]; then
  echo "Missing $WORKDIR/islands.json. Ask Claude to put the sample there first."
  exit 1
fi

echo "Sending 10 islands to Jev, capped at \$$JEV_CAP..."
uv run python experiments/fortnite-jev-check/run_check.py --live --budget-usd "$JEV_CAP" \
  --workdir "$WORKDIR"
echo
echo "Done. Results: $WORKDIR/summary.json"
