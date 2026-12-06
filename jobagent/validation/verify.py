"""V2 read-back, V3 page-end gate, and the one shared success gate.

Rule text: specs/validation.md (V2, V3).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from jobagent.validation import ValidationError

logger = logging.getLogger(__name__)


def normalize_phone(value: str) -> str:
    """Phone comparison basis: digits only, so (555) 123-4567 ≡ 5551234567."""
    return "".join(ch for ch in value if ch.isdigit())


def _shown_filename(actual: str) -> str:
    """Strip browser directory prefixes (C:\\fakepath\\...) down to the displayed file name."""
    return actual.replace("\\", "/").rsplit("/", 1)[-1].strip()


def verify_readback(*, action_type: str, intended: str, actual: str, kind: str = "text") -> None:
    """V2: compare the field's read-back value against what the action intended; raise on mismatch."""
    if kind == "phone":
        intended_digits, actual_digits = normalize_phone(intended), normalize_phone(actual)
        # equal digits — but if neither side has any, both must be genuinely blank
        matches = intended_digits == actual_digits and not (
            intended_digits == "" and (bool(intended.strip()) or bool(actual.strip()))
        )
    elif action_type == "upload_file":
        # spec: "the field shows the uploaded file (name present)" — accept fakepath
        # prefixes and widget labels like "resume.pdf (Remove)", exact name otherwise
        name = Path(intended).name
        shown = _shown_filename(actual)
        matches = bool(name) and (shown == name or shown.startswith(name + " ") or shown.startswith(name + "("))
    else:
        matches = intended == actual
    if not matches:
        raise ValidationError(
            "V2",
            f"read-back mismatch after {action_type}: intended {intended!r}, page shows {actual!r}",
        )


class PageState(Enum):
    """V3 page-end gate states."""

    CONTINUE = "continue"
    PAGE_ADVANCED = "page_advanced"
    PAGE_COMPLETE = "page_complete"
    UNKNOWN = "unknown"


def classify_page_state(
    *,
    required_remaining: int,
    submit_found: bool,
    page_advanced: bool = False,
    recognizable: bool = True,
) -> PageState:
    """V3: classify the current page into exactly one state; UNKNOWN means stop the run."""
    if not recognizable:
        return PageState.UNKNOWN
    if page_advanced:
        return PageState.PAGE_ADVANCED
    if required_remaining > 0:
        return PageState.CONTINUE
    if submit_found:
        return PageState.PAGE_COMPLETE
    return PageState.UNKNOWN


@dataclass(frozen=True)
class GateResult:
    ok: bool
    failed_checks: tuple[str, ...]


def success_gate(
    *,
    required_fields_correct: bool,
    submit_found: bool,
    submit_clicked: bool,
    post_received: bool | None = None,
    failed_fields: Sequence[str] = (),
) -> GateResult:
    """The ONE shared success gate (all agents call it); logs which check failed.

    `post_received=None` (default) is the real-domain branch: Submit must NOT be clicked.
    `post_received` set (mock full-submit path) replaces that rule with the received rule —
    `post_received` is the mock success signal (a received POST implies Submit was clicked).
    `failed_fields` names the required fields left wrong or empty (`field:<label>`, right after
    `required_fields_correct`), so a field no agent could fill — a custom dropdown — is never hidden.
    """
    failed: list[str] = []
    if not required_fields_correct:
        failed.append("required_fields_correct")
        failed.extend(f"field:{name}" for name in failed_fields)
    if not submit_found:
        failed.append("submit_found")
    if post_received is None:
        if submit_clicked:
            failed.append("submit_not_clicked")
    elif not post_received:
        failed.append("post_received")
    result = GateResult(ok=not failed, failed_checks=tuple(failed))
    if not result.ok:
        logger.warning("success gate failed: %s", ", ".join(result.failed_checks))
    return result
