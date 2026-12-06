"""One manifest row per agent run: what ran, on which job, and how it ended.

`storage/runs/manifests.jsonl` sits beside the token meter's `tokens.jsonl`. The report joins the
two on run_id; the manifest holds what the meter cannot know (agent, job, verdict, wall time).
"""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from jobagent.llm.meter import RUNS_DIR

DEFAULT_MANIFEST_PATH = RUNS_DIR / "manifests.jsonl"
AGENTS = ("baseline_a", "baseline_b", "ours")  # AI every step · AI once per page · learn once


def manifest_path_for(meter_path: Path) -> Path:
    """The manifest lives next to the meter it was written with (tests use a temp folder)."""
    return meter_path.parent / "manifests.jsonl"


def append_manifest(
    *,
    agent: str,
    job: str,
    run_id: str,
    ok: bool,
    failed_checks: Sequence[str],
    wall_seconds: float,
    leg: str = "single",
    determinism: str | None = None,
    required: tuple[int, int] | None = None,
    path: Path = DEFAULT_MANIFEST_PATH,
) -> dict[str, Any]:
    """Append one row and return it. `leg` is "learn", "replay" or "single"; determinism only where measured.

    `required` is (filled, total) of the page's required fields where the run measured it (a replay, Task 38).
    """
    if agent not in AGENTS:
        raise ValueError(f"unknown agent {agent!r} — known: {list(AGENTS)}")
    row = {
        "run_id": run_id,
        "agent": agent,
        "leg": leg,
        "job": job,
        "ok": bool(ok),
        "failed_checks": list(failed_checks),
        "wall_seconds": float(wall_seconds),
        "determinism": determinism,
        "required_filled": None if required is None else int(required[0]),
        "required_total": None if required is None else int(required[1]),
        "timestamp": time.time(),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")
    return row


def read_manifests(path: Path = DEFAULT_MANIFEST_PATH) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
