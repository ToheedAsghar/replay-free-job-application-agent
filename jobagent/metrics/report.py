"""The three-way metrics table, built only from `manifests.jsonl` and `tokens.jsonl`.

One column per agent. A "run" in the table is one job (one URL): the manifest rows of that job, learn
and replay alike, are summed under it. An agent with no rows is "not run", never zero. A job counts as
a success when its last manifest row passed the shared success gate.

    python -m jobagent.metrics.report [--md docs/metrics.md] [--csv docs/metrics.csv]
"""

from __future__ import annotations

import argparse
import csv
import io
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from jobagent.llm.meter import DEFAULT_METER_PATH
from jobagent.metrics.manifest import AGENTS, DEFAULT_MANIFEST_PATH, read_manifests

LABELS = {"baseline_a": "AI every step", "baseline_b": "AI once per page", "ours": "Ours (learn once)"}
NOT_RUN = "not run"
METRICS = [
    ("jobs", "jobs"),
    ("tokens / run", "tokens_per_run"),
    ("$ / run", "usd_per_run"),
    ("success %", "success_pct"),
    ("time / run (s)", "seconds_per_run"),
    ("LLM calls / run", "calls_per_run"),
    ("determinism", "determinism"),
]


def _meter_rows(path: Path) -> dict[str, list[dict[str, Any]]]:
    by_run: dict[str, list[dict[str, Any]]] = defaultdict(list)
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                by_run[row["run_id"]].append(row)
    return by_run


def _mean(values: list[float]) -> float:
    return sum(values) / len(values)


