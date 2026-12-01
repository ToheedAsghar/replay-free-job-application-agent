"""V4/V8 tests — one-retry ladder (the only AI retry) and run limits/domain check.

Rule text: specs/validation.md (V4, V8).
"""

from pathlib import Path

import pytest

from jobagent.llm.meter import Meter
from jobagent.validation.retry import (
    V8_CHECKS,
    FieldOutcome,
    RunGuard,
    RunLimitExceeded,
    RunLimits,
    run_with_one_retry,
)

TEST_PRICING = {"test-model": {"input_per_1m": 1.0, "output_per_1m": 2.0}}


# --- V4: one-retry ladder with error feedback --------------------------------------------------


def test_v4_success_on_first_attempt_never_retries() -> None:
    calls = []

    def attempt(feedback: str | None) -> str:
        calls.append(feedback)
        return "ok"

    outcome = run_with_one_retry(attempt, field="Email")
    assert outcome == FieldOutcome(ok=True, value="ok", error=None, attempts=1)
    assert calls == [None]  # no feedback on the first try


def test_v4_exactly_one_retry_carries_the_error_feedback() -> None:
    calls = []

    def attempt(feedback: str | None) -> str:
        calls.append(feedback)
        if feedback is None:
            raise ValueError("dropdown value `Maybe` not in options: Yes/No")
        assert "Maybe" in feedback and "Yes/No" in feedback  # feedback is appended to the retry
        return "recovered"

    outcome = run_with_one_retry(attempt, field="Work authorization")
    assert outcome.ok
    assert outcome.value == "recovered"
    assert outcome.attempts == 2
    assert len(calls) == 2


def test_v4_field_fail_after_the_single_retry() -> None:
    calls = []

    def attempt(feedback: str | None) -> str:
        calls.append(feedback)
        raise ValueError(f"boom attempt {len(calls)}")

    outcome = run_with_one_retry(attempt, field="Email")
    assert not outcome.ok
    assert outcome.attempts == 2  # exactly one retry — never a third
    assert outcome.error is not None and "boom attempt 2" in outcome.error
    assert len(calls) == 2


def test_v4_failure_is_logged_as_field_fail(caplog) -> None:
    import logging

    def attempt(feedback: str | None) -> str:
        raise ValueError("broken field")

    with caplog.at_level(logging.WARNING, logger="jobagent.validation.retry"):
        outcome = run_with_one_retry(attempt, field="City")
    assert not outcome.ok
    assert any("City" in record.message and "fail" in record.message.lower() for record in caplog.records)


# --- V8: run limits and domain check (exactly four checks) -------------------------------------


def make_guard(tmp_path: Path, **overrides) -> RunGuard:
    limits = RunLimits(
        max_tokens_per_run=overrides.get("max_tokens_per_run", 10_000),
        max_usd_per_run=overrides.get("max_usd_per_run", 1.0),
        max_actions_per_page=overrides.get("max_actions_per_page", 20),
        expected_domain=overrides.get("expected_domain", "boards.greenhouse.io"),
    )
    meter = Meter(path=tmp_path / "tokens.jsonl", pricing=TEST_PRICING)
    return RunGuard(run_id="run-1", meter=meter, limits=limits)


def test_v8_is_exactly_the_four_documented_checks() -> None:
    assert V8_CHECKS == ("token cap", "dollar cap", "max actions per page", "domain check")


def test_v8_token_cap_stops_the_run(tmp_path: Path) -> None:
    guard = make_guard(tmp_path, max_tokens_per_run=100)
    guard.meter.record(
        run_id="run-1", purpose="a", model="test-model", prompt_tokens=60, completion_tokens=60, latency_ms=1.0
    )
    with pytest.raises(RunLimitExceeded) as excinfo:
        guard.check_budget()
    assert excinfo.value.check == "token cap"
    assert "120" in str(excinfo.value) and "100" in str(excinfo.value)  # measured value + limit reported


def test_v8_dollar_cap_stops_the_run(tmp_path: Path) -> None:
    guard = make_guard(tmp_path, max_usd_per_run=0.001)
    # 1000 prompt + 1000 completion at $1/$2 per 1M = 0.003 > 0.001
    guard.meter.record(
        run_id="run-1", purpose="a", model="test-model", prompt_tokens=1000, completion_tokens=1000, latency_ms=1.0
    )
    with pytest.raises(RunLimitExceeded) as excinfo:
        guard.check_budget()
    assert excinfo.value.check == "dollar cap"


