"""Tests for jobagent.config — .env API-key loading and canonical repo paths."""

from pathlib import Path

import pytest

from jobagent import config


def test_parse_env_file_reads_key_value_pairs(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("# comment line\n\nOPENAI_API_KEY=sk-test-123\nOTHER_KEY = spaced-value \n")
    assert config.parse_env_file(env_file) == {
        "OPENAI_API_KEY": "sk-test-123",
        "OTHER_KEY": "spaced-value",
    }


def test_parse_env_file_missing_file_returns_empty(tmp_path: Path) -> None:
    assert config.parse_env_file(tmp_path / "does-not-exist.env") == {}


def test_parse_env_file_strips_matching_outer_quotes(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text('OPENAI_API_KEY="sk-quoted"\nOTHER_KEY=\'single-quoted\'\nMIXED="unterminated\n')
    values = config.parse_env_file(env_file)
    assert values["OPENAI_API_KEY"] == "sk-quoted"
    assert values["OTHER_KEY"] == "single-quoted"
    assert values["MIXED"] == '"unterminated'  # unmatched quote is left alone


def test_resolve_path_joins_repo_root_for_relative_paths() -> None:
    assert config.resolve_path("test_data/resume.pdf") == config.REPO_ROOT / "test_data" / "resume.pdf"


def test_resolve_path_keeps_absolute_paths(tmp_path: Path) -> None:
    absolute = tmp_path / "resume.pdf"
    assert config.resolve_path(absolute) == absolute


def test_load_profile_accepts_a_custom_path(tmp_path: Path) -> None:
    custom = tmp_path / "profile.json"
    custom.write_text('{"standard": {"full_name": "Test"}}')
    assert config.load_profile(custom) == {"standard": {"full_name": "Test"}}


def test_get_api_key_prefers_process_env_over_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "from-process-env")
    monkeypatch.setattr(config, "ENV_PATH", tmp_path / ".env")  # no file on purpose
    assert config.get_api_key() == "from-process-env"


def test_get_api_key_falls_back_to_repo_env_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("OPENAI_API_KEY=sk-from-file\n")
    monkeypatch.setattr(config, "ENV_PATH", env_file)
    assert config.get_api_key() == "sk-from-file"


def test_get_api_key_missing_raises_helpful_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(config, "ENV_PATH", tmp_path / ".env")
    with pytest.raises(RuntimeError) as excinfo:
        config.get_api_key()
    assert "OPENAI_API_KEY" in str(excinfo.value)


def test_canonical_paths_point_into_the_repo() -> None:
    assert config.PROFILE_PATH == config.REPO_ROOT / "test_data" / "profile.json"
    assert config.PRICING_PATH == config.REPO_ROOT / "jobagent" / "llm" / "pricing.json"
    assert config.ENV_PATH == config.REPO_ROOT / ".env"
