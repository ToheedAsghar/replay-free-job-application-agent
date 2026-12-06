"""Tests for jobagent.llm.client — the shared OpenAI SDK wrapper, always metered."""

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from jobagent import config
from jobagent.llm.client import LLMClient
from jobagent.llm.meter import Meter

TEST_PRICING = {"gpt-4o-mini": {"input_per_1m": 0.15, "output_per_1m": 0.60}}


def make_client(tmp_path: Path) -> tuple[LLMClient, MagicMock]:
    sdk = MagicMock()
    sdk.chat.completions.create.return_value = MagicMock(
        usage=MagicMock(prompt_tokens=1_000, completion_tokens=500),
        choices=[MagicMock(message=MagicMock(content='{"action": "fill"}'))],
    )
    meter = Meter(path=tmp_path / "tokens.jsonl", pricing=TEST_PRICING)
    client = LLMClient(meter=meter, run_id="run-42", sdk=sdk)
    return client, sdk


def test_complete_returns_content_and_records_metered_row(tmp_path: Path) -> None:
    client, sdk = make_client(tmp_path)
    result = client.complete(
        purpose="step-decision",
        model="gpt-4o-mini",
        messages=[{"role": "user", "content": "next?"}],
    )
    assert result == '{"action": "fill"}'
    sdk.chat.completions.create.assert_called_once()

    rows = [json.loads(line) for line in (tmp_path / "tokens.jsonl").read_text().splitlines()]
    assert len(rows) == 1
    row = rows[0]
    assert row["run_id"] == "run-42"
    assert row["purpose"] == "step-decision"
    assert row["model"] == "gpt-4o-mini"
    assert row["prompt_tokens"] == 1_000
    assert row["completion_tokens"] == 500
    assert row["error"] is None
    assert row["cost_usd"] > 0


def test_complete_failure_records_error_row_and_raises(tmp_path: Path) -> None:
    client, sdk = make_client(tmp_path)
    sdk.chat.completions.create.side_effect = RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        client.complete(purpose="repair", model="gpt-4o-mini", messages=[])

    rows = [json.loads(line) for line in (tmp_path / "tokens.jsonl").read_text().splitlines()]
    assert len(rows) == 1
    assert rows[0]["error"] == "RuntimeError"
    assert rows[0]["purpose"] == "repair"


def test_construction_without_api_key_is_lazy(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(config, "ENV_PATH", tmp_path / ".env")
    meter = Meter(path=tmp_path / "tokens.jsonl", pricing=TEST_PRICING)
    client = LLMClient(meter=meter, run_id="run-1")  # no sdk injected — must not touch the key
    assert client is not None
    assert client._sdk is None


def test_unpriced_model_rejected_before_any_sdk_call(tmp_path: Path) -> None:
    client, sdk = make_client(tmp_path)
    with pytest.raises(ValueError, match="mystery-model"):
        client.complete(purpose="step-decision", model="mystery-model", messages=[])
    sdk.chat.completions.create.assert_not_called()
    assert not (tmp_path / "tokens.jsonl").exists()  # nothing spent, nothing to meter


def test_streaming_rejected_before_any_sdk_call(tmp_path: Path) -> None:
    client, sdk = make_client(tmp_path)
    with pytest.raises(ValueError, match="stream"):
        client.complete(purpose="step-decision", model="gpt-4o-mini", messages=[], stream=True)
    sdk.chat.completions.create.assert_not_called()


def test_null_usage_is_metered_as_zero_tokens(tmp_path: Path) -> None:
    client, sdk = make_client(tmp_path)
    sdk.chat.completions.create.return_value = MagicMock(
        usage=None,
        choices=[MagicMock(message=MagicMock(content="ok"))],
    )
    result = client.complete(purpose="step-decision", model="gpt-4o-mini", messages=[])
    assert result == "ok"
    row = json.loads((tmp_path / "tokens.jsonl").read_text().splitlines()[0])
    assert row["prompt_tokens"] == 0
    assert row["completion_tokens"] == 0
    assert row["error"] is None


def test_model_messages_and_kwargs_are_forwarded(tmp_path: Path) -> None:
    client, sdk = make_client(tmp_path)
    messages = [{"role": "user", "content": "next?"}]
    client.complete(
        purpose="step-decision",
        model="gpt-4o-mini",
        messages=messages,
        temperature=0,
        response_format={"type": "json_object"},
    )
    sdk.chat.completions.create.assert_called_once_with(
        model="gpt-4o-mini",
        messages=messages,
        temperature=0,
        response_format={"type": "json_object"},
    )


def test_none_content_returns_empty_string(tmp_path: Path) -> None:
    client, sdk = make_client(tmp_path)
    sdk.chat.completions.create.return_value = MagicMock(
        usage=MagicMock(prompt_tokens=10, completion_tokens=0),
        choices=[MagicMock(message=MagicMock(content=None))],
    )
    assert client.complete(purpose="step-decision", model="gpt-4o-mini", messages=[]) == ""


def test_sdk_built_with_the_providers_key_and_base_url(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Gemini goes through the OpenAI SDK pointed at Google's compatible endpoint (no network call here)."""
    monkeypatch.setattr(config, "ENV_PATH", tmp_path / ".env")
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "g-key")
    sdk = LLMClient(meter=Meter(path=tmp_path / "t.jsonl", pricing=TEST_PRICING))._sdk_client()
    assert sdk.api_key == "g-key"
    assert "generativelanguage.googleapis.com" in str(sdk.base_url)
