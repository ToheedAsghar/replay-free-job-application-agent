"""V1 — AI output validation before use. Rule text: specs/validation.md (V1)."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from jobagent.validation import ValidationError

RULE = "V1"
ALLOWED_ACTIONS = {"fill_text", "select_option", "check", "uncheck", "upload_file", "click"}


def validate_ai_output(
    raw: str,
    *,
    fields: Sequence[str],
    options: Mapping[str, Sequence[str]] | None = None,
    allowed_upload_dir: Path | None = None,
) -> dict[str, Any]:
    """Run all four V1 checks; return the parsed action or raise ValidationError (rule="V1").

    When `allowed_upload_dir` is given, upload paths (after resolve(), so `..` cannot
    escape) must live inside it — callers should pass the profile's asset directory.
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
        if allowed_upload_dir is not None:
            resolved = Path(path).resolve()
            boundary = allowed_upload_dir.resolve()
            if not resolved.is_relative_to(boundary):
                raise ValidationError(RULE, f"upload file {path!r} is outside the allowed upload directory {boundary}")

    return action
