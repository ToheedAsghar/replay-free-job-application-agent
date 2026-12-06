"""Scenario 4 — broken flow: learn once, break the page, heal it, replay for free.

docs/plan.md demo 4 / tasks/plan.md Task 14. The driver serves the intact copy of a
real Greenhouse form (broken_page/original.html) and runs:

  1. LEARN   — Baseline A, fill-only, metered; gate must report ok=True; the playbook
               file name is the ats_family pinned on every replay below.
  2. SOFT    — soft.html (ids/names renamed): replay must add 0 meter rows, pass
               result.ok on both attempts, and log a rung-(b) heal.
  3. HARD    — hard.html (labels suffixed too): replay adds exactly 1 `repair` row (the
               one call that maps the duplicate-label resume upload), 0 `new-question` rows,
               and re-keys the playbook ('Attach' → 'Attach (v2)').
  4-5. REPLAY — two further replays on the healed playbook: 0 rows each, the resume upload
               is in the action log, and IDENTICAL action logs.

`--family` is passed on the soft AND the hard replay (and the rest): the break changes
the page's own fingerprint, so routing is pinned to the learned key. Every AC is
self-asserted; any violation exits non-zero. Only measured numbers are printed.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
BROKEN = REPO / "broken_page"
METER_PATH = Path(os.environ.get("JOBAGENT_RUNS_DIR") or REPO / "storage" / "runs") / "tokens.jsonl"
PY = sys.executable
ROLE_ARGS = ["--role", "Engineer", "--company", "Acme"]
# the demo runs on the test fixture, never on the user's ~/.jobagent folder
PROFILE_ARGS = ["--profile", str(REPO / "test_data" / "profile.json")]


class DemoFailure(AssertionError):
    """An acceptance criterion did not hold — the driver exits non-zero."""


def check(condition: bool, message: str) -> None:
    if not condition:
        raise DemoFailure(message)
    print(f"  OK   {message}")


def load_serve_module() -> Any:
    spec = importlib.util.spec_from_file_location("broken_serve", BROKEN / "serve.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def meter_rows() -> list[dict[str, Any]]:
    if not METER_PATH.exists():
        return []
    lines = METER_PATH.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def run_cli(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run([PY, *args], cwd=REPO, capture_output=True, text=True, check=False)


def leg_meter(rows_before: int) -> dict[str, Any]:
    """Meter rows this leg appended (the file is append-only, one leg at a time)."""
    new = meter_rows()[rows_before:]
    return {
        "rows": len(new),
        "purposes": dict(Counter(row["purpose"] for row in new)),
        "tokens": sum(row["prompt_tokens"] + row["completion_tokens"] for row in new),
        "cost": sum(row["cost_usd"] for row in new),
    }


LEGS: list[tuple[str, dict[str, Any]]] = []


def report(label: str, meter: dict[str, Any]) -> None:
    LEGS.append((label, meter))
    purposes = ", ".join(f"{name}={count}" for name, count in sorted(meter["purposes"].items())) or "none"
    print(f"  meter: {meter['rows']} row(s) [{purposes}] · {meter['tokens']} tokens · ${meter['cost']:.6f}  ({label})")


ACTION_LINE = re.compile(r"^  .+: \w+=.* \[(?:playbook|template|matcher)\]$", re.MULTILINE)


def parse_replay(stdout: str) -> dict[str, Any]:
    return {
        "oks": re.findall(r"^  ok: (True|False)$", stdout, re.MULTILINE),
        "determinism": (re.search(r"REPLAY DETERMINISM: (\w+)", stdout) or [None, None])[1],
        "actions": ACTION_LINE.findall(stdout),
    }


def resume_uploaded(actions: list[str], field: str) -> bool:
    return any(line.startswith(f"  {field}: upload_file=") for line in actions)


def replay(url: str, store: Path, family: str, label: str) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
    """One runner invocation (2 attempts), pinned to the learned family."""
    rows_before = len(meter_rows())
    args = ["-m", "jobagent.replay", url, "--store-root", str(store), "--family", family]
    proc = run_cli([*args, *ROLE_ARGS, *PROFILE_ARGS])
    parsed = parse_replay(proc.stdout)
    meter = leg_meter(rows_before)
    print(f"-- {label}: exit {proc.returncode}, ok={parsed['oks']}, determinism={parsed['determinism']}")
    report(label, meter)
    return proc, {**parsed, "meter": meter}


def main() -> int:
    serve_mod = load_serve_module()
    store = Path(tempfile.mkdtemp(prefix="scenario4-", dir=REPO / "storage"))
    print(f"store: {store}")

    with serve_mod.serve(BROKEN) as base:
        intact = f"{base}/original.html"
        soft = f"{base}/soft.html"
        hard = f"{base}/hard.html"

        # ── 1. LEARN (fill-only, metered; never --mock on a URL we are learning) ──
        print("\n== 1. LEARN (Baseline A, fill-only, intact copy)")
        rows_before = len(meter_rows())
        learn = run_cli(
            [
                "-m",
                "jobagent.baseline.agent_a",
                intact,
                "--record",
                "--run-id",
                "scenario4-learn",
                "--store-root",
                str(store),
                *PROFILE_ARGS,
            ]
        )
        check(learn.returncode == 0, "learn leg exits 0")
        check("success gate: ok=True" in learn.stdout, "learn gate reports ok=True (fill-only semantics)")
        saved = re.search(r"playbook saved: (.+)", learn.stdout)
        check(saved is not None, "learned playbook was saved")
        family = Path(saved.group(1).strip()).stem  # the file name IS the ats_family to pin
        report("learn", leg_meter(rows_before))
        print(f"  pinned ats_family: {family}")

        # ── 2. SOFT break — rung (b) heals for free ──
        print("\n== 2. SOFT break (ids/names renamed, labels intact)")
        soft_proc, soft_run = replay(soft, store, family, "soft replay")
        check(soft_proc.returncode == 0, "soft replay exits 0")
        check(soft_run["oks"] == ["True", "True"], "soft replay result.ok on both attempts")
        check(soft_run["meter"]["rows"] == 0, "soft replay adds 0 new meter rows")
        check(
            "heal: re-located" in soft_proc.stderr,
            "soft replay logs a rung-(b) heal (heal: re-located …)",
        )

        # ── 3. HARD break — one repair row, playbook re-keyed ──
        print("\n== 3. HARD break (labels suffixed too → learned keys drift)")
        playbook_path = store / "playbooks" / f"{family}.json"
        before_fields = [s["field"] for s in json.loads(playbook_path.read_text(encoding="utf-8"))["steps"]]
        hard_proc, hard_run = replay(hard, store, family, "hard replay")
        # The invocation may legitimately end non-zero: attempt 1's single repair call can miss a
        # field, the runner reports it honestly, and attempt 2 finishes the heal on the patched
        # playbook. So the healing criterion is the LAST attempt ok plus the re-key, not exit 0.
        check(
            hard_run["oks"] and hard_run["oks"][-1] == "True",
            f"hard replay healed by its last attempt (per-attempt ok={hard_run['oks']}, exit {hard_proc.returncode})",
        )
        purposes = hard_run["meter"]["purposes"]
        repairs = purposes.get("repair", 0)
        check(repairs == 1, f"hard replay adds exactly 1 `repair` row (measured: {repairs})")
        check(purposes.get("new-question", 0) == 0, "hard replay adds 0 `new-question` rows")
        after_fields = [s["field"] for s in json.loads(playbook_path.read_text(encoding="utf-8"))["steps"]]
        check(
            "First Name" in before_fields and "First Name" not in after_fields and "First Name (v2)" in after_fields,
            "playbook re-keyed: 'First Name' → 'First Name (v2)'",
        )
        check(
            "Attach" in before_fields and "Attach" not in after_fields and "Attach (v2)" in after_fields,
            "playbook re-keyed: 'Attach' → 'Attach (v2)' (resume upload)",
        )

        # ── 4-5. two further replays on the healed playbook ──
        print("\n== 4-5. REPLAY x2 on the healed playbook")
        _, rerun_a = replay(hard, store, family, "replay 4")
        _, rerun_b = replay(hard, store, family, "replay 5")
        for label, run_data in (("replay 4", rerun_a), ("replay 5", rerun_b)):
            check(run_data["meter"]["rows"] == 0, f"{label} adds 0 new meter rows")
            check(run_data["oks"] == ["True", "True"], f"{label} result.ok on both attempts")
            check(
                resume_uploaded(run_data["actions"], "Attach (v2)"),
                f"{label} uploads the resume into 'Attach (v2)'",
            )
        check(
            rerun_a["determinism"] == "IDENTICAL" and rerun_b["determinism"] == "IDENTICAL",
            "both replays report REPLAY DETERMINISM: IDENTICAL",
        )
        check(
            rerun_a["actions"] == rerun_b["actions"] and len(rerun_a["actions"]) > 0,
            f"action logs of replay 4 and replay 5 are IDENTICAL ({len(rerun_a['actions'])} actions)",
        )

    # ── measured totals (the numbers that feed PHASES.md) ──
    print("\n== MEASURED per leg (from storage/runs/tokens.jsonl)")
    for label, meter in LEGS:
        purposes = ", ".join(f"{name}={count}" for name, count in sorted(meter["purposes"].items())) or "none"
        print(f"  {label:<13} rows={meter['rows']:<3} [{purposes}] tokens={meter['tokens']} cost=${meter['cost']:.6f}")
    demo_rows = sum(meter["rows"] for _, meter in LEGS)
    demo_tokens = sum(meter["tokens"] for _, meter in LEGS)
    demo_cost = sum(meter["cost"] for _, meter in LEGS)
    print(f"  {'TOTAL':<13} rows={demo_rows:<3} tokens={demo_tokens} cost=${demo_cost:.6f}")
    print(f"  replay actions per run: {len(rerun_a['actions'])}")
    print("ALL SCENARIO 4 CHECKS PASSED")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except DemoFailure as exc:
        print(f"SCENARIO 4 FAILED: {exc}")
        raise SystemExit(1) from exc
