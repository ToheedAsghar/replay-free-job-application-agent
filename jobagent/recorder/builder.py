"""Per-field playbook builder: ordered steps + per-selector-type success counters.

V5 (specs/validation.md): `record_success` is only for actions that passed V1 and
their V2 read-back — unvalidated content never becomes a playbook entry.
"""

from __future__ import annotations

from dataclasses import dataclass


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


@dataclass
class Playbook:
    """Everything learned for one ats_family: ordered per-field steps."""

    ats_family: str
    steps: list[Step]

    def step_for(self, field: str) -> Step | None:
        return next((step for step in self.steps if step.field == field), None)

    def ranked_strategies(self, field: str) -> list[SelectorStrategy]:
        """Best-first strategies for a field (promotion already applied at build)."""
        step = self.step_for(field)
        return list(step.strategies) if step else []


def ranked_strategies(snapshot_field: dict) -> list[SelectorStrategy]:
    """Plan order (deterministic): role+label → name → css → xpath → text.

    Replay resolves the first strategy that matches; counters later promote winners.
    """
    label = str(snapshot_field.get("label") or "")
    name = str(snapshot_field.get("name") or "")
    element_id = str(snapshot_field.get("id") or "")
    text = str(snapshot_field.get("text") or "") or label or name
    strategies: list[SelectorStrategy] = []
    if label:
        strategies.append(SelectorStrategy("role+label", f'[aria-label="{label}"]'))
    if name:
        strategies.append(SelectorStrategy("name", f'[name="{name}"]'))
    if element_id:
        strategies.append(SelectorStrategy("css", f"#{element_id}"))
        strategies.append(SelectorStrategy("xpath", f"//*[@id='{element_id}']"))
    if text:
        strategies.append(SelectorStrategy("text", f'text="{text}"'))
    return strategies


class PlaybookBuilder:
    """Assembles a playbook from executed, verified actions (V5: validated only)."""

    def __init__(self, ats_family: str) -> None:
        self.ats_family = ats_family
        self._steps: dict[str, Step] = {}
        self._order: list[str] = []

    def record_success(
        self,
        *,
        field: str,
        action: str,
        value: str,
        selector: str,
        selector_type: str,
    ) -> None:
        """Record one verified action; bump the strategy's success counter.

        Call only after V1 passed and the action's V2 read-back succeeded (V5).
        """
        if field not in self._steps:
            self._steps[field] = Step(field=field, action=action, value=value, strategies=[])
            self._order.append(field)
        step = self._steps[field]
        step.action = action
        step.value = value
        for strategy in step.strategies:
            if strategy.type == selector_type and strategy.selector == selector:
                strategy.successes += 1
                return
        step.strategies.append(SelectorStrategy(type=selector_type, selector=selector, successes=1))

    def build(self) -> Playbook:
        """Freeze the playbook; strategies ranked by successes desc (stable ties)."""
        steps = [
            Step(
                field=step.field,
                action=step.action,
                value=step.value,
                strategies=sorted(step.strategies, key=lambda strategy: -strategy.successes),
            )
            for key in self._order
            for step in (self._steps[key],)
        ]
        return Playbook(ats_family=self.ats_family, steps=steps)