def _summarize(groups: dict[str, list[dict[str, Any]]], meter: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """Aggregate {job: manifest rows} into one column of numbers (None = nothing was run)."""
    if not groups:
        return {key: (0 if key == "jobs" else None) for _, key in METRICS}
    tokens, usd, seconds, calls, passed = [], [], [], [], []
    for rows in groups.values():
        run_ids = {rid for row in rows for rid in (row["run_id"],)}
        metered = [m for rid in sorted(run_ids) for m in meter.get(rid, [])]
        tokens.append(sum(m["prompt_tokens"] + m["completion_tokens"] for m in metered))
        usd.append(sum(m["cost_usd"] for m in metered))
        calls.append(len(metered))
        seconds.append(sum(row["wall_seconds"] for row in rows))
        passed.append(1.0 if rows[-1]["ok"] else 0.0)
    measured = [row["determinism"] for rows in groups.values() for row in rows if row["determinism"]]
    identical = sum(1 for value in measured if value == "IDENTICAL")
    return {
        "jobs": len(groups),
        "tokens_per_run": _mean(tokens),
        "usd_per_run": _mean(usd),
        "success_pct": 100.0 * _mean(passed),
        "seconds_per_run": _mean(seconds),
        "calls_per_run": _mean(calls),
        "determinism": f"{identical} of {len(measured)} identical" if measured else "not measured",
    }


def _by_job(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        groups[row["job"]].append(row)
    return groups


def build(*, tokens_path: Path = DEFAULT_METER_PATH, manifest_path: Path = DEFAULT_MANIFEST_PATH) -> dict[str, Any]:
    meter = _meter_rows(tokens_path)
    manifests = read_manifests(manifest_path)
    columns = [
        {
            "agent": agent,
            "label": LABELS[agent],
            **_summarize(_by_job([row for row in manifests if row["agent"] == agent]), meter),
        }
        for agent in AGENTS
    ]
    ours = [row for row in manifests if row["agent"] == "ours"]
    by_leg = {
        leg: _summarize(_by_job([row for row in ours if row["leg"] == leg]), meter)
        for leg in ("learn", "replay")
        if any(row["leg"] == leg for row in ours)
    }
    return {"columns": columns, "ours_by_leg": by_leg}


def _cell(key: str, value: Any) -> str:
    if value is None or (key == "jobs" and value == 0):
        return NOT_RUN  # no rows is "not run", never a zero
    if key in ("jobs", "tokens_per_run"):
        return f"{value:.0f}"
    if key == "usd_per_run":
        return f"{value:.6f}"
    if key in ("success_pct", "seconds_per_run", "calls_per_run"):
        return f"{value:.1f}"
    return str(value)


def _table(columns: list[dict[str, Any]]) -> list[list[str]]:
    header = ["metric", *(col["label"] for col in columns)]
    return [header, *([name, *(_cell(key, col[key]) for col in columns)] for name, key in METRICS)]


def to_csv(data: dict[str, Any]) -> str:
    out = io.StringIO()
    csv.writer(out, lineterminator="\n").writerows(_table(data["columns"]))
    return out.getvalue()


def to_markdown(data: dict[str, Any]) -> str:
    rows = _table(data["columns"])
    lines = ["| Metric | " + " | ".join(rows[0][1:]) + " |", "|---|" + "---|" * (len(rows[0]) - 1)]
    lines += ["| " + " | ".join(row) + " |" for row in rows[1:]]
    if data["ours_by_leg"]:
        lines += ["", "Ours, by leg (learn = the first, paid run of a job; replay = every later run):", ""]
        legs = list(data["ours_by_leg"].items())
        lines += ["| Metric | " + " | ".join(name for name, _ in legs) + " |", "|---|" + "---|" * len(legs)]
        for name, key in METRICS:
            lines.append("| " + name + " | " + " | ".join(_cell(key, summary[key]) for _, summary in legs) + " |")
    return "\n".join(lines) + "\n"


# ── Task 38: transfer (a playbook learned on one company's form, replayed on another's) ──

TOKEN_TARGET_PCT = 95.0  # ≥95% fewer tokens than Job 1 per passing transfer (docs/plan.md)


def build_transfer(
    *, tokens_path: Path = DEFAULT_METER_PATH, manifest_path: Path = DEFAULT_MANIFEST_PATH
) -> dict[str, Any]:
    """The transfer table, from one scenario-6 run folder only.

    Job 1 is the job of the first passing `ours` learn row; its learn tokens are the reference. Every other
    job's first `ours` replay row is its transfer (the first attempt), the second its same-state replay.
    Baseline A is that job's last `baseline_a` row. Something not run is None, never zero.
    """
    meter = _meter_rows(tokens_path)
    manifests = read_manifests(manifest_path)
    ours = [row for row in manifests if row["agent"] == "ours"]
    learn = next((row for row in ours if row["leg"] == "learn" and row["ok"]), None)
    if learn is None:
        return {"job1": None, "rows": [], "success": {"transfer": 0, "baseline_a": 0, "jobs": 0}}

    def metered(run_id: str) -> list[dict[str, Any]]:
        return meter.get(run_id, [])

    def tokens(run_id: str) -> int:
        return sum(m["prompt_tokens"] + m["completion_tokens"] for m in metered(run_id))

    job1 = {"job": learn["job"], "tokens": tokens(learn["run_id"])}
    replays: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in ours:
        if row["leg"] == "replay" and row["job"] != job1["job"]:
            replays[row["job"]].append(row)
    baseline = {row["job"]: row for row in manifests if row["agent"] == "baseline_a"}
    rows = []
    for job, attempts in replays.items():
        first = attempts[0]
        used = metered(first["run_id"])
        spent = tokens(first["run_id"])
        savings = None if job1["tokens"] == 0 else 100.0 * (1 - spent / job1["tokens"])
        same = attempts[1] if len(attempts) > 1 else None
        base = baseline.get(job)
        required = first.get("required_total")
        rows.append(
            {
                "job": job,
                "ok": first["ok"],
                "failed_checks": first["failed_checks"],
                "tokens": spent,
                "calls": len(used),
                "new_question_calls": sum(1 for m in used if m["purpose"] == "new-question"),
                "repair_calls": sum(1 for m in used if m["purpose"] == "repair"),
                "usd": sum(m["cost_usd"] for m in used),
                "seconds": first["wall_seconds"],
                "required": None if required is None else (first["required_filled"], required),
                "savings_pct": savings,
                # scored only for a passing transfer, and only when Job 1 gives a reference
                "meets_95": None if (savings is None or not first["ok"]) else savings >= TOKEN_TARGET_PCT,
                "same_state": None
                if same is None
                else {"ok": same["ok"], "tokens": tokens(same["run_id"]), "calls": len(metered(same["run_id"]))},
                "baseline_a": None if base is None else {"ok": base["ok"], "tokens": tokens(base["run_id"])},
            }
        )
    success = {
        "transfer": sum(1 for row in rows if row["ok"]),
        "baseline_a": sum(1 for row in rows if row["baseline_a"] and row["baseline_a"]["ok"]),
        "jobs": len(rows),
    }
    return {"job1": job1, "rows": rows, "success": success}


def _gate(ok: bool) -> str:
    return "pass" if ok else "FAIL"


def transfer_markdown(data: dict[str, Any]) -> str:
    """The transfer table; every job is shown, failures included, and every missed target is flagged."""
    if data["job1"] is None:
        return "No transfer: no job was learned (no passing learn row).\n"
    job1 = data["job1"]
    lines = [
        f"Job 1 (learned): {job1['job']} — {job1['tokens']} tokens. Jobs 2–5: one first attempt each, replaying "
        "Job 1's playbook (no learn fallback).",
        "",
        "| Job | Gate | Required filled | Tokens | Calls (new-question / repair) | $ | Time (s) "
        "| Fewer tokens than Job 1 | Same-state replay | Baseline A | Failed checks |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in data["rows"]:
        required = NOT_RUN if row["required"] is None else f"{row['required'][0]} of {row['required'][1]}"
        savings = "undefined (Job 1 used 0 tokens)" if row["savings_pct"] is None else f"{row['savings_pct']:.1f}%"
        same = row["same_state"]
        same_cell = NOT_RUN if same is None else f"{_gate(same['ok'])}, {same['calls']} calls, {same['tokens']} tokens"
        base = row["baseline_a"]
        base_cell = NOT_RUN if base is None else f"{_gate(base['ok'])}, {base['tokens']} tokens"
        lines.append(
            f"| {row['job']} | {_gate(row['ok'])} | {required} | {row['tokens']} | {row['calls']} "
            f"({row['new_question_calls']} / {row['repair_calls']}) | {row['usd']:.6f} | {row['seconds']:.1f} "
            f"| {savings} | {same_cell} | {base_cell} | {'; '.join(row['failed_checks']) or '—'} |"
        )
    lines += ["", "Targets:"]
    passing = [row for row in data["rows"] if row["ok"]]
    misses = [row for row in passing if row["meets_95"] is False]
    unscored = [row for row in passing if row["meets_95"] is None]
    if misses:
        for row in misses:
            lines.append(f"- MISSED: ≥95% fewer tokens than Job 1 on {row['job']} ({row['savings_pct']:.1f}%)")
    elif not passing:
        lines.append("- MISSED: ≥95% fewer tokens than Job 1 — no transfer passed, so none could meet it")
    elif unscored:
        lines.append("- ≥95% fewer tokens than Job 1: undefined (Job 1 used 0 tokens)")
    else:
        lines.append(f"- ≥95% fewer tokens than Job 1 per passing transfer: MET ({len(passing)} of {len(passing)})")
    success = data["success"]
    verdict = "MET" if success["transfer"] >= success["baseline_a"] else "MISSED"
    lines.append(
        f"- transfer success {success['transfer']} of {success['jobs']}, "
        f"Baseline A {success['baseline_a']} of {success['jobs']}: {verdict}"
    )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render the three-way metrics table from the run files")
    parser.add_argument("--tokens", type=Path, default=DEFAULT_METER_PATH)
    parser.add_argument("--manifests", type=Path, default=DEFAULT_MANIFEST_PATH)
    parser.add_argument("--md", type=Path, default=None, help="write the Markdown table here")
    parser.add_argument("--csv", type=Path, default=None, help="write the CSV here")
    args = parser.parse_args(argv)
    data = build(tokens_path=args.tokens, manifest_path=args.manifests)
    markdown = to_markdown(data)
    print(markdown)
    if args.md:
        args.md.write_text(markdown, encoding="utf-8")
    if args.csv:
        args.csv.write_text(to_csv(data), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
