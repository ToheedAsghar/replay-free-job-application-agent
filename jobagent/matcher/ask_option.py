"""One bounded model call for a custom dropdown the profile cannot answer (Phase 5, Task 37).

Only for a NON-sensitive question (V6: a sensitive one is never asked, whatever the profile holds), and only
when the profile has nothing to say — or says something no single live option means (Cloudflare's relocation
options are sentences, and two of them fit a "Yes"; the profile's answer is then given as a hint). The model
sees the question, the live options (at most MAX_OPTIONS: a longer list is a failure, never sent) and the
profile's `standard` (without the resume path), `facts` and `history` sections — nothing else. It must reply
with one exact live option or null (abstain): anything else fails V1 and gets V4's one retry with the error.
Persisting the pick is the caller's job, after the read-back (V5).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from typing import Any

from jobagent.llm.client import LLMClient
from jobagent.validation import ValidationError
from jobagent.validation.retry import run_with_one_retry

MAX_OPTIONS = 40

AskOption = Callable[[str, Sequence[str], str | None], str | None]


def option_profile(profile: dict[str, Any]) -> dict[str, Any]:
    """What the call may see of the profile: standard (no resume path), facts, history. Never `sensitive`."""
    standard = {k: v for k, v in profile.get("standard", {}).items() if k != "resume_path"}
    return {"standard": standard, "facts": profile.get("facts", {}), "history": profile.get("history", {})}


def option_messages(
    question: str, options: Sequence[str], profile: dict[str, Any], hint: str | None, feedback: str | None
) -> list[dict[str, str]]:
    system = (
        "You answer ONE dropdown question on a job application for the applicant described by this profile JSON. "
        "Pick the option the profile supports, using ONLY the profile. If the profile does not clearly answer the "
        'question, do not guess: reply {"option": null}. Reply with exactly one JSON object and nothing else: '
        '{"option": "<one option, copied exactly>"} or {"option": null}. '
        f"Profile: {json.dumps(option_profile(profile))}"
    )
    user = f"Question: {question}\nOptions: {json.dumps(list(options))}"
    if hint:
        user += f"\nThe profile's answer to this question is {hint!r}: pick the option that means that."
    if feedback:
        user += f"\nYour previous reply was rejected: {feedback}\nReply again with one JSON object."
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def parse_option(raw: str, options: Sequence[str]) -> str | None:
    """V1 for this call: a JSON object whose `option` is null (abstain) or exactly one of the live options."""
    text = (raw or "").strip()
    if text.startswith("```"):  # a fenced reply (seen from the real model) is still one JSON object
        text = text.strip("`").removeprefix("json").strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValidationError("V1", f"reply is not JSON: {exc}") from exc
    if not isinstance(data, dict) or "option" not in data:
        raise ValidationError("V1", 'reply must be one JSON object with an "option" key')
    option = data["option"]
    if option is None:
        return None
    if not isinstance(option, str) or option not in options:
        raise ValidationError("V1", f"option {option!r} is not one of the live options")
    return option


def make_ask_option(
    client: LLMClient, profile: dict[str, Any], *, model: str = "gpt-4o-mini", purpose: str = "new-question"
) -> AskOption:
    """ask(question, options, hint) → an exact live option, or None when the model abstains. Metered."""

    def ask(question: str, options: Sequence[str], hint: str | None = None) -> str | None:
        options = list(options)
        if not options:
            raise ValidationError("V1", "the dropdown lists no options to choose from")
        if len(options) > MAX_OPTIONS:
            raise ValidationError("V1", f"{len(options)} options (more than {MAX_OPTIONS}): not sent to the model")

        def attempt(feedback: str | None = None) -> str | None:
            raw = client.complete(
                purpose=purpose, model=model, messages=option_messages(question, options, profile, hint, feedback)
            )
            return parse_option(raw, options)

        outcome = run_with_one_retry(attempt, field=question)
        if not outcome.ok:
            raise ValidationError("V4", f"no valid option after one retry: {outcome.error}")
        return outcome.value

    return ask
