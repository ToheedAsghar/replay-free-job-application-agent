"""Tests for pricing.json loading — published OpenAI and Gemini prices used for cost math."""

from jobagent import config


def test_load_pricing_returns_published_model_prices() -> None:
    pricing = config.load_pricing()
    for model in ("gpt-4o-mini", "gpt-4o", "gemini-2.5-flash", "gemini-2.5-pro"):
        assert model in pricing, f"pricing.json must cover {model}"
        assert pricing[model]["input_per_1m"] > 0
        assert pricing[model]["output_per_1m"] > 0


def test_load_pricing_accepts_custom_path(tmp_path) -> None:
    custom = tmp_path / "pricing.json"
    custom.write_text('{"test-model": {"input_per_1m": 1.0, "output_per_1m": 2.0}}')
    assert config.load_pricing(custom) == {"test-model": {"input_per_1m": 1.0, "output_per_1m": 2.0}}
