"""Free-text code templates — 0-token answers for common questions (never AI).

`docs/plan.md` demo 3: common free-text ("why this role") is answered from a code
template, shown labeled as template, 0 tokens. Question matching here is
deliberately simple deterministic markers; the question matcher (Task 10) owns
fuzzy matching for saved answers.
"""

from __future__ import annotations

from collections.abc import Mapping
from string import Formatter

# deterministic markers that route a page question to a profile template key
_QUESTION_MARKERS: dict[str, tuple[str, ...]] = {
    "why_this_role": ("why this role", "why do you want this role", "interested in this role"),
    "why_this_company": ("why this company", "why do you want to work here", "why our company"),
    "cover_letter": ("cover letter",),
}


class FreeTextTemplates:
    """Renders profile templates for matching questions; declines anything it cannot answer."""

    def __init__(self, templates: Mapping[str, str]) -> None:
        self._templates = dict(templates)

    def _template_for(self, question: str) -> str | None:
        normalized = " ".join(question.casefold().split())
        for key, template in self._templates.items():
            markers = _QUESTION_MARKERS.get(key, (key.replace("_", " "),))
            if any(marker in normalized for marker in markers):
                return template
        return None

    def matches(self, question: str) -> bool:
        """True when a template owns this question — whatever the context holds.

        Such an answer depends on the company and role, so it is never learned into
        a playbook, asked of the AI, or saved: it is rendered fresh each run, or left empty.
        """
        return self._template_for(question) is not None

    def answer_for(self, question: str, context: Mapping[str, str] | None = None) -> str | None:
        """Render the template for `question`, or None when no marker matches or
        a placeholder (role/company) is missing from the context — the caller then
        reports the field honestly instead of writing a broken string."""
        template = self._template_for(question)
        if template is None:
            return None
        values = dict(context or {})
        used = {name for _, name, _, _ in Formatter().parse(template) if name}
        # a blank/missing placeholder would render a broken sentence — decline
        if any(not str(values.get(name, "")).strip() for name in used):
            return None
        try:
            return template.format(**values)
        except KeyError:
            return None
