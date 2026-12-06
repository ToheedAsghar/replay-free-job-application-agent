#!/usr/bin/env bash
# Run demo scenarios 1-5 and write docs/metrics.md (+ .csv) from the run files.
#
#   bash demo/run_all.sh            # PAID: scenario 1 (one learn), 3 (one new question), 4 (one repair), 5 (all three agents)
#   bash demo/run_all.sh --free     # only scenario 2 (replay of what is already learned: no model call)
#
# Everything runs against the made-up test profile. Real sites are fill-only: Submit is never clicked there.
# Run logs: scenarios 1-4 in storage/runs-demo; the comparison (scenario 5) in storage/runs-comparison, wiped first.
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-.venv/bin/python}"
# scenarios 1-4 log to their own folder; ONLY scenario 5 feeds docs/metrics.md, from a wiped folder of its own
export JOBAGENT_RUNS_DIR="${JOBAGENT_RUNS_DIR:-storage/runs-demo}"
COMPARISON_RUNS_DIR="${COMPARISON_RUNS_DIR:-storage/runs-comparison}"

if [[ "${1:-}" == "--free" ]]; then
  "$PY" demo/scenario2_similar_forms.py
  exit 0
fi

echo "### scenario 1 — new site learned once"
"$PY" demo/scenario1_new_site.py
echo "### scenario 2 — a learned form replays at 0 calls"
"$PY" demo/scenario2_similar_forms.py
echo "### scenario 3 — something new"
"$PY" demo/scenario3_something_new.py
echo "### scenario 4 — broken page healed once"
"$PY" demo/scenario4_broken.py
echo "### scenario 5 — three agents, same jobs"
rm -rf "$COMPARISON_RUNS_DIR"
JOBAGENT_RUNS_DIR="$COMPARISON_RUNS_DIR" "$PY" demo/scenario5_baselines.py
echo "metrics: docs/metrics.md"
