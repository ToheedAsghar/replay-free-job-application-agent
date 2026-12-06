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
        run_ids = {rid for row in rows for rid in (row["run_id"], *row["extra_run_ids"])}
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
