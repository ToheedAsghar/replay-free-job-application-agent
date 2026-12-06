"""Token meter: one JSONL row per LLM call (run_id, purpose, model, tokens, $, latency).

Every agent — Baseline A, Baseline B, learn-once, repair — records through this meter
so token and cost numbers are comparable. Rows land in storage/runs/tokens.jsonl (gitignored).
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from jobagent.config import REPO_ROOT, load_pricing

# JOBAGENT_RUNS_DIR moves the run logs (tokens.jsonl, manifests.jsonl) so a comparison run keeps its own clean set
RUNS_DIR = Path(os.environ.get("JOBAGENT_RUNS_DIR") or REPO_ROOT / "storage" / "runs")
DEFAULT_METER_PATH = RUNS_DIR / "tokens.jsonl"


class Meter:
    """Appends one JSONL row per LLM call and can total a run's usage."""

    def __init__(self, path: Path = DEFAULT_METER_PATH, pricing: dict | None = None) -> None:
        self.path = path
        self.pricing = pricing if pricing is not None else load_pricing()

    def cost_usd(self, model: str, prompt_tokens: int, completion_tokens: int) -> float:
        """Compute $ cost of one call from published prices (tokens × $/1M)."""
        if model not in self.pricing:
            raise ValueError(f"model {model!r} not found in pricing.json — known models: {sorted(self.pricing)}")
        rates = self.pricing[model]
        return (prompt_tokens / 1_000_000) * rates["input_per_1m"] + (completion_tokens / 1_000_000) * rates[
            "output_per_1m"
        ]

    def record(
        self,
        *,
        run_id: str,
        purpose: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        latency_ms: float,
        error: str | None = None,
    ) -> dict:
        """Append one metered row to the JSONL log and return it."""
        row = {
            "run_id": run_id,
            "purpose": purpose,
            "model": model,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "cost_usd": self.cost_usd(model, prompt_tokens, completion_tokens),
            "latency_ms": latency_ms,
            "timestamp": time.time(),
            "error": error,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
        return row

    def totals(self, run_id: str) -> dict:
        """Sum calls, tokens, and cost for one run (empty run → zeros)."""
        totals = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "cost_usd": 0.0}
        if not self.path.exists():
            return totals
        with self.path.open(encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                row = json.loads(line)
                if row["run_id"] != run_id:
                    continue
                totals["calls"] += 1
                totals["prompt_tokens"] += row["prompt_tokens"]
                totals["completion_tokens"] += row["completion_tokens"]
                totals["cost_usd"] += row["cost_usd"]
        return totals
