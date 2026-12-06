"""Question resolver: sensitive → matcher (facts/saved/canonical) → one metered AI call.

Order encodes the rules: V6 sensitive questions take fixed profile values with
**zero LLM calls**; known questions resolve from facts/saved answers; only a
truly new question spends one call, which is V1-validated and V5-persisted by
`PlaybookStore.save_answer` — an immediate re-run then matches the saved answer
at 0 calls. The ask path is wrapped in V4's one-retry ladder: a V1/V5 rejection
is retried exactly once with the concrete error as feedback, then the original
exception propagates so the caller can fail that one field without aborting.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

from jobagent.baseline.agent_a import _sensitive_key
from jobagent.config import profile_fingerprint
from jobagent.matcher.matcher import QuestionMatcher
from jobagent.recorder import PlaybookStore
from jobagent.replay.templates import FreeTextTemplates
from jobagent.validation.retry import run_with_one_retry

# Questions only a profile fact may answer, never the AI (Task 20). A missing fact is an
# honest failure with no metered call: asked, the model invents a value or a field name and
# each attempt wastes two calls. One place, like V6's SENSITIVE_MARKERS.
FACT_ONLY_MARKERS: tuple[str, ...] = (
    # the whole question is "current / present / latest / most recent [or ...] employer|company [name]"
    # — anchored, so "current company website" or "years at current company" still reach the model
    r"^\W*(?:what(?:'s|’s| is) )?(?:your )?(?:current|present|latest|most recent)"
    r"(?:(?: or |\s*/\s*)(?:current|present|latest|most recent))? (?:employer|company)(?: name)?\W*$",
)


def _fact_only(question: str) -> bool:
    return any(re.search(pattern, question, re.IGNORECASE) for pattern in FACT_ONLY_MARKERS)


class QuestionResolver:
    """Answers a page question without ever violating V5/V6/V7."""

    def __init__(
        self,
        *,
        matcher: QuestionMatcher,
        store: PlaybookStore,
        profile: dict[str, Any],
        ask: Callable[[str, str | None], str] | None = None,
        templates: FreeTextTemplates | None = None,
        context: Mapping[str, str] | None = None,
    ) -> None:
        self.matcher = matcher
        self.store = store
        self.profile = profile
        self.profile_id = profile_fingerprint(profile)
        # ask(question, feedback) must return fill_text-shaped JSON (validated by V1,
        # persisted by V5); it is the metered call for truly new questions, retried
        # at most once by V4 with the concrete error appended as feedback
        self.ask = ask
        self.templates = templates
        self.context = dict(context or {})

    def answer(self, question: str) -> str | None:
        # V6 first: sensitive questions never reach the LLM — a missing profile
        # value means honest failure (None), never an AI fallback
        sensitive_key = _sensitive_key(question)
        if sensitive_key is not None:
            values = self.profile.get("sensitive", {})
            return str(values[sensitive_key]) if sensitive_key in values else None

        result = self.matcher.match(question, saved=self.store.load_answers(self.profile_id))
        if result is not None:
            if result.answer is not None:  # saved answer
                return result.answer
            if result.target.startswith("fact:"):
                fact = self.profile.get("facts", {}).get(result.target.split(":", 1)[1])
                if fact is not None:
                    return str(fact["value"])
            if result.target.startswith("sensitive:"):
                key = result.target.split(":", 1)[1]
                values = self.profile.get("sensitive", {})
                # V6: no value → None; never fall through to ask()
                return str(values[key]) if key in values else None
            if result.target.startswith("template:") and self.templates is not None:
                rendered = self.templates.answer_for(question, self.context)
                if rendered is not None:
                    return rendered
            # known target but no resolvable value (e.g. template declined) → try AI below

        if self.ask is None or _fact_only(question):
            return None  # fact-only question with no profile value: fail honestly, spend nothing

        # V4: one metered ask, then exactly one retry carrying the concrete error —
        # the ONLY AI retry. Nothing invalid is ever persisted (V5); after the retry
        # the original exception propagates so the caller fails just this field.
        last_error: list[Exception] = []

        def attempt(feedback: str | None) -> str:
            try:
                raw = self.ask(question, feedback)
                self.store.save_answer(question=question, raw=raw, fields=[question], profile_id=self.profile_id)
            except Exception as exc:  # noqa: BLE001 — captured so V4 can re-raise it verbatim
                last_error.append(exc)
                raise
            return str(self.store.load_answers(self.profile_id)[question])

        outcome = run_with_one_retry(attempt, field=question)
        if not outcome.ok:
            raise last_error[-1]
        return outcome.value
