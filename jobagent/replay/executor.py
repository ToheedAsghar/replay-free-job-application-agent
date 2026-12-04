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
from typing import Any

from jobagent.baseline.agent_a import build_field_index
from jobagent.browser.dom import esc, kind_for, radio_label, read_field, resolve_radio_value
from jobagent.browser.session import BrowserSession
from jobagent.matcher.mapping import forbidden_options_for, map_value_to_option
from jobagent.matcher.matcher import DEFAULT_THRESHOLD
from jobagent.matcher.normalize import similarity
from jobagent.recorder import PlaybookStore, ats_family
from jobagent.recorder.builder import SelectorStrategy, _xpath_literal
from jobagent.replay.templates import FreeTextTemplates
from jobagent.validation import ValidationError
from jobagent.validation.retry import RunLimitExceeded
from jobagent.validation.verify import verify_readback

logger = logging.getLogger(__name__)

# Rung (b)(ii) fuzzy candidates: every label text + control aria-label on the page
# (the same sources snapshot labelFor reads), deduped, whitespace-collapsed.
_COLLECT_LABELS_JS = """() => {
  const out = [];
  document.querySelectorAll('label').forEach((l) => {
    const t = (l.innerText || '').replace(/\\s+/g, ' ').trim();
    if (t) out.push(t);
  });
  document.querySelectorAll('input[aria-label], select[aria-label], textarea[aria-label]').forEach((el) => {
    const t = (el.getAttribute('aria-label') || '').trim();
    if (t) out.push(t);
  });
  return Array.from(new Set(out));
}"""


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

    # ── execution ─────────────────────────────────────────────────────────

    def _verify_only(self, field: str, action: str, value: str, entry: dict[str, Any]) -> None:
        """V2 compare half — also used by the final re-read pass."""
        kind = entry["kind"]
        if action == "fill_text":
            verify_readback(
                action_type="fill_text",
                intended=str(value),
                actual=read_field(self.session.page, entry),
                kind=kind_for(field),
            )
        elif action == "upload_file":
            verify_readback(
                action_type="upload_file",
                intended=str(value),
                actual=read_field(self.session.page, entry, str(value)),
            )
        elif action == "select_option":
            verify_readback(
                action_type="select_option",
                intended=str(value),
                actual=read_field(self.session.page, entry),
            )
        elif action == "check" and kind == "radio":
            resolved = resolve_radio_value(entry, str(value))
            verify_readback(
                action_type="select_option",
                intended=radio_label(entry, resolved),
                actual=read_field(self.session.page, entry, resolved),
            )
        elif action == "check":
            verify_readback(action_type="check", intended="checked", actual=read_field(self.session.page, entry))
        elif action == "uncheck":
            verify_readback(action_type="check", intended="unchecked", actual=read_field(self.session.page, entry))

    def _await_upload_value(self, entry: dict[str, Any], value: str, timeout_ms: int = 5_000) -> None:
        """Wait for an upload's read-back to become non-empty before V2 compares.

        Greenhouse re-renders right after selection: the file input detaches, then the
        same node re-attaches carrying `C:\\fakepath\\...` (observed on the affirm form).
        This is a bounded page-settle wait — never an AI retry (V4 does not apply).
        A genuine upload failure stays empty and fails V2 honestly after the timeout.
        """
        page = self.session.page
        waited = 0
        while True:
            if read_field(page, entry, value).strip():
                return
            if waited >= timeout_ms:
                return  # genuine failure — _verify_only reads read_field next and fails V2 honestly
            page.wait_for_timeout(100)
            waited += 100

    def _execute_and_verify(self, field: str, action: str, value: str, entry: dict[str, Any], selector: str) -> None:
        page = self.session.page
        kind = entry["kind"]
        if action == "fill_text":
            page.fill(selector, str(value))
        elif action == "upload_file":
            page.set_input_files(selector, str(value), timeout=10_000)
            self._await_upload_value(entry, str(value))
        elif action == "select_option":
            if str(value) in entry.get("options", []):
                page.select_option(selector, label=str(value))
            else:
                page.select_option(selector, value=str(value))
        elif action == "check" and kind == "radio":
            # group-level by nature: scope the FRESH snapshot entry by the resolved option
            resolved = resolve_radio_value(entry, str(value))
            option_selector = f'{entry["selector"]}[value="{esc(resolved)}"]'
            if page.locator(option_selector).count() != 1:
                raise ValidationError("V2", f"{field}: radio option {resolved!r} is missing or ambiguous")
            page.check(option_selector, timeout=5_000)
        elif action == "check":
            if kind != "checkbox":
                raise ValidationError("V2", f"{field}: check is not valid for a {kind} field")
            page.check(selector)
        elif action == "uncheck":
            if kind != "checkbox":
                raise ValidationError("V2", f"{field}: uncheck is not valid for a {kind} field")
            page.uncheck(selector)
        else:
            raise ValidationError("V2", f"{field}: replay does not execute action {action!r}")
        self._verify_only(field, action, value, entry)

    # ── routing ───────────────────────────────────────────────────────────

    @staticmethod
    def _same_element(page: Any, selector_a: str, selector_b: str) -> bool:
        """True when both selectors resolve to exactly one element and it is the same."""
        try:
            loc_a, loc_b = page.locator(selector_a), page.locator(selector_b)
            if loc_a.count() != 1 or loc_b.count() != 1:
                return False
            # short timeout: count() above already proved presence — if the node
            # detaches in between, fail the comparison instead of stalling 30s
            return bool(
                page.evaluate(
                    "([a, b]) => a === b",
                    [loc_a.element_handle(timeout=1_000), loc_b.element_handle(timeout=1_000)],
                )
            )
        except Exception:  # noqa: BLE001 — a malformed selector can never be "the same element"
            return False

    @staticmethod
    def _resolve_strategies(
        page: Any, strategies: list[SelectorStrategy], anchor: str = ""
    ) -> tuple[SelectorStrategy | None, bool]:
        """First recorded strategy that matches the page AND the anchor element.

        Returns (strategy, stale_seen). A strategy resolving to a different element
        than the matched entry (`anchor`) is a stale learn-time recording — key drift
        across snapshots (a transiently detached sibling re-labels keys) can point a
        step at a SIBLING input; executing it would fill the wrong field while V2
        verifies another. Such strategies are rejected and `stale_seen` is set so the
        caller can fall back to the entry's own selector.
        """
        stale_seen = False
        anchor_ok = False
        try:
            anchor_ok = bool(anchor) and page.locator(anchor).count() == 1
        except Exception:  # noqa: BLE001 — an unresolvable anchor can neither confirm nor deny
            anchor_ok = False
        for strategy in strategies:
            try:
                # exactly one match: an ambiguous selector would hit Playwright's
                # strict mode on execute, so fall through to the next candidate
                if page.locator(strategy.selector).count() != 1:
                    continue
                if anchor_ok and not ReplayExecutor._same_element(page, strategy.selector, anchor):
                    stale_seen = True  # resolves — but to a different field (the drift the exit check found)
                    continue
            except Exception:  # noqa: BLE001 — a malformed selector falls through to the next candidate
                continue
            return strategy, False
        return None, stale_seen

    @staticmethod
    def _label_text_xpath(text: str) -> str:
        """XPath union for a label/aria text: `@for` → control, implicit wrap, aria-label.

        All three arms name the same text snapshot labelFor would record, so a
        re-locate here stays consistent with how the index key was derived.
        """
        lit = _xpath_literal(text)
        node = "*[self::input or self::select or self::textarea]"
        return " | ".join(
            [
                f"//{node}[@id = //label[normalize-space()={lit}]/@for]",
                f"//label[normalize-space()={lit}]/descendant::{node}",
                f"//{node}[@aria-label={lit}]",
            ]
        )

    @staticmethod
    def _relocate_by_label(page: Any, field_label: str) -> str | None:
        """Rung (b)(ii): label/aria re-locate — exact arms, then rapidfuzz ≥ 0.82.

        Exact first (the step's own field text through the three arms), then page
        labels/aria-labels scored with the V7-tuned threshold, best score first
        (ties broken by text for determinism). A candidate must resolve to exactly
        one element — ≥2 is rejected (own-uniqueness; see `_relocate`).
        """
        if not field_label:
            return None
        exact = ReplayExecutor._label_text_xpath(field_label)
        try:
            if page.locator(exact).count() == 1:
                return exact
        except Exception:  # noqa: BLE001 — a malformed arm falls through to fuzzy
            pass
        try:
            texts = page.evaluate(_COLLECT_LABELS_JS)
        except Exception:  # noqa: BLE001 — no labels collected → no candidates
            return None
        ranked = sorted(
            ((similarity(field_label, text), text) for text in texts if text and text != field_label),
            key=lambda pair: (-pair[0], pair[1]),
        )
        for score, text in ranked:
            if score < DEFAULT_THRESHOLD:
                break  # sorted best-first: nothing later can re-enter the range
            candidate = ReplayExecutor._label_text_xpath(text)
            try:
                if page.locator(candidate).count() == 1:
                    return candidate
            except Exception:  # noqa: BLE001 — malformed candidate → try the next
                continue
        return None

    @staticmethod
    def _relocate(page: Any, anchor: str, field_label: str) -> str | None:
        """Rung (b): deterministic re-locate, zero LLM calls.

        (i) the entry's own fresh-snapshot selector when it resolves to exactly one
        element — the entry wins (PR #19): a unique anchor short-circuits here, so
        no later candidate can displace it. (ii) label/aria text from the playbook
        step's field (`_relocate_by_label`). (ii) runs only when the anchor is
        absent or ambiguous (`count() != 1`); there the same-element check cannot
        compare, so it applies its own uniqueness rule: the candidate must resolve
        to exactly one element, ≥2 is rejected — never silently against an
        ambiguous anchor.
        """
        # (i) the entry's own fresh-snapshot selector
        if anchor:
            try:
                if page.locator(anchor).count() == 1:
                    return anchor
            except Exception:  # noqa: BLE001 — a malformed anchor falls through to (ii)
                pass
        # (ii) label/aria text from the playbook step's field
        return ReplayExecutor._relocate_by_label(page, field_label)

    @staticmethod
    def _match_entry(step_field: str, index: dict[str, dict[str, Any]]) -> tuple[str, dict[str, Any]] | None:
        """Per-field routing: exact key match, then name/id tolerance.

        Returns the PAGE's key with the entry — filled-tracking must use the
        matched key, not the playbook's, or the fall-through loop double-fills
        or reports a filled field as unfilled.
        """
        if step_field in index:
            return step_field, index[step_field]
        for key, entry in index.items():
            if step_field in (entry.get("name"), entry.get("id")) or step_field in (entry.get("ids") or []):
                return key, entry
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
            match = self._match_entry(step.field, index)
            if match is None:
                continue  # field not on this form — per-field routing, playbook may be a superset
            matched_key, entry = match
            if entry["kind"] == "radio":
                # group-level by nature (strict mode would reject it): the fresh
                # snapshot entry + resolved option is the locator, not the recording
                selector = entry["selector"]
            else:
                # anchor: strategies must resolve to THE MATCHED ENTRY's element —
                # a recorded selector landing on a sibling input (learn-time key
                # drift) would fill the wrong field while V2 verifies another
                anchor = str(entry.get("selector") or "")
                strategy, stale = self._resolve_strategies(self.session.page, step.strategies, anchor=anchor)
                if strategy is not None:
                    selector = strategy.selector
                else:
                    # rung (b): deterministic re-locate — entry selector, then label/aria text
                    selector = self._relocate(self.session.page, anchor, step.field)
                    if selector is None:
                        selectors = ", ".join(s.selector for s in step.strategies) or "(none recorded)"
                        failed.append(f"{matched_key}: no recorded selector matched [{selectors}]")
                        continue
                    logger.warning(
                        "heal: re-located %r via %s (%s%s)",
                        matched_key,
                        "entry selector" if selector == anchor else "label/aria re-locate",
                        selector,
                        "; recorded strategies were stale" if stale else "",
                    )
            try:
                self._execute_and_verify(matched_key, step.action, step.value, entry, selector)
            except Exception as exc:  # noqa: BLE001 — reported per field, the run continues
                logger.warning("replay failed for %r: %s", matched_key, exc)
                failed.append(f"{matched_key} (via {selector!r}): {exc}")
                continue
            filled.add(matched_key)  # the PAGE's key — see _match_entry
            actions.append(ReplayAction(matched_key, step.action, step.value, "playbook"))

        # remaining required fields: code template (text) → caller's matcher → honest
        # report. Widened for Task 10: select/radio/checkbox route through the matcher
        # with value→option mapping (V7) applied before execution.
        for key in keys:
            if key in filled or key not in index:
                continue
            entry = index[key]
            if not entry.get("required") or entry["kind"] not in ("text", "select", "radio", "checkbox"):
                continue
            kind = entry["kind"]
            answer = self.templates.answer_for(key, self.context) if kind == "text" else None
            source = "template"
            if answer is None and self.matcher is not None:
                try:
                    answer = self.matcher(key)
                except RunLimitExceeded:
                    raise  # V8: a run limit stops the whole run, it is not a field failure
                except Exception as exc:  # noqa: BLE001 — V4-exhausted AI answer: fail THIS field, keep the run
                    logger.warning("matcher failed for %r: %s", key, exc)
                    failed.append(f"{key}: {exc}")
                    continue
                source = "matcher"
            if answer is None:
                continue  # reported below
            action = "fill_text"
            if kind == "select":
                action = "select_option"
                mapped = map_value_to_option(
                    str(answer), entry.get("options", []), forbidden=forbidden_options_for(key)
                )
                if mapped is None:
                    failed.append(f"{key}: value {answer!r} maps to no option (V7 guards/threshold)")
                    continue
                answer = mapped
            elif kind == "radio":
                action = "check"
                mapped = map_value_to_option(
                    str(answer),
                    [str(label) for label in entry.get("labels", [])],
                    forbidden=forbidden_options_for(key),
                )
                if mapped is None:
                    failed.append(f"{key}: value {answer!r} maps to no option (V7 guards/threshold)")
                    continue
                answer = mapped
            elif kind == "checkbox":
                normalized_answer = str(answer).strip().casefold()
                if normalized_answer in {"yes", "true", "1", "checked", "y"}:
                    action = "check"
                elif normalized_answer in {"no", "false", "0", "unchecked", "n"}:
                    action = "uncheck"
                else:
                    failed.append(f"{key}: value {answer!r} is not a check/uncheck answer (V7 mapping)")
                    continue
            selector = entry["selector"]
            try:
                self._execute_and_verify(key, action, str(answer), entry, selector)
            except Exception as exc:  # noqa: BLE001
                logger.warning("replay failed for %r: %s", key, exc)
                failed.append(f"{key} (via {selector!r}): {exc}")
                continue
            filled.add(key)
            actions.append(ReplayAction(key, action, str(answer), source))

        # final V2 re-read of every filled field — catches page-side overwrites
        # (e.g. auto-fill clobbering earlier fields after an upload)
        for action in actions:
            entry = index.get(action.field)
            if entry is None:
                continue
            try:
                self._verify_only(action.field, action.action, action.value, entry)
            except Exception as exc:  # noqa: BLE001
                logger.warning("final read-back failed for %r: %s", action.field, exc)
                failed.append(f"{action.field}: final read-back failed — {exc}")

        unfilled = tuple(key for key in keys if key in index and index[key].get("required") and key not in filled)
        return ReplayResult(family, tuple(actions), tuple(failed), unfilled)
