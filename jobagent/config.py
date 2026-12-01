"""Configuration: .env API-key loading, canonical paths, and the test profile loader."""

from __future__ import annotations

import json
import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PROFILE_PATH = REPO_ROOT / "test_data" / "profile.json"
PRICING_PATH = REPO_ROOT / "jobagent" / "llm" / "pricing.json"
ENV_PATH = REPO_ROOT / ".env"


def _strip_matching_quotes(value: str) -> str:
    """Remove one pair of matching outer quotes (double or single); leave unmatched quotes alone."""
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        return value[1:-1]
    return value


def parse_env_file(path: Path) -> dict[str, str]:
    """Parse a simple KEY=VALUE .env file; blank lines and # comments are ignored.

    Matching outer quotes around the value are stripped (OPENAI_API_KEY="sk-..." → sk-...).
    """
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = _strip_matching_quotes(value.strip())
    return values


def get_api_key() -> str:
    """Return OPENAI_API_KEY from the process environment, falling back to the repo .env file.

    The key is never printed or logged. Raises RuntimeError when it cannot be found.
    """
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if key:
        return key
    key = parse_env_file(ENV_PATH).get("OPENAI_API_KEY", "").strip()
    if key:
        return key
    raise RuntimeError("OPENAI_API_KEY not set: export it or put it in .env (see .env.example)")


def resolve_path(relative: str | Path) -> Path:
    """Resolve a repo-relative path (e.g. profile.standard.resume_path) against REPO_ROOT.

    Absolute paths are returned unchanged. Use this for any path coming from the
    profile so callers behave the same regardless of their working directory.
    """
    path = Path(relative)
    return path if path.is_absolute() else REPO_ROOT / path


def load_pricing(path: Path = PRICING_PATH) -> dict:
    """Load jobagent/llm/pricing.json — published $ per 1M tokens (input/output) per model."""
    return json.loads(path.read_text(encoding="utf-8"))


def load_profile(path: Path = PROFILE_PATH) -> dict:
    """Load test_data/profile.json — the single source of all answers (standard, facts, sensitive, templates)."""
    return json.loads(path.read_text(encoding="utf-8"))
