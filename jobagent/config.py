"""Configuration: LLM provider and API-key loading (.env), canonical paths, and the profile loader."""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
# the user's own profile and resume live outside the repo; test_data/ is the test fixture
DEFAULT_PROFILE_PATH = Path.home() / ".jobagent" / "profile.json"
TEST_PROFILE_PATH = REPO_ROOT / "test_data" / "profile.json"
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


@dataclass(frozen=True)
class Provider:
    """How to reach one LLM provider. Gemini is reached through Google's OpenAI-compatible
    endpoint, so the same `openai` SDK and chat.completions call serve both providers."""

    key_env: str
    base_url: str | None
    fast_model: str  # step decisions and answers
    strong_model: str  # the rare repair call


PROVIDERS: dict[str, Provider] = {
    "openai": Provider("OPENAI_API_KEY", None, "gpt-4o-mini", "gpt-4o"),
    "gemini": Provider(
        "GEMINI_API_KEY",
        "https://generativelanguage.googleapis.com/v1beta/openai/",
        "gemini-2.5-flash",
        "gemini-2.5-pro",
    ),
}


def _setting(name: str) -> str:
    """A setting from the process environment, falling back to the repo .env file ('' when unset)."""
    return (os.environ.get(name, "").strip()) or parse_env_file(ENV_PATH).get(name, "").strip()


def get_provider() -> str:
    """The LLM provider: LLM_PROVIDER from the environment or .env, else the one that has a key set."""
    provider = _setting("LLM_PROVIDER").lower()
    if not provider:  # not chosen: use whichever provider has a key, OpenAI first
        provider = next((name for name, p in PROVIDERS.items() if _setting(p.key_env)), "openai")
    if provider not in PROVIDERS:
        raise RuntimeError(f"LLM_PROVIDER {provider!r} is not supported — choose one of {sorted(PROVIDERS)}")
    return provider


def provider_base_url() -> str | None:
    """The API base URL the SDK must use for the current provider (None = the SDK default)."""
    return PROVIDERS[get_provider()].base_url


def fast_model() -> str:
    """The cheap model for step decisions and answers, for the current provider."""
    return PROVIDERS[get_provider()].fast_model


def strong_model() -> str:
    """The stronger model for the rare repair call, for the current provider."""
    return PROVIDERS[get_provider()].strong_model


def get_api_key() -> str:
    """Return the current provider's API key (OPENAI_API_KEY or GEMINI_API_KEY) from the
    process environment, falling back to the repo .env file.

    The key is never printed or logged. Raises RuntimeError when it cannot be found.
    """
    key_env = PROVIDERS[get_provider()].key_env
    key = _setting(key_env)
    if key:
        return key
    raise RuntimeError(f"{key_env} not set: export it or put it in .env (see .env.example)")


def resolve_path(relative: str | Path) -> Path:
    """Resolve a repo-relative path against REPO_ROOT; absolute paths are returned unchanged.

    Not for profile paths: load_profile resolves those against the profile's folder.
    """
    path = Path(relative)
    return path if path.is_absolute() else REPO_ROOT / path


def load_pricing(path: Path = PRICING_PATH) -> dict:
    """Load jobagent/llm/pricing.json — published $ per 1M tokens (input/output) per model."""
    return json.loads(path.read_text(encoding="utf-8"))


class ProfileError(FileNotFoundError):
    """The profile, or the resume it names, is not at the expected path."""


def load_profile(path: str | Path | None = None) -> dict:
    """Load a profile — the single source of all answers (standard, facts, sensitive, templates).

    Defaults to DEFAULT_PROFILE_PATH. A relative standard.resume_path is resolved
    (after expanding `~`) against the profile file's folder; a named resume must exist.
    """
    path = Path(path if path is not None else DEFAULT_PROFILE_PATH).expanduser().absolute()
    if not path.is_file():
        raise ProfileError(
            f"profile not found: expected {path} (create it, with the resume beside it, or pass --profile PATH)"
        )
    profile = json.loads(path.read_text(encoding="utf-8"))
    standard = profile.get("standard", {})
    if standard.get("resume_path"):
        resume = path.parent / Path(standard["resume_path"]).expanduser()  # an absolute path wins the join
        if not resume.is_file():
            raise ProfileError(f"resume not found: expected {resume} (standard.resume_path in {path})")
        standard["resume_path"] = str(resume)
    return profile


def profile_resume(profile: dict) -> Path | None:
    """The one file the profile allows to be uploaded, or None when it names none."""
    resume = profile.get("standard", {}).get("resume_path")
    return Path(resume) if resume else None


def profile_fingerprint(profile: dict) -> str:
    """Identify the answers a profile holds, so learned values are never replayed for another one.

    The resume's location is left out: replay always uploads the current profile's resume.
    """
    standard = {key: value for key, value in profile.get("standard", {}).items() if key != "resume_path"}
    canonical = json.dumps({**profile, "standard": standard}, sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def llm_profile(profile: dict) -> dict:
    """The profile as a prompt may carry it: no `sensitive` (V6), and the resume as a bare file name."""
    public = {key: value for key, value in profile.items() if key != "sensitive"}
    resume = profile_resume(profile)
    if resume is not None:
        public["standard"] = {**public["standard"], "resume_path": resume.name}
    return public


def hide_local_paths(text: str, profile: dict) -> str:
    """Shorten the full resume path to its file name, and the home folder to `~`, in prompt text."""
    resume = profile_resume(profile)
    if resume is not None:
        for form in _text_forms(str(resume)):
            text = text.replace(form, resume.name)
    home = Path.home()
    if home != home.parent:  # HOME=/ names nobody, and every path and URL contains it
        for form in _text_forms(str(home)):
            # only the folder itself: not the middle of a URL, not /rootfoo for /root
            text = re.sub(rf"(?<![\w.-]){re.escape(form)}(?![\w-]|\.\w)", "~", text)
    return text


def _text_forms(path: str) -> tuple[str, str]:
    """A path as written raw, and as it appears inside JSON."""
    return path, json.dumps(path)[1:-1]
