"""V4 — the one-retry ladder (the ONLY AI retry) and V8 — run limits + domain check.

Rule text: specs/validation.md (V4, V8).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeVar
from urllib.parse import urlparse

from jobagent.llm.meter import Meter

logger = logging.getLogger(__name__)

T = TypeVar("T")

V8_CHECKS = ("token cap", "dollar cap", "max actions per page", "domain check")


@dataclass(frozen=True)
class FieldOutcome:
    ok: bool
    value: Any | None
    error: str | None
    attempts: int


def run_with_one_retry(attempt: Callable[[str | None], T], *, field: str) -> FieldOutcome:
    """V4: one attempt, then exactly one retry carrying the error feedback; then field-fail.

    A tripped V8 limit (`RunLimitExceeded`) is a run stop, not a field error — it
    propagates immediately and is never retried.
    """
    try:
        value = attempt(None)
        return FieldOutcome(ok=True, value=value, error=None, attempts=1)
    except RunLimitExceeded:
        raise
    except Exception as first_error:
        feedback = str(first_error)
    try:
        value = attempt(feedback)
        return FieldOutcome(ok=True, value=value, error=None, attempts=2)
    except RunLimitExceeded:
        raise
    except Exception as second_error:
        logger.warning("field failed after one retry: %s — %s", field, second_error)
        return FieldOutcome(ok=False, value=None, error=str(second_error), attempts=2)


@dataclass(frozen=True)
class RunLimits:
    max_tokens_per_run: int
    max_usd_per_run: float
    max_actions_per_page: int
    expected_domain: str


class RunLimitExceeded(Exception):
    """A V8 check tripped: the run stops and reports which check and the measured value."""

    def __init__(self, check: str, *, observed: Any, limit: Any) -> None:
        super().__init__(f"{check}: observed {observed}, limit {limit} — run stopped")
        self.check = check
        self.observed = observed
        self.limit = limit


class RunGuard:
    """Enforces exactly the four V8 checks against the meter, page action count, and current URL."""

    def __init__(self, *, run_id: str, meter: Meter, limits: RunLimits) -> None:
        self.run_id = run_id
        self.meter = meter
        self.limits = limits
        self._page_actions = 0

    def check_budget(self) -> None:
        """V8 checks 1–2: token cap and dollar cap from this run's metered totals."""
        totals = self.meter.totals(self.run_id)
        tokens = totals["prompt_tokens"] + totals["completion_tokens"]
        if tokens > self.limits.max_tokens_per_run:
            raise RunLimitExceeded("token cap", observed=tokens, limit=self.limits.max_tokens_per_run)
        if totals["cost_usd"] > self.limits.max_usd_per_run:
            raise RunLimitExceeded("dollar cap", observed=totals["cost_usd"], limit=self.limits.max_usd_per_run)

    def note_action(self) -> None:
        """V8 check 3: count actions on the current page; exceeding the cap stops the run."""
        self._page_actions += 1
        if self._page_actions > self.limits.max_actions_per_page:
            raise RunLimitExceeded(
                "max actions per page",
                observed=self._page_actions,
                limit=self.limits.max_actions_per_page,
            )

    def reset_page_actions(self) -> None:
        """Called when V3 reports PAGE_ADVANCED — the per-page counter starts over."""
        self._page_actions = 0

    def check_domain(self, url: str) -> None:
        """V8 check 4: stop the run if the browser left the expected ATS domain."""
        assert_on_domain(url, self.limits.expected_domain)


def assert_on_domain(url: str, expected_domain: str) -> None:
    """V8 domain check as a pure function — shared by RunGuard and BrowserSession.

    Both sides are normalized (case, whitespace, trailing dot); an empty
    expected_domain fails closed — no URL passes an unconfigured check.
    """
    hostname = (urlparse(url).hostname or "").lower().rstrip(".")
    expected = (expected_domain or "").strip().lower().rstrip(".")
    if not expected:
        raise RunLimitExceeded("domain check", observed=hostname or url, limit="(unset — fail closed)")
    on_domain = hostname == expected or hostname.endswith("." + expected)
    if not on_domain:
        raise RunLimitExceeded("domain check", observed=hostname or url, limit=expected)
