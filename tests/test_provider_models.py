"""Each call site takes its default model from the selected provider (no hardcoded gpt-* names)."""

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from jobagent import config
from jobagent.baseline.agent_a import BaselineA
from jobagent.healing.repair import make_repair
from jobagent.llm.meter import Meter
from jobagent.replay import runner

PRICING = {
    "gpt-4o-mini": {"input_per_1m": 0.15, "output_per_1m": 0.6},
    "gpt-4o": {"input_per_1m": 2.5, "output_per_1m": 10.0},
    "gemini-2.5-flash": {"input_per_1m": 0.3, "output_per_1m": 2.5},
    "gemini-2.5-pro": {"input_per_1m": 1.25, "output_per_1m": 10.0},
}
EXPECTED = {"openai": ("gpt-4o-mini", "gpt-4o"), "gemini": ("gemini-2.5-flash", "gemini-2.5-pro")}


@pytest.fixture(params=["openai", "gemini"])
def provider(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> str:
    monkeypatch.setattr(config, "ENV_PATH", tmp_path / ".env")
    monkeypatch.setenv("LLM_PROVIDER", request.param)
    return request.param


def _sdk(content: str) -> MagicMock:
    sdk = MagicMock()
    sdk.chat.completions.create.return_value = MagicMock(
        usage=MagicMock(prompt_tokens=10, completion_tokens=5),
        choices=[MagicMock(message=MagicMock(content=content))],
    )
    return sdk


def test_repair_uses_the_strong_model(provider: str, tmp_path: Path) -> None:
    sdk = _sdk(json.dumps([]))
    meter = Meter(path=tmp_path / "t.jsonl", pricing=PRICING)
    make_repair(run_id="r", meter=meter, sdk=sdk)({"snapshot": {"fields": []}, "steps": [], "fields": []})
    assert sdk.chat.completions.create.call_args.kwargs["model"] == EXPECTED[provider][1]


def test_new_question_ask_uses_the_fast_model(provider: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    client = MagicMock()
    client.complete.return_value = "answer"
    monkeypatch.setattr(runner, "LLMClient", lambda **_kwargs: client)
    runner.make_ask("r", Meter(path=tmp_path / "t.jsonl", pricing=PRICING), {"standard": {}})("Why us?")
    assert client.complete.call_args.kwargs["model"] == EXPECTED[provider][0]


def test_baseline_defaults_to_the_fast_model_and_honours_an_override(provider: str) -> None:
    agent = BaselineA(client=MagicMock(), session=MagicMock(), profile={"standard": {}})
    assert agent.model == EXPECTED[provider][0]
    assert BaselineA(client=MagicMock(), session=MagicMock(), profile={"standard": {}}, model="x").model == "x"
