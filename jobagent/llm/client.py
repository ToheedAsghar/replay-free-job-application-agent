"""LLM wrapper (OpenAI, or Gemini via its OpenAI-compatible endpoint) shared by ALL agents — every call is metered.

Unit tests inject a fake `sdk`; real runs resolve the provider's key lazily via config.get_api_key().
"""

from __future__ import annotations

import time
from typing import Any

from jobagent.config import get_api_key, provider_base_url
from jobagent.llm.meter import Meter


class LLMClient:
    """Thin wrapper around chat.completions.create that meters every call, success or failure."""

    def __init__(self, meter: Meter | None = None, *, run_id: str = "", sdk: Any | None = None) -> None:
        self.meter = meter if meter is not None else Meter()
        self.run_id = run_id
        self._sdk = sdk

    def _sdk_client(self) -> Any:
        if self._sdk is None:
            from openai import OpenAI

            self._sdk = OpenAI(api_key=get_api_key(), base_url=provider_base_url())
        return self._sdk

    def complete(self, *, purpose: str, model: str, messages: list, **kwargs: Any) -> str:
        """Run one chat completion, record it in the meter (including failures), return the text.

        Validates before spending: unknown-price models and streaming are rejected
        up front so no un-metered API call can happen and SDK exceptions are never masked.
        """
        if model not in self.meter.pricing:
            raise ValueError(f"model {model!r} not found in pricing.json — known models: {sorted(self.meter.pricing)}")
        if kwargs.get("stream"):
            raise ValueError("streaming is not supported by LLMClient.complete — it cannot be metered reliably")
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
        usage = getattr(response, "usage", None)
        prompt_tokens = usage.prompt_tokens if usage is not None else 0
        completion_tokens = usage.completion_tokens if usage is not None else 0
        self.meter.record(
            run_id=self.run_id,
            purpose=purpose,
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            latency_ms=latency_ms,
        )
        content = response.choices[0].message.content
        return content if content is not None else ""
