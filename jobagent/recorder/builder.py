"""Per-field playbook builder: ordered steps + per-selector-type success counters.

V5 (specs/validation.md): `record_success` requires `verified=True` — only actions
that passed V1 and their V2 read-back may be recorded — and `PlaybookStore.save`
refuses steps that carry no verified strategy, so unvalidated content cannot be
persisted silently.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from jobagent.validation import ValidationError


@dataclass
class SelectorStrategy:
    """One selector candidate for a field; `successes` drives rank promotion."""

    type: str
    selector: str
    successes: int = 0


@dataclass
class Step:
    """One recorded field action: what was done, with which ranked strategies."""

    field: str
    action: str
    value: str
    strategies: list[SelectorStrategy]
    # earlier names of this field: a repair that re-keys the step keeps the old name here,
    # so a form that still uses it replays from the same playbook
    aliases: list[str] = field(default_factory=list)


@dataclass
class Playbook:
    """Everything learned for one ats_family: ordered per-field steps."""

    ats_family: str
    steps: list[Step]
    profile_id: str = ""  # fingerprint of the profile whose values were recorded

    def step_for(self, field: str) -> Step | None:
        return next((step for step in self.steps if step.field == field), None)

    def strategies_for(self, field: str) -> list[SelectorStrategy]:
        """Best-first strategies for a field (promotion already applied at build)."""
        step = self.step_for(field)
        return list(step.strategies) if step else []


def _esc(value: str) -> str:
    """Escape a value for a double-quoted CSS/text selector string."""
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _xpath_literal(value: str) -> str:
    """XPath 1.0 string literal — no escapes exist, so flip delimiters or use concat()."""
    if '"' not in value:
        return f'"{value}"'
    if "'" not in value:
        return f"'{value}'"
    # both quote kinds: concat("a", '"', "b", …)
    pieces = ", '\"', ".join(f'"{chunk}"' for chunk in value.split('"'))
    return f"concat({pieces})"


def _label_xpath(label: str, element_id: str) -> str:
    """Resolve the control a label points at: <label for=…> before OR after it, implicit wrap, or aria-label.

    The `<label for>` arms are guarded with `@id` on **both** axes: ids are unique
    per document, so the union can only ever match the named control — a label that
    follows its input (common for checkboxes) resolves via `preceding::` without
    risk of grabbing the neighbouring control.
    """
    node = "*[self::input or self::select or self::textarea]"
    arms: list[str] = []
    if element_id:
        id_literal = _xpath_literal(element_id)
        arms.append(f"//label[@for={id_literal}]/following::{node}[@id={id_literal}][1]")
        arms.append(f"//label[@for={id_literal}]/preceding::{node}[@id={id_literal}][1]")
    if label:
        arms.append(f"//label[normalize-space()={_xpath_literal(label)}]/descendant::{node}")
        arms.append(f"//*[@aria-label={_xpath_literal(label)}]")
    return " | ".join(arms)


def ranked_strategies(snapshot_field: dict) -> list[SelectorStrategy]:
    """Plan order (deterministic): role+label → name → css → xpath (→ text for buttons).

    Replay resolves the first strategy that matches; counters later promote winners.
    Selectors are escaped and use attribute forms (`[id=…]`, not `#…`) so ids with
    CSS-special characters still resolve. `text=` is only emitted for clickable
    controls — on form fields it would match the <label> element, not the input.
    """
    label = str(snapshot_field.get("label") or "")
    name = str(snapshot_field.get("name") or "")
    element_id = str(snapshot_field.get("id") or "")
    text = str(snapshot_field.get("text") or "")
    tag = str(snapshot_field.get("tag") or "").lower()
    strategies: list[SelectorStrategy] = []
    if label:
        strategies.append(SelectorStrategy("role+label", _label_xpath(label, element_id)))
    if name:
        strategies.append(SelectorStrategy("name", f'[name="{_esc(name)}"]'))
    if element_id:
        strategies.append(SelectorStrategy("css", f'[id="{_esc(element_id)}"]'))
        id_literal = _xpath_literal(element_id)
        strategies.append(SelectorStrategy("xpath", f"//*[@id={id_literal}]"))
    if text and (tag == "button" or not tag):
        strategies.append(SelectorStrategy("text", f'text="{_esc(text)}"'))
    return strategies


class PlaybookBuilder:
    """Assembles a playbook from executed, verified actions (V5: validated only)."""

    def __init__(self, ats_family: str, profile_id: str = "") -> None:
        self.ats_family = ats_family
        self.profile_id = profile_id
        self._steps: dict[str, Step] = {}
        self._order: list[str] = []

    @classmethod
    def from_playbook(cls, playbook: Playbook) -> PlaybookBuilder:
        """Seed a builder from a loaded playbook so counters accumulate across runs."""
        builder = cls(playbook.ats_family, playbook.profile_id)
        for step in playbook.steps:
            builder._order.append(step.field)
            builder._steps[step.field] = Step(
                field=step.field,
                action=step.action,
                value=step.value,
                strategies=[SelectorStrategy(s.type, s.selector, s.successes) for s in step.strategies],
                aliases=list(step.aliases),
            )
        return builder

    def record_success(
        self,
        *,
        field: str,
        action: str,
        value: str,
        selector: str,
        selector_type: str,
        verified: bool,
        candidates: Sequence[SelectorStrategy] | None = None,
    ) -> None:
        """Record one verified action; bump the strategy's success counter.

        V5: `verified=True` must mean V1 passed and the action's V2 read-back
        succeeded — anything else is refused before it can enter the playbook.
        `candidates` seeds the ranked ladder (zero-success fallbacks) so replay
        can try portable strategies when the executed selector misses.
        """
        if not verified:
            raise ValidationError("V5", f"refusing to record {field!r}: action was not verified (V1 + V2)")
        if field not in self._steps:
            self._steps[field] = Step(field=field, action=action, value=value, strategies=[])
            self._order.append(field)
        step = self._steps[field]
        step.action = action
        step.value = value
        for strategy in step.strategies:
            if strategy.type == selector_type and strategy.selector == selector:
                strategy.successes += 1
                break
        else:
            step.strategies.append(SelectorStrategy(type=selector_type, selector=selector, successes=1))
        for candidate in candidates or []:
            if not any(s.type == candidate.type and s.selector == candidate.selector for s in step.strategies):
                step.strategies.append(SelectorStrategy(candidate.type, candidate.selector, 0))

    def absorb(self, playbook: Playbook) -> None:
        """Merge another playbook into this builder, summing strategy successes.

        Used to accumulate across learn runs (V5: absorbed content is already-verified
        playbook material).
        """
        for step in playbook.steps:
            fallbacks = [SelectorStrategy(s.type, s.selector, 0) for s in step.strategies if s.successes < 1]
            seeded = False
            for strategy in step.strategies:
                for _ in range(max(int(strategy.successes), 0)):
                    self.record_success(
                        field=step.field,
                        action=step.action,
                        value=step.value,
                        selector=strategy.selector,
                        selector_type=strategy.type,
                        verified=True,
                        # brand-new fields must keep their zero-success fallback ladder too
                        candidates=fallbacks if not seeded else None,
                    )
                    seeded = True

    def build(self) -> Playbook:
        """Freeze the playbook: strategies ranked by successes desc (stable ties).

        Strategy objects are cloned so later `record_success` calls cannot mutate
        a playbook that was already returned.
        """
        steps = [
            Step(
                field=step.field,
                action=step.action,
                value=step.value,
                strategies=sorted(
                    (SelectorStrategy(s.type, s.selector, s.successes) for s in step.strategies),
                    key=lambda strategy: -strategy.successes,
                ),
                aliases=list(step.aliases),
            )
            for key in self._order
            for step in (self._steps[key],)
        ]
        return Playbook(ats_family=self.ats_family, steps=steps, profile_id=self.profile_id)
