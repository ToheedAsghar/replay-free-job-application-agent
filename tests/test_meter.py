"""Tests for jobagent.llm.meter — one JSONL row per LLM call, cost math from pricing.json."""

import json
from pathlib import Path

import pytest

from jobagent.llm.meter import Meter

TEST_PRICING = {
    "test-model": {"input_per_1m": 1.0, "output_per_1m": 2.0},
}


def make_meter(tmp_path: Path, pricing: dict | None = None) -> Meter:
    return Meter(path=tmp_path / "tokens.jsonl", pricing=pricing if pricing is not None else TEST_PRICING)


def test_cost_math_is_exact() -> None:
    meter = Meter(path=Path("/unused/tokens.jsonl"), pricing=TEST_PRICING)
    # 1M input at $1/1M + 0.5M output at $2/1M = 1.0 + 1.0 = 2.0
    assert meter.cost_usd("test-model", prompt_tokens=1_000_000, completion_tokens=500_000) == pytest.approx(2.0)
    # small call: 1000 input + 500 output = 0.001 + 0.001 = 0.002
    assert meter.cost_usd("test-model", prompt_tokens=1_000, completion_tokens=500) == pytest.approx(0.002)


def test_cost_unknown_model_raises_clear_error() -> None:
    meter = Meter(path=Path("/unused/tokens.jsonl"), pricing=TEST_PRICING)
    with pytest.raises(ValueError) as excinfo:
        meter.cost_usd("mystery-model", prompt_tokens=10, completion_tokens=10)
    assert "mystery-model" in str(excinfo.value)


def test_record_appends_one_complete_jsonl_row(tmp_path: Path) -> None:
    meter = make_meter(tmp_path)
    row = meter.record(
        run_id="run-1",
        purpose="step-decision",
        model="test-model",
        prompt_tokens=1_000,
        completion_tokens=500,
        latency_ms=12.5,
    )
    lines = (tmp_path / "tokens.jsonl").read_text().splitlines()
    assert len(lines) == 1
    stored = json.loads(lines[0])
    assert stored == row
    for field in (
        "run_id",
        "purpose",
        "model",
        "prompt_tokens",
        "completion_tokens",
        "cost_usd",
        "latency_ms",
        "timestamp",
        "error",
    ):
        assert field in stored, f"row must carry {field}"
    assert stored["error"] is None
    assert stored["cost_usd"] == pytest.approx(0.002)


def test_record_failure_row_carries_error_marker(tmp_path: Path) -> None:
    meter = make_meter(tmp_path)
    row = meter.record(
        run_id="run-1",
        purpose="repair",
        model="test-model",
        prompt_tokens=0,
        completion_tokens=0,
        latency_ms=3.0,
        error="RateLimitError",
    )
    assert row["error"] == "RateLimitError"
    stored = json.loads((tmp_path / "tokens.jsonl").read_text().splitlines()[0])
    assert stored["error"] == "RateLimitError"


def test_totals_sum_only_the_requested_run(tmp_path: Path) -> None:
    meter = make_meter(tmp_path)
    meter.record(
        run_id="run-1", purpose="a", model="test-model", prompt_tokens=100, completion_tokens=50, latency_ms=1.0
    )
    meter.record(
        run_id="run-1", purpose="b", model="test-model", prompt_tokens=200, completion_tokens=50, latency_ms=2.0
    )
    meter.record(
        run_id="run-2", purpose="c", model="test-model", prompt_tokens=999, completion_tokens=999, latency_ms=3.0
    )

    totals = meter.totals("run-1")
    assert totals["calls"] == 2
    assert totals["prompt_tokens"] == 300
    assert totals["completion_tokens"] == 100
    assert totals["cost_usd"] == pytest.approx(meter.cost_usd("test-model", 300, 100))


def test_totals_empty_run_returns_zeros(tmp_path: Path) -> None:
    meter = make_meter(tmp_path)
    totals = meter.totals("no-such-run")
    assert totals == {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "cost_usd": 0.0}