def test_v8_budget_ok_within_limits(tmp_path: Path) -> None:
    guard = make_guard(tmp_path, max_tokens_per_run=10_000, max_usd_per_run=1.0)
    guard.meter.record(
        run_id="run-1", purpose="a", model="test-model", prompt_tokens=10, completion_tokens=10, latency_ms=1.0
    )
    guard.check_budget()  # must not raise


def test_v8_budget_ignores_other_runs(tmp_path: Path) -> None:
    guard = make_guard(tmp_path, max_tokens_per_run=100)
    guard.meter.record(
        run_id="other-run", purpose="a", model="test-model", prompt_tokens=5000, completion_tokens=5000, latency_ms=1.0
    )
    guard.check_budget()  # another run's spend must not stop this one


def test_v8_max_actions_per_page_stops_the_run(tmp_path: Path) -> None:
    guard = make_guard(tmp_path, max_actions_per_page=3)
    for _ in range(3):
        guard.note_action()
    with pytest.raises(RunLimitExceeded) as excinfo:
        guard.note_action()  # 4th action on the same page
    assert excinfo.value.check == "max actions per page"


def test_v8_action_counter_resets_on_page_advance(tmp_path: Path) -> None:
    guard = make_guard(tmp_path, max_actions_per_page=3)
    for _ in range(3):
        guard.note_action()
    guard.reset_page_actions()  # V3 reported PAGE_ADVANCED
    for _ in range(3):
        guard.note_action()


def test_v8_domain_check_stops_run_off_the_expected_domain(tmp_path: Path) -> None:
    guard = make_guard(tmp_path)
    with pytest.raises(RunLimitExceeded) as excinfo:
        guard.check_domain("https://evil.example.com/apply")
    assert excinfo.value.check == "domain check"
    assert "evil.example.com" in str(excinfo.value)


def test_v8_domain_check_allows_expected_domain_and_subdomains(tmp_path: Path) -> None:
    guard = make_guard(tmp_path)
    guard.check_domain("https://boards.greenhouse.io/jobs/123")
    guard.check_domain("https://jobs.boards.greenhouse.io/jobs/123")  # true subdomain
    # sibling hosts are NOT the expected domain — set expected_domain="greenhouse.io" to allow them
    with pytest.raises(RunLimitExceeded):
        guard.check_domain("https://job-boards.greenhouse.io/jobs/123")


def test_v8_failure_message_names_the_check_and_measured_value(tmp_path: Path) -> None:
    guard = make_guard(tmp_path, max_actions_per_page=1)
    guard.note_action()
    with pytest.raises(RunLimitExceeded) as excinfo:
        guard.note_action()
    message = str(excinfo.value)
    assert excinfo.value.check in message
    assert "2" in str(excinfo.value.observed) and "1" in str(excinfo.value.limit)


def test_v8_stop_propagates_out_of_one_retry_without_retrying() -> None:
    """A tripped V8 limit ends the run — V4 must not swallow it or retry."""
    calls = []

    def attempt(feedback: str | None) -> str:
        calls.append(feedback)
        raise RunLimitExceeded("token cap", observed=100, limit=50)

    with pytest.raises(RunLimitExceeded) as excinfo:
        run_with_one_retry(attempt, field="Email")
    assert excinfo.value.check == "token cap"
    assert len(calls) == 1  # stopped on attempt 1 — no retry


def test_v8_domain_check_normalizes_expected_domain_case(tmp_path: Path) -> None:
    guard = make_guard(tmp_path, expected_domain="  Boards.Greenhouse.IO.  ")
    guard.check_domain("https://boards.greenhouse.io/jobs/123")


def test_v8_domain_check_fails_closed_when_expected_domain_empty(tmp_path: Path) -> None:
    guard = make_guard(tmp_path, expected_domain="")
    with pytest.raises(RunLimitExceeded) as excinfo:
        guard.check_domain("https://boards.greenhouse.io/jobs/123")
    assert excinfo.value.check == "domain check"
    with pytest.raises(RunLimitExceeded):
        guard.check_domain("javascript:alert(1)")  # no hostname at all


def test_v8_domain_check_strips_trailing_dot_from_hostname(tmp_path: Path) -> None:
    guard = make_guard(tmp_path)
    guard.check_domain("https://boards.greenhouse.io./jobs/123")  # FQDN trailing dot
