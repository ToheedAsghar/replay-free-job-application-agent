"""V2 read-back, V3 page-end gate, and the one shared success gate.

Rule text: specs/validation.md (V2, V3).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from jobagent.validation import ValidationError

logger = logging.getLogger(__name__)


def normalize_phone(value: str) -> str:
    """Phone comparison basis: digits only, so (555) 123-4567 ≡ 5551234567."""
    return "".join(ch for ch in value if ch.isdigit())


def verify_readback(*, action_type: str, intended: str, actual: str, kind: str = "text") -> None:
    """V2: compare the field's read-back value against what the action intended; raise on mismatch."""
    if kind == "phone":
        matches = normalize_phone(intended) == normalize_phone(actual)
    elif action_type == "upload_file":
        matches = bool(actual) and Path(intended).name == actual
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
) -> GateResult:
    """The ONE shared success gate (all agents call it); logs which check failed."""
    failed: list[str] = []
    if not required_fields_correct:
        failed.append("required_fields_correct")
    if not submit_found:
        failed.append("submit_found")
    if submit_clicked:
        failed.append("submit_not_clicked")
    result = GateResult(ok=not failed, failed_checks=tuple(failed))
    if not result.ok:
        logger.warning("success gate failed: %s", ", ".join(result.failed_checks))
    return result
