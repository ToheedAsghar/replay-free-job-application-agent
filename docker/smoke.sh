#!/usr/bin/env bash
# Smoke run: replay a seeded playbook against the mock ATS inside the container.
# No API key, no model call: the run must cost 0 and the mock must receive one POST.
set -euo pipefail
cd "$(dirname "$0")/.."

store="$(mktemp -d)"
cp -r docker/seed/. "$store"/
meter=storage/runs/tokens.jsonl
count_rows() { if [ -f "$meter" ]; then wc -l < "$meter"; else echo 0; fi; }
before="$(count_rows)"

python -m uvicorn mock_ats.app:app --host 127.0.0.1 --port 8000 --log-level warning &
server=$!
trap 'kill "$server" 2>/dev/null || true' EXIT
for _ in $(seq 1 50); do
  python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/')" 2>/dev/null && break
  sleep 0.2
done

# With the key unset, any model call would crash, which is what enforces "0 model calls".
# apply exits 0 only when the success gate passes, which for --mock needs the POST received
unset OPENAI_API_KEY GEMINI_API_KEY LLM_PROVIDER
python -m jobagent.apply http://127.0.0.1:8000/ --mock --company Globex \
  --profile test_data/profile.json --store-root "$store"

new_rows=$(( $(count_rows) - before ))
# (the row count is a second check: a fresh image has no meter file, so it starts at 0)
echo "new meter rows: $new_rows"
[ "$new_rows" -eq 0 ]
echo "SMOKE OK: replayed from the seeded playbook, mock received the POST, 0 model calls"
