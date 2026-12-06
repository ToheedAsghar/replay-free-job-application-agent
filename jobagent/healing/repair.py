"""Rung (c): ONE metered locator-repair call per replay run (V6-filtered prompt).

The AI maps locators and key-mappings only — action and value always come from
the playbook, so no AI-authored content can enter a fill. Sensitive questions
are filtered out of the prompt (V6) and no playbook `value` is ever included.
The call is metered with `purpose="repair"` (the provider's strong model, `gpt-4o` for OpenAI, priced in
pricing.json); it is never retried — the ladder is the only replay-repair path
(V4 does not apply: this is locator repair, not an AI-answer retry).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

from jobagent.baseline.agent_a import _llm_visible_snapshot, _sensitive_key
from jobagent.config import strong_model
from jobagent.llm.client import LLMClient
from jobagent.llm.meter import Meter

_REPLACEMENT_KEYS = ("step_field", "page_key", "selector")


def repair_messages(payload: dict[str, Any]) -> list[dict[str, str]]:
    """Prompt for the single repair call.

    V6 on the prompt side: the snapshot goes through `_llm_visible_snapshot`
    (sensitive questions and custom dropdowns dropped), sensitive steps and
    page keys are removed — the AI is never asked to target them. Steps are
    projected to field/action/failure only: no `value` can leak, so the AI maps
    locators and never sees answers.
    """
    snapshot = _llm_visible_snapshot(payload["snapshot"])
    steps = [
        {key: step[key] for key in ("field", "action", "failure", "previous_selectors") if key in step}
        for step in payload["steps"]
        if not _sensitive_key(str(step.get("field", "")))
    ]
    fields = [key for key in payload["fields"] if not _sensitive_key(str(key))]
    content = (
        "You repair locator mappings for a job-application form replay. "
        "Reply with exactly one JSON array and nothing else (no code fences, no prose): "
        '[{"step_field": "<playbook field>", "page_key": "<page field key>", "selector": "<css or xpath>"}]. '
        "For each playbook step below, map it to the page field it belongs to and give a selector that "
        "resolves to that field's control — exactly one element (for a radio group, the group selector). "
        "Selectors in previous_selectors already failed on this page; do not repeat them. "
        "Keys ending in #2, #3 and so on are later fields that share a label with the earlier key, "
        "numbered in page order. "
        "Only supply locators and key-mapping; never invent actions or values. "
        "Omit steps that do not belong on this form.\n"
        f"Form snapshot: {json.dumps(snapshot)}\n"
        f"Playbook steps to place: {json.dumps(steps)}\n"
        f"Page field keys: {json.dumps(fields)}"
    )
    return [{"role": "user", "content": content}]


def parse_replacements(raw: str) -> list[dict[str, str]]:
    """Parse the repair response into replacements; malformed output yields [] (no retry).

    A fenced array is tolerated at parse time (observed model behaviour; parsing
    is not an AI retry) — anything else that is not a JSON array of objects with
    non-empty string `step_field`/`page_key`/`selector` is dropped item-by-item.
    """
    text = raw.strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        if not text.startswith("```"):
            return []
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return []
    if not isinstance(data, list):
        return []
    replacements = []
    for item in data:
        if not isinstance(item, dict):
            continue
        if not all(isinstance(item.get(key), str) and item[key].strip() for key in _REPLACEMENT_KEYS):
            continue
        replacements.append({key: item[key].strip() for key in _REPLACEMENT_KEYS})
    return replacements


def make_repair(
    *,
    run_id: str,
    meter: Meter,
    model: str | None = None,
    sdk: Any | None = None,
) -> Callable[[dict[str, Any]], list[dict[str, str]]]:
    """Build the repair callable: exactly one metered `repair` call per invocation.

    The executor invokes it at most once per replay run (one call covers all
    failed steps); `sdk` is injectable for tests, mirroring LLMClient.
    """
    client = LLMClient(meter=meter, run_id=run_id, sdk=sdk)

    def repair(payload: dict[str, Any]) -> list[dict[str, str]]:
        raw = client.complete(purpose="repair", model=model or strong_model(), messages=repair_messages(payload))
        return parse_replacements(raw)

    return repair
