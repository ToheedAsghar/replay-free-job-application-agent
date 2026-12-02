"""Question resolver: sensitive → matcher (facts/saved/canonical) → one metered AI call.

Order encodes the rules: V6 sensitive questions take fixed profile values with
**zero LLM calls**; known questions resolve from facts/saved answers; only a
truly new question spends one call, which is V1-validated and V5-persisted by
`PlaybookStore.save_answer` — an immediate re-run then matches the saved answer
at 0 calls.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from jobagent.baseline.agent_a import _sensitive_key
from jobagent.matcher.matcher import QuestionMatcher
from jobagent.recorder import PlaybookStore
from jobagent.replay.templates import FreeTextTemplates


class QuestionResolver:
    """Answers a page question without ever violating V5/V6/V7."""

    def __init__(
        self,
        *,
        matcher: QuestionMatcher,
        store: PlaybookStore,
        profile: dict[str, Any],
        ask: Callable[[str], str] | None = None,
        templates: FreeTextTemplates | None = None,
        context: Mapping[str, str] | None = None,
    ) -> None:
        self.matcher = matcher
        self.store = store
        self.profile = profile
        # ask(question) must return fill_text-shaped JSON (validated by V1, persisted
        # by V5); it is the single metered call and only runs for truly new questions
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

        result = self.matcher.match(question, saved=self.store.load_answers())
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

        if self.ask is None:
            return None
        raw = self.ask(question)  # the single metered call for a new question
        self.store.save_answer(question=question, raw=raw, fields=[question])  # V1 + V5 inside
        return self.store.load_answers().get(question)
