"""Replay executor — fills a form from the stored playbook with zero LLM calls.

Phase 2 mechanics (docs/plan.md): matching ats_family → per-field routing from
the playbook; common free-text from code templates (0 tokens); custom questions
fall through to a caller-provided matcher (Task 10) or are reported unfilled.
Every executed action is V2 read-back verified (specs/validation.md V2); a
failed step is reported with its field and selectors — never skipped silently.
Replay takes no LLMClient, so it cannot produce meter rows by construction.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jobagent.baseline.agent_a import CANONICAL_FIELDS, build_field_index
from jobagent.browser.session import BrowserSession
from jobagent.recorder import PlaybookStore, ats_family
from jobagent.recorder.builder import SelectorStrategy
from jobagent.replay.templates import FreeTextTemplates
from jobagent.validation import ValidationError
from jobagent.validation.verify import verify_readback

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReplayAction:
    """One intent/value entry of the action log — the determinism comparison unit."""

    field: str
    action: str
    value: str
    source: str  # "playbook" | "template" | "matcher"


@dataclass(frozen=True)
class ReplayResult:
    ats_family: str
    actions: tuple[ReplayAction, ...]
    failed: tuple[str, ...]
    unfilled: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.failed and not self.unfilled


class ReplayExecutor:
    """Replays a stored playbook against a live form; never calls an LLM."""

    def __init__(
        self,
        *,
        session: BrowserSession,
        store: PlaybookStore,
        templates: FreeTextTemplates,
        context: Mapping[str, str] | None = None,
        matcher: Callable[[str], str | None] | None = None,
    ) -> None:
        self.session = session
        self.store = store
        self.templates = templates
        self.context = dict(context or {})
        self.matcher = matcher

    # ── DOM read-back (mirrors the V2 reads the recorder's actions were verified with) ──

    def _read(self, entry: dict[str, Any], value: str | None = None) -> str:
        kind = entry["kind"]
        selector = entry["selector"]
        page = self.session.page
        if kind == "radio":
            if value is not None:
                selector = f'{selector}[value="{value}"]'
            return page.evaluate(
                """s => {
                    const el = document.querySelector(s);
                    if (!el || !el.checked) return '';
                    const lab = el.labels && el.labels[0] ? el.labels[0].innerText.trim() : '';
                    return lab || el.value;
                }""",
                selector,
            )
        if kind == "checkbox":
            return page.evaluate(
                "s => { const el = document.querySelector(s); return el && el.checked ? 'checked' : 'unchecked'; }",
                selector,
            )
        if kind == "file":
            basename = Path(str(value)).name if value else ""
            return page.evaluate(
                """arg => {
                    const el = document.querySelector(arg.sel);
                    if (el) return el.value;
                    if (!arg.name) return '';
                    const want = arg.name.toLowerCase();
                    for (const node of document.querySelectorAll('p, span, div, li')) {
                        if (node.children.length === 0) {
                            const t = (node.textContent || '').trim();
                            if (t.toLowerCase().startsWith(want)) return t;
                        }
                    }
                    return '';
                }""",
                {"sel": selector, "name": basename},
            )
        if kind == "select":
            return page.evaluate(
                """s => {
                    const el = document.querySelector(s);
                    if (!el) return '';
                    const opt = el.options[el.selectedIndex];
                    return opt ? (opt.textContent || '').trim() : '';
                }""",
                selector,
            )
        return page.evaluate("s => { const el = document.querySelector(s); return el ? el.value : ''; }", selector)

    @staticmethod
    def _kind_for(key: str) -> str:
        path = CANONICAL_FIELDS.get(key.lower())
        return "phone" if path == ("standard", "phone") else "text"

    # ── execution ─────────────────────────────────────────────────────────

    def _execute_and_verify(self, field: str, action: str, value: str, entry: dict[str, Any], selector: str) -> None:
        page = self.session.page
        kind = entry["kind"]
        if action == "fill_text":
            page.fill(selector, str(value))
            verify_readback(
                action_type="fill_text",
                intended=str(value),
                actual=self._read(entry),
                kind=self._kind_for(field),
            )
        elif action == "upload_file":
            page.set_input_files(selector, str(value), timeout=10_000)
            verify_readback(action_type="upload_file", intended=str(value), actual=self._read(entry, str(value)))
        elif action == "select_option":
            if str(value) in entry.get("options", []):
                page.select_option(selector, label=str(value))
            else:
                page.select_option(selector, value=str(value))
            verify_readback(action_type="select_option", intended=str(value), actual=self._read(entry))
        elif action in ("check", "uncheck"):
            if kind == "radio":
                if action != "check":
                    raise ValidationError("V2", f"{field}: uncheck is not valid for a radio group")
                page.check(selector, timeout=5_000)
                # compare in the recorded convention: label if the value looks like one, else raw value
                actual_label = self._read(entry, str(value))
                labels = [str(label) for label in entry.get("labels", [])]
                actual = actual_label if str(value) in labels else self._raw_radio_value(selector)
                verify_readback(action_type="select_option", intended=str(value), actual=actual)
            elif kind == "checkbox":
                if action == "check":
                    page.check(selector)
                    verify_readback(action_type="check", intended="checked", actual=self._read(entry))
                else:
                    page.uncheck(selector)
                    verify_readback(action_type="check", intended="unchecked", actual=self._read(entry))
            else:
                raise ValidationError("V2", f"{field}: {action} is not valid for a {kind} field")
        else:
            raise ValidationError("V2", f"{field}: replay does not execute action {action!r}")

    def _raw_radio_value(self, selector: str) -> str:
        return self.session.page.evaluate(
            "s => { const el = document.querySelector(s); return el && el.checked ? el.value : ''; }",
            selector,
        )

    # ── routing ───────────────────────────────────────────────────────────

    @staticmethod
    def _resolve_strategies(page: Any, strategies: list[SelectorStrategy]) -> SelectorStrategy | None:
        """First recorded strategy that matches the page (promotion already ranked them)."""
        for strategy in strategies:
            try:
                if page.locator(strategy.selector).count() > 0:
                    return strategy
            except Exception:  # noqa: BLE001 — a malformed selector falls through to the next candidate
                continue
        return None

    @staticmethod
    def _match_entry(step_field: str, index: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
        """Per-field routing: exact key match, then name/id tolerance."""
        if step_field in index:
            return index[step_field]
        for entry in index.values():
            if step_field in (entry.get("name"), entry.get("id")) or step_field in (entry.get("ids") or []):
                return entry
        return None

    # ── the run ───────────────────────────────────────────────────────────

    def run(self, url: str) -> ReplayResult:
        """Fill the form from the playbook + templates; return the action log."""
        self.session.goto(url)
        snapshot = self.session.snapshot()
        family = ats_family(url, snapshot)
        playbook = self.store.load(family)
        if playbook is None:
            return ReplayResult(family, (), (f"no playbook for ats_family {family!r}",), ())

        keys, index = build_field_index(snapshot)
        actions: list[ReplayAction] = []
        failed: list[str] = []
        filled: set[str] = set()

        for step in playbook.steps:
            if step.action == "click":
                continue  # replay is fill-only: Submit handling stays with the run drivers
            entry = self._match_entry(step.field, index)
            if entry is None:
                continue  # field not on this form — per-field routing, playbook may be a superset
            strategy = self._resolve_strategies(self.session.page, step.strategies)
            if strategy is None:
                selectors = ", ".join(s.selector for s in step.strategies) or "(none recorded)"
                failed.append(f"{step.field}: no recorded selector matched [{selectors}]")
                continue
            try:
                self._execute_and_verify(step.field, step.action, step.value, entry, strategy.selector)
            except Exception as exc:  # noqa: BLE001 — reported per field, the run continues
                logger.warning("replay failed for %r: %s", step.field, exc)
                failed.append(f"{step.field} (via {strategy.selector!r}): {exc}")
                continue
            filled.add(step.field)
            actions.append(ReplayAction(step.field, step.action, step.value, "playbook"))

        # remaining required fields: code template → caller's matcher → honest report
        for key in keys:
            if key in filled or key not in index:
                continue
            entry = index[key]
            if not entry.get("required") or entry["kind"] != "text":
                continue
            answer = self.templates.answer_for(key, self.context)
            source = "template"
            if answer is None and self.matcher is not None:
                answer = self.matcher(key)
                source = "matcher"
            if answer is None:
                continue  # reported below
            selector = entry["selector"]
            try:
                self._execute_and_verify(key, "fill_text", str(answer), entry, selector)
            except Exception as exc:  # noqa: BLE001
                logger.warning("replay failed for %r: %s", key, exc)
                failed.append(f"{key} (via {selector!r}): {exc}")
                continue
            filled.add(key)
            actions.append(ReplayAction(key, "fill_text", str(answer), source))

        unfilled = tuple(key for key in keys if key in index and index[key].get("required") and key not in filled)
        return ReplayResult(family, tuple(actions), tuple(failed), unfilled)
