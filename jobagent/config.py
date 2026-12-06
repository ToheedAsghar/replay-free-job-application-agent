"""Configuration: .env API-key loading, canonical paths, and the profile loader."""

from __future__ import annotations

import hashlib
import json
import os
import re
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


def sensitive_value(profile: dict, key: str) -> str | None:
    """A sensitive answer as one string: the first one when the profile lists fallbacks (for dropdowns,
    `jobagent.matcher.profile_answers` tries them in order); None when the profile has none."""
    raw = profile.get("sensitive", {}).get(key)
    if isinstance(raw, list):
        raw = next((item for item in raw if str(item).strip()), None)
    return None if raw is None else str(raw)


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
