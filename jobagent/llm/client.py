"""OpenAI SDK wrapper shared by ALL agents — every call is recorded by the meter.

Unit tests inject a fake `sdk`; real runs resolve OPENAI_API_KEY lazily via config.get_api_key().
"""

from __future__ import annotations

import time

from jobagent.config import get_api_key
from jobagent.llm.meter import Meter


class LLMClient:
    """Thin wrapper around chat.completions.create that meters every call, success or failure."""

    def __init__(self, meter: Meter | None = None, *, run_id: str = "", sdk=None) -> None:
        self.meter = meter if meter is not None else Meter()
        self.run_id = run_id
        self._sdk = sdk

    def _sdk_client(self):
        if self._sdk is None:
            from openai import OpenAI

            self._sdk = OpenAI(api_key=get_api_key())
        return self._sdk

    def complete(self, *, purpose: str, model: str, messages: list, **kwargs) -> str:
        """Run one chat completion, record it in the meter (including failures), return the text."""
        started = time.perf_counter()
        try:
            response = self._sdk_client().chat.completions.create(model=model, messages=messages, **kwargs)
        except Exception as exc:
            latency_ms = (time.perf_counter() - started) * 1000
            self.meter.record(
                run_id=self.run_id,
                purpose=purpose,
                model=model,
                prompt_tokens=0,
                completion_tokens=0,
                latency_ms=latency_ms,
                error=type(exc).__name__,
            )
            raise
        latency_ms = (time.perf_counter() - started) * 1000
        usage = response.usage
        self.meter.record(
            run_id=self.run_id,
            purpose=purpose,
            model=model,
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            latency_ms=latency_ms,
        )
        content = response.choices[0].message.content
        return content if content is not None else ""
