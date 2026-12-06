"""Phase 5, Task 33 — how many Phase 4 passes does the honest gate (Task 32) turn into fails?

The comparison logs (storage/runs-comparison) keep each run's verdict, not its snapshot, so they cannot be
re-scored directly. No agent filled a custom dropdown in that run, so an old pass becomes a fail under the
new gate exactly when the job's form has a required dropdown the user can see. This script loads each
frozen job (demo/jobs.json) read-only — nothing is filled or clicked, no model call, no cost — counts those
dropdowns, and prints every logged run's old and new verdict. A job whose page shows no form is reported
as such, never guessed. docs/metrics.md is left as generated (Checkpoint I).

    python demo/count_required_dropdowns.py [--manifests storage/runs-comparison/manifests.jsonl]
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

DEFAULT_MANIFESTS = REPO / "storage" / "runs-comparison" / "manifests.jsonl"


def required_dropdowns(index: dict[str, dict[str, Any]]) -> list[str]:
    """Keys of the required custom dropdowns in a field index (hidden ones are not in the index)."""
    return [key for key, entry in index.items() if entry["kind"] == "combobox" and entry.get("required")]


def rescore(rows: list[dict[str, Any]], dropdowns: dict[str, list[str] | None]) -> list[dict[str, Any]]:
    """Each logged run with its new-gate verdict: an old pass stays a pass only on a form with no
    required dropdown. A job not measured (closed page, not in the job set) gets new_ok=None."""
    out = []
    for row in rows:
        found = dropdowns.get(row["job"])
        new_ok = None if found is None else bool(row["ok"]) and not found
        out.append({**row, "new_ok": new_ok, "required_dropdowns": found})
    return out


def _verdict(ok: bool | None) -> str:
    return "not measured" if ok is None else ("pass" if ok else "fail")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--manifests", type=Path, default=DEFAULT_MANIFESTS)
    args = parser.parse_args(argv)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from driver_common import load_jobs, mock_ats

    from jobagent.baseline.agent_a import build_field_index
    from jobagent.browser.session import BrowserSession

    print(f"measured {dt.date.today().isoformat()} — read only, no model call, no cost")
    dropdowns: dict[str, list[str] | None] = {}

    def measure(name: str, url: str, key: str) -> None:
        with BrowserSession(expected_domain=urlparse(url).hostname or "") as session:
            session.goto(url)
            session.settle()
            _, index = build_field_index(session.snapshot())
        if not any(entry["kind"] != "button" for entry in index.values()):
            dropdowns[key] = None
            print(f"{name:<11} no form on the page (closed or moved) — not measured")
            return
        dropdowns[key] = required_dropdowns(index)
        print(f"{name:<11} {len(dropdowns[key])} required dropdown(s): {'; '.join(dropdowns[key])}")

    for job in load_jobs()["jobs"]:
        measure(job["board"], job["url"], job["url"])
    with mock_ats(port=0) as url:
        measure("mock", url, "mock")  # the run log's mock URL had its own port: rows are matched by host

    if not args.manifests.is_file():
        print(f"no run log at {args.manifests} — nothing to re-score")
        return 0
    rows = [json.loads(line) for line in args.manifests.read_text(encoding="utf-8").splitlines() if line.strip()]
    rows = [{**row, "job": "mock"} if urlparse(row["job"]).hostname == "127.0.0.1" else row for row in rows]
    print("\nrun log re-scored (agent · leg · job → old → new):")
    for row in rescore(rows, dropdowns):
        board = urlparse(row["job"]).path.split("/")[1] if row["job"] != "mock" else "mock"
        print(f"  {row['agent']:<10} {row['leg']:<7} {board:<11} {_verdict(row['ok'])} → {_verdict(row['new_ok'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
