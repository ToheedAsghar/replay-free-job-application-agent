"""V1 — AI output validation before use. Rule text: specs/validation.md (V1)."""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import Any

from jobagent.validation import ValidationError

RULE = "V1"
ALLOWED_ACTIONS = {"fill_text", "select_option", "check", "uncheck", "upload_file", "click"}


def check_upload_allowed(path: str, allowed_uploads: Collection[Path]) -> None:
    """Raise unless `path` is one of the allowed files (after resolve(), so `..` cannot escape)."""
    if Path(path).resolve() not in {Path(allowed).resolve() for allowed in allowed_uploads}:
        names = ", ".join(Path(allowed).name for allowed in allowed_uploads) or "none"
        raise ValidationError(RULE, f"upload file {path!r} is not the profile's resume (allowed: {names})")


def validate_ai_output(
    raw: str,
    *,
    fields: Sequence[str],
    options: Mapping[str, Sequence[str]] | None = None,
    allowed_uploads: Collection[Path] | None = None,
) -> dict[str, Any]:
    """Run all four V1 checks; return the parsed action or raise ValidationError (rule="V1").

    When `allowed_uploads` is given, an upload path must be one of those files —
    callers pass the profile's resume.
    """
    try:
        action = json.loads(raw)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValidationError(RULE, f"response is not valid JSON: {exc}") from exc
    if not isinstance(action, dict):
        raise ValidationError(RULE, f"response is not a JSON object: {type(action).__name__}")

    action_type = action.get("action")
    if not isinstance(action_type, str) or action_type not in ALLOWED_ACTIONS:
        raise ValidationError(RULE, f"unknown action {action_type!r} — allowed: {sorted(ALLOWED_ACTIONS)}")

    field = action.get("field")
    if not isinstance(field, str) or not field:
        raise ValidationError(RULE, "action has no target field")
    matches = [f for f in fields if f == field]
    if not matches:
        raise ValidationError(RULE, f"field {field!r} does not exist on the page")
    if len(matches) > 1:
        raise ValidationError(RULE, f"field {field!r} is ambiguous — {len(matches)} matches in the snapshot")

    if action_type == "fill_text" and not isinstance(action.get("value"), str):
        raise ValidationError(RULE, f"fill_text requires a string value, got {action.get('value')!r}")

    if action_type == "select_option":
        if options is None or field not in options:
            raise ValidationError(RULE, f"dropdown value {action.get('value')!r} not in DOM options: none known")
        real = list(options[field])
        if action.get("value") not in real:
            raise ValidationError(
                RULE, f"dropdown value {action.get('value')!r} not in options: {'/'.join(str(o) for o in real)}"
            )

    if action_type == "upload_file":
        path = action.get("value")
        if not isinstance(path, str) or not Path(path).is_file():
            raise ValidationError(RULE, f"upload file missing: {path!r}")
        if allowed_uploads is not None:
            check_upload_allowed(path, allowed_uploads)

    return action
