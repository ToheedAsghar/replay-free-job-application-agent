"""Replay executor — fills a form from the stored playbook with zero LLM calls.

Phase 2 mechanics (docs/plan.md): matching ats_family → per-field routing from
the playbook; common free-text from code templates (0 tokens); custom questions
fall through to a caller-provided matcher (Task 10) or are reported unfilled.
Every executed action is V2 read-back verified (specs/validation.md V2); a
failed step is reported with its field and selectors — never skipped silently.
Rung (b): a missed/stale strategy heals deterministically (entry selector →
label/aria arms → rapidfuzz ≥ 0.82), logged as a heal. Rung (c): ONE repair
call (caller-injected, metered elsewhere) may map and re-key broken steps —
validated (V1-analog locator check, V6, sibling guard) and patched only after
V2 passes (V5). The executor constructs no API client of its own, so meter rows
can only come from the callables a caller injects; without them a run is
zero-token by construction. When a RunGuard is injected, every AI entry point
is budget-checked and every executed fill is counted (V8) — not just repairs.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from jobagent.baseline.agent_a import _field_is_sensitive, _llm_visible_snapshot, _sensitive_key, build_field_index
from jobagent.browser import combobox
from jobagent.browser.dom import esc, kind_for, radio_label, read_field, resolve_radio_value
from jobagent.browser.session import BrowserSession
from jobagent.config import profile_fingerprint, profile_resume
from jobagent.matcher.mapping import forbidden_options_for, map_value_to_option
from jobagent.matcher.matcher import DEFAULT_THRESHOLD
from jobagent.matcher.normalize import similarity
from jobagent.recorder import Playbook, PlaybookStore, Step, ats_family
from jobagent.recorder.builder import SelectorStrategy, _xpath_literal
from jobagent.replay.templates import FreeTextTemplates
from jobagent.validation import ValidationError
from jobagent.validation.retry import RunGuard, RunLimitExceeded
from jobagent.validation.verify import verify_readback

logger = logging.getLogger(__name__)

# Fields the fall-through may answer via template/matcher/ask. Anything else
# (file, button, …) is unaskable — a repair candidate instead when a playbook
# step of compatible action kind exists (label drift).
_ANSWERABLE_KINDS = frozenset({"text", "select", "radio", "checkbox"})

# Playbook action → index entry kinds it can drive (T2 pairing + response check).
_ACTION_KINDS: dict[str, frozenset[str]] = {
    "fill_text": frozenset({"text"}),
    "select_option": frozenset({"select", "combobox"}),
    "check": frozenset({"radio", "checkbox"}),
    "uncheck": frozenset({"checkbox"}),
    "upload_file": frozenset({"file"}),
}

# Label-drift pairing threshold between a playbook step's field and a page key.
# Looser than DEFAULT_THRESHOLD (0.82 — re-locating a field by its OWN label text
# must be near-exact): a learned step's key may have drifted substantially
# ("Full name" → "Given name" scores 0.615), while superset noise stays clear
# of it ("Company" → "What is your favorite color?" scores 0.235).
_PAIR_THRESHOLD = 0.5


def _compatible(action: str, kind: str) -> bool:
    """True when a playbook action can drive this field kind (label-drift pairing)."""
    return kind in _ACTION_KINDS.get(action, frozenset())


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


# The final read-back waits this long first, so a page that went quiet and THEN reset (which the
# network settle cannot see) has had time to show it. A heuristic window: a reset later than this
# is not caught. On the real Affirm form the reset came before the page went quiet.
HOLD_MS = 500


@dataclass(frozen=True)
class ReplayAction:
    """One intent/value entry of the action log — the determinism comparison unit."""

    field: str
    action: str
    value: str
    source: str  # "playbook" | "template" | "matcher" | dropdowns with no step: "profile" | "saved" | "asked"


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
    """Replays a stored playbook against a live form; LLM use is caller-injected.

    The executor itself never constructs an LLM client — meter rows can only come
    from the callables a caller injects (`matcher`, `ask_matcher`, `repair`), so a
    run without them is zero-token by construction. Ordering matters (rung c):
    deterministic paths first (rungs a+b, templates, matcher with ask disabled),
    then ONE repair call, and only fields still unfilled with **no** label-similar
    playbook candidate (≥ `_PAIR_THRESHOLD` — bare kind compatibility is superset
    noise) reach `ask_matcher` — a renamed learned field is repaired and re-keyed,
    never re-asked as new.
    """

    def __init__(
        self,
        *,
        session: BrowserSession,
        store: PlaybookStore,
        templates: FreeTextTemplates,
        profile: dict[str, Any],
        context: Mapping[str, str] | None = None,
        matcher: Callable[[str], str | None] | None = None,
        ask_matcher: Callable[[str], str | None] | None = None,
        repair: Callable[[dict[str, Any]], list[dict[str, str]]] | None = None,
        guard: RunGuard | None = None,
        ask_option: Callable[[str, list[str], str | None], str | None] | None = None,
    ) -> None:
        self.session = session
        self.store = store
        self.templates = templates
        self.context = dict(context or {})
        self.matcher = matcher
        self.ask_matcher = ask_matcher
        self.repair = repair
        self.guard = guard
        self.ask_option = ask_option  # Task 37: one bounded call for a non-sensitive dropdown (caller-metered)
        self.profile = profile  # custom dropdowns with no recorded step are answered from it, by code
        self.profile_id = profile_fingerprint(profile)
        self.resume = profile_resume(profile)  # the only file replay ever uploads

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

    def _wiped_after_hold(
        self, actions: list[ReplayAction], index: dict[str, dict[str, Any]]
    ) -> list[tuple[ReplayAction, Exception]]:
        """Hold HOLD_MS, then re-read every filled field: the ones the page did not keep, with the error."""
        self.session.page.wait_for_timeout(HOLD_MS)
        unheld = []
        for action in actions:
            entry = index.get(action.field)
            if entry is None:
                continue
            try:
                self._verify_only(action.field, action.action, action.value, entry)
            except Exception as exc:  # noqa: BLE001
                unheld.append((action, exc))
        return unheld

    def _value_for(self, step: Step) -> str:
        """The value to replay: recorded, except uploads, which are always the current resume."""
        if step.action != "upload_file":
            return step.value
        if self.resume is None:
            raise ValidationError("V1", "the profile names no resume — nothing may be uploaded")
        return str(self.resume)

    def _execute_and_verify(self, field: str, action: str, value: str, entry: dict[str, Any], selector: str) -> None:
        if self.guard is not None:
            self.guard.note_action()  # V8: EVERY executed fill counts, not only repaired ones
        page = self.session.page
        kind = entry["kind"]
        if action == "fill_text":
            page.fill(selector, str(value))
        elif action == "upload_file":
            page.set_input_files(selector, str(value), timeout=10_000)
            self._await_upload_value(entry, str(value))
        elif action == "select_option" and kind == "combobox":
            combobox.select(page, {**entry, "selector": selector}, str(value))  # V1: live options only
        elif action == "select_option":
            if str(value) in entry.get("options", []):
                page.select_option(selector, label=str(value))
            else:
                page.select_option(selector, value=str(value))
        elif action == "check" and kind == "radio":
            # group-level by nature: scope the LOCATOR THIS CALL EXERCISES (the
            # fresh snapshot entry normally; a repair replacement's validated
            # selector) by the resolved option — never a locator validation ignored
            resolved = resolve_radio_value(entry, str(value))
            option_selector = f'{selector}[value="{esc(resolved)}"]'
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
        # buttons are never a fill/upload/check target: a break that leaves button text
        # unchanged (hard break: "Attach" button vs the "Attach (v2)" file field) would
        # otherwise route a learned field step onto an unrelated button key
        fields = {key: entry for key, entry in index.items() if entry.get("kind") != "button"}
        if step_field in fields:
            return step_field, fields[step_field]
        for key, entry in fields.items():
            if step_field in (entry.get("name"), entry.get("id")) or step_field in (entry.get("ids") or []):
                return key, entry
        return None

    # ── fall-through + rung (c) helpers ────────────────────────────────────

    def _apply_answer(
        self,
        key: str,
        entry: dict[str, Any],
        answer: str,
        source: str,
        filled: set[str],
        actions: list[ReplayAction],
        failed: list[str],
    ) -> bool:
        """Map an answered value onto this field's action (V7) and execute it (V2).

        Returns True on success. Mapping/execution failures append to `failed`
        (the field is reported, never skipped silently).
        """
        kind = entry["kind"]
        action = "fill_text"
        mapped: Any = answer
        if kind == "select":
            action = "select_option"
            mapped = map_value_to_option(str(answer), entry.get("options", []), forbidden=forbidden_options_for(key))
            if mapped is None:
                failed.append(f"{key}: value {answer!r} maps to no option (V7 guards/threshold)")
                return False
        elif kind == "radio":
            action = "check"
            mapped = map_value_to_option(
                str(answer),
                [str(label) for label in entry.get("labels", [])],
                forbidden=forbidden_options_for(key),
            )
            if mapped is None:
                failed.append(f"{key}: value {answer!r} maps to no option (V7 guards/threshold)")
                return False
        elif kind == "checkbox":
            normalized_answer = str(answer).strip().casefold()
            if normalized_answer in {"yes", "true", "1", "checked", "y"}:
                action = "check"
            elif normalized_answer in {"no", "false", "0", "unchecked", "n"}:
                action = "uncheck"
            else:
                failed.append(f"{key}: value {answer!r} is not a check/uncheck answer (V7 mapping)")
                return False
        selector = entry["selector"]
        try:
            self._execute_and_verify(key, action, str(mapped), entry, selector)
        except RunLimitExceeded:
            raise  # V8: a run limit stops the whole run, it is not a field failure
        except Exception as exc:  # noqa: BLE001
            logger.warning("replay failed for %r: %s", key, exc)
            failed.append(f"{key} (via {selector!r}): {exc}")
            return False
        filled.add(key)
        actions.append(ReplayAction(key, action, str(mapped), source))
        return True

    @staticmethod
    def _has_playbook_candidate(
        key: str, entry: dict[str, Any], matched_keys: set[str], unmatched_steps: list[Step]
    ) -> bool:
        """A playbook step could fill this field: matched this run (T1), or an
        unmatched step whose own field label has drifted onto THIS key —
        kind-compatible AND similarity ≥ `_PAIR_THRESHOLD`. Bare kind
        compatibility is superset noise (an off-form "Company" step must not
        gate "Favorite color" out of the ask pass), and an exclusive 1×1 claim
        is too weak to withhold the ask fallback — a lone dissimilar step never
        gates. Such a field is a learned field, never a 'new question'."""
        if key in matched_keys:
            return True
        return any(
            _compatible(step.action, entry["kind"]) and similarity(step.field, key) >= _PAIR_THRESHOLD
            for step in unmatched_steps
        )

    def _repair_pass(
        self,
        *,
        snapshot: dict[str, Any],
        playbook: Playbook,
        keys: list[str],
        index: dict[str, dict[str, Any]],
        filled: set[str],
        actions: list[ReplayAction],
        failed: list[str],
        failed_keys: set[str],
        matched_keys: set[str],
        unmatched_steps: list[Step],
        locator_failed: list[tuple[str, Step, str]],
        order: dict[str, int],
    ) -> None:
        """Rung (c): ONE metered repair call per run, then validate + apply.

        Triggers: T1 = matched step that survived (a)+(b) with no unique locator;
        T2 = a required/unaskable field left unfilled while an unmatched playbook
        step plausibly drives it — label similarity ≥ `_PAIR_THRESHOLD`, or an
        unambiguous sole claim (kind compatibility alone is superset noise), and
        never a key T1 already claimed this run. Every replacement is validated
        (V1-analog locator check, V6, kind compatibility) and executed; only after
        the locator check AND V2 pass is the playbook patched and saved (V5 — a
        rejected replacement never touches the store). Never retried.
        """
        known: dict[str, str] = {}  # T1: step field → page key (mapping already known)
        steps_payload: list[dict[str, str]] = []
        steps_by_field: dict[str, Step] = {}
        for matched_key, step, reason in locator_failed:
            if matched_key in filled or matched_key in failed_keys:
                continue
            known[step.field] = matched_key
            steps_by_field[step.field] = step
            steps_payload.append(
                {
                    "field": step.field,
                    "action": step.action,
                    "failure": reason,
                    "previous_selectors": [strategy.selector for strategy in step.strategies],
                }
            )
        # Offered fields: still-unfilled page keys a replacement may target —
        # never keys T1 already claimed this run (matched/locator-failed), never
        # failed keys, never buttons or sensitive keys (V6: never even offered).
        fields = [
            key
            for key in keys
            if key in index
            and key not in filled
            and key not in failed_keys
            and key not in matched_keys
            and index[key]["kind"] not in {"button", "combobox"}  # a custom dropdown is filled by code, never offered
            and _sensitive_key(key) is None
        ]
        # T2 targets narrow the offer to required/unaskable fields (label drift).
        eligible = [key for key in fields if index[key].get("required") or index[key]["kind"] not in _ANSWERABLE_KINDS]
        for step in unmatched_steps:
            if step.field in steps_by_field:
                continue
            # T2 pairing: the step must plausibly drive one still-unfilled
            # required/unaskable field — label similarity (≥ _PAIR_THRESHOLD), or
            # an unambiguous sole claim (this step × that field are each other's
            # only candidate) the AI may still decline. Bare kind compatibility
            # is superset noise: an off-form "Company" step must never pair with
            # (or gate) "favorite color".
            targets = [key for key in eligible if _compatible(step.action, index[key]["kind"])]
            if not targets:
                continue
            if not any(similarity(step.field, key) >= _PAIR_THRESHOLD for key in targets):
                sole = targets[0] if len(targets) == 1 else None
                if sole is None or any(
                    other is not step and _compatible(other.action, index[sole]["kind"]) for other in unmatched_steps
                ):
                    continue  # no label evidence and the claim is ambiguous — superset noise
            steps_by_field[step.field] = step
            steps_payload.append(
                {
                    "field": step.field,
                    "action": step.action,
                    "failure": "label drift: no page field matches this step's field",
                    "previous_selectors": [strategy.selector for strategy in step.strategies],
                }
            )
        if not steps_payload:
            return

        payload = {
            "snapshot": _llm_visible_snapshot(snapshot),
            "steps": steps_payload,
            "fields": fields,
        }
        if self.guard is not None:
            self.guard.check_budget()  # V8: token/$ caps bound the call like any AI call
        try:
            replacements = self.repair(payload)
        except RunLimitExceeded:
            raise  # V8: a run limit stops the whole run
        except Exception as exc:  # noqa: BLE001 — one failed call must not crash the run
            logger.warning("repair call failed: %s", exc)
            replacements = []
        if not isinstance(replacements, list):
            replacements = []
        # T1 first (stable sort keeps response order within each group): a known
        # step→matched-key mapping is applied before any T2 mapping the AI
        # listed earlier, so response order can never let T2 claim T1's key first.
        replacements = [rep for rep in replacements if isinstance(rep, Mapping)]
        replacements.sort(key=lambda rep: 0 if str(rep.get("step_field") or "") in known else 1)

        done: set[str] = set()
        patched = False
        for rep in replacements:
            step_field = str(rep.get("step_field") or "")
            page_key = str(rep.get("page_key") or "")
            selector = str(rep.get("selector") or "")
            if step_field in done:
                continue  # one replacement per step — no generic retry (V4 untouched)
            done.add(step_field)
            step = steps_by_field.get(step_field)
            if step is None:
                logger.warning("repair rejected: %r is not a failed step", step_field)
                continue
            if step_field in known:
                page_key = known[step_field]  # T1: the mapping is known, never the AI's
            entry = index.get(page_key)
            # V6: a replacement naming a sensitive field is rejected before use,
            # exactly as if it failed V1 — never executed, never persisted. Checked
            # first so a sensitive target is always refused AS V6, never as some
            # incidental gate below.
            if (
                _sensitive_key(step_field)
                or _sensitive_key(page_key)
                or (entry is not None and _field_is_sensitive(entry))
            ):
                logger.warning("repair rejected (V6): %r → %r names a sensitive field", step_field, page_key)
                continue
            if step_field not in known and page_key not in fields:
                logger.warning("repair rejected: page key %r was not offered", page_key)
                continue
            if entry is None:
                logger.warning("repair rejected: %r is not a page field", page_key)
                continue
            if page_key in filled:
                logger.warning("repair rejected: %r is already filled", page_key)
                continue
            if not _compatible(step.action, entry["kind"]):
                logger.warning("repair rejected: %s cannot drive %s field %r", step.action, entry["kind"], page_key)
                continue
            if not self._replacement_locates(page_key, entry, selector):
                continue
            if entry["kind"] == "radio":
                # the validated group is the locator this repair exercises —
                # point the fresh-snapshot entry at it so V2 read-back (and the
                # final re-read) verify the group that was actually checked
                entry["selector"] = selector
            try:
                value = self._value_for(step)
                self._execute_and_verify(page_key, step.action, value, entry, selector)
            except RunLimitExceeded:
                raise
            except Exception as exc:  # noqa: BLE001 — reported per field, the run continues
                logger.warning("repair execution failed for %r: %s", page_key, exc)
                failed.append(f"{page_key} (via {selector!r}): {exc}")
                failed_keys.add(page_key)
                continue
            filled.add(page_key)
            actions.append(ReplayAction(page_key, step.action, value, "playbook"))
            order.setdefault(page_key, next(i for i, candidate in enumerate(playbook.steps) if candidate is step))
            # placed — the step is no longer an unmatched candidate, so it can no
            # longer gate a genuinely new question out of the ask pass
            unmatched_steps[:] = [candidate for candidate in unmatched_steps if candidate is not step]
            # V5: patch only after the locator check AND V2 passed
            if step.field != page_key:
                # re-key (label drift) — keep the old name so a form that still uses it replays too
                if step.field not in step.aliases:
                    step.aliases.append(step.field)
                step.field = page_key
                step.aliases = [alias for alias in step.aliases if alias != page_key]
            for strategy in step.strategies:
                if strategy.selector == selector:
                    strategy.successes += 1
                    break
            else:
                step.strategies.append(
                    SelectorStrategy(
                        type="xpath" if selector.startswith(("//", "xpath=")) else "css",
                        selector=selector,
                        successes=1,
                    )
                )
            patched = True
        if patched:
            self.store.save(playbook)

    def _fill_dropdowns_from_profile(
        self,
        keys: list[str],
        index: dict[str, dict[str, Any]],
        filled: set[str],
        failed_keys: set[str],
        actions: list[ReplayAction],
        failed: list[str],
    ) -> None:
        """A custom dropdown with no recorded step: the profile answers it by code (0 calls), as in learn.

        Same rules as Baseline A (`profile_answers`: V6, fixed profile keys, V7 facts; `choose_option`: one
        live option by meaning). A non-sensitive required question the profile does not hold (or answers with
        no single matching option) uses an answer saved by an earlier run, else ONE injected `ask_option`
        call (Task 37), saved after its read-back (V5) so the next run is free. A sensitive question, or one
        the profile should answer but has no value for, is never asked and stays unfilled (reported).
        """
        from jobagent.matcher.profile_answers import answer, choose_option

        for key in keys:
            entry = index.get(key)
            if entry is None or entry["kind"] != "combobox" or key in filled or key in failed_keys:
                continue
            found = answer(key, self.profile)
            if found is not None and not found.values:
                continue  # known question, no profile value: reported unfilled, never asked
            if found is None and not entry.get("required"):
                continue
            source = "profile"
            try:
                options = combobox.options(self.session.page, entry, query=found.query if found else None)
                option = choose_option(found, options, key) if found is not None else None
                if option is None:
                    if _sensitive_key(key) or (found is not None and found.source.startswith("sensitive:")):
                        raise ValidationError("V6", "no live option means the profile's sensitive answer")
                    saved = self.store.load_answers(self.profile_id).get(key)
                    if saved in options:
                        option, source = saved, "saved"
                    elif self.ask_option is not None:
                        if self.guard is not None:
                            self.guard.check_budget()  # V8: like any AI call
                        option, source = self.ask_option(key, options, found.values[0] if found else None), "asked"
                    if option is None:
                        continue  # nothing may answer it: a required one is reported unfilled
                self._execute_and_verify(key, "select_option", option, entry, entry["selector"])
                if source == "asked":  # V5: persisted only after V1 (live option) and the V2 read-back passed
                    raw = json.dumps({"action": "select_option", "field": key, "value": option})
                    self.store.save_answer(
                        question=key, raw=raw, fields=[key], options={key: options}, profile_id=self.profile_id
                    )
            except RunLimitExceeded:
                raise
            except Exception as exc:  # noqa: BLE001 — reported per field, the run continues
                logger.warning("dropdown %r not filled from the profile: %s", key, exc)
                failed.append(f"{key}: {exc}")
                failed_keys.add(key)
                continue
            filled.add(key)
            actions.append(ReplayAction(key, "select_option", option, source))

    def _replacement_locates(self, page_key: str, entry: dict[str, Any], selector: str) -> bool:
        """V1-analog locator check (+ sibling guard) for one repair replacement.

        Non-radio target: the selector must resolve to exactly one element; a
        radio group is a group-level `[name=…]` legitimately matching N options
        (the execute path scopes the option separately), so it passes on
        count() >= 1 — never on the scalar rule. With a unique anchor the
        selector must land on the matched entry's element (PR #19); with an
        ambiguous anchor only the own-uniqueness rule applies.
        """
        if not selector.strip():
            logger.warning("repair rejected for %r: empty selector", page_key)
            return False
        try:
            count = self.session.page.locator(selector).count()
        except Exception:  # noqa: BLE001 — a malformed selector is a rejected locator
            logger.warning("repair rejected for %r: selector %r does not parse", page_key, selector)
            return False
        is_radio = entry["kind"] == "radio"
        if (count < 1) if is_radio else (count != 1):
            logger.warning("repair rejected for %r: selector %r resolves to %d element(s)", page_key, selector, count)
            return False
        anchor = str(entry.get("selector") or "")
        if anchor and not is_radio:
            try:
                anchor_unique = self.session.page.locator(anchor).count() == 1
            except Exception:  # noqa: BLE001
                anchor_unique = False
            if anchor_unique and not self._same_element(self.session.page, selector, anchor):
                logger.warning(
                    "repair rejected for %r: %r targets another element than the matched entry (%s)",
                    page_key,
                    selector,
                    anchor,
                )
                return False
        return True

    # ── the run ───────────────────────────────────────────────────────────

    def run(self, url: str, *, family: str | None = None) -> ReplayResult:
        """Fill the form from the playbook + templates; return the action log.

        `family` pins the routing key instead of fingerprinting the page — the
        broken-flow demo replays a break whose own fingerprint differs from the
        learned one (`ats_family` hashes label-or-name-or-id), so the learned
        playbook's key is passed explicitly (docs/plan.md, Demo scenarios, item 4).
        """
        self.session.goto(url)
        self.session.settle()  # replay fills at once: let a client-rendered form finish starting up first
        snapshot = self.session.snapshot()
        family = family or ats_family(url, snapshot)
        playbook = self.store.load(family)
        if playbook is None:
            return ReplayResult(family, (), (f"no playbook for ats_family {family!r}",), ())
        if playbook.profile_id != self.profile_id:
            # recorded values belong to whoever learned it — fill nothing
            problem = (
                f"playbook {family!r} was learned with a different or unrecorded profile — "
                "learn it again with `python -m jobagent.baseline.agent_a <url> --record`"
            )
            return ReplayResult(family, (), (problem,), ())

        keys, index = build_field_index(snapshot)
        actions: list[ReplayAction] = []
        failed: list[str] = []
        filled: set[str] = set()
        failed_keys: set[str] = set()
        matched_keys: set[str] = set()  # keys a playbook step matched (ask-pass gate)
        unmatched_steps: list[Step] = []  # playbook steps with no index key (T2 / label drift)
        locator_failed: list[tuple[str, Step, str]] = []  # (matched_key, step, failure) (T1)
        order: dict[str, int] = {}  # page key → playbook position (action log is reported in this order)

        live_fields = {step.field for step in playbook.steps}
        for position, step in enumerate(playbook.steps):
            if step.action == "click":
                continue  # replay is fill-only: Submit handling stays with the run drivers
            # the step's own name first, then an earlier name still on the page (same step, no
            # repair). An alias another step owns today is never used: it would fill that step's
            # field with this step's value.
            names = (step.field, *(alias for alias in step.aliases if alias not in live_fields))
            match = next((m for name in names if (m := self._match_entry(name, index)) is not None), None)
            if match is None:
                # field not on this form — per-field routing, playbook may be a
                # superset. Kept as a rung-(c) candidate: if a required field is
                # left unfilled below, a compatible unmatched step is the label-
                # drift pairing the ONE repair call is for.
                unmatched_steps.append(step)
                continue
            matched_key, entry = match
            matched_keys.add(matched_key)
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
                        # T1 candidate: reported only if rung (c) cannot place it either
                        locator_failed.append((matched_key, step, f"no recorded selector matched [{selectors}]"))
                        continue
                    logger.warning(
                        "heal: re-located %r via %s (%s%s)",
                        matched_key,
                        "entry selector" if selector == anchor else "label/aria re-locate",
                        selector,
                        "; recorded strategies were stale" if stale else "",
                    )
            try:
                value = self._value_for(step)
                self._execute_and_verify(matched_key, step.action, value, entry, selector)
            except RunLimitExceeded:
                raise  # V8: a run limit stops the whole run, it is not a field failure
            except Exception as exc:  # noqa: BLE001 — reported per field, the run continues
                logger.warning("replay failed for %r: %s", matched_key, exc)
                failed.append(f"{matched_key} (via {selector!r}): {exc}")
                failed_keys.add(matched_key)  # V2-failed: no longer a T2/ask target
                continue
            filled.add(matched_key)  # the PAGE's key — see _match_entry
            order.setdefault(matched_key, position)  # first playbook step wins if two steps map to one page key
            actions.append(ReplayAction(matched_key, step.action, value, "playbook"))

        # remaining required fields — deterministic pass (pass 1): code template
        # (text) → caller's matcher with ask DISABLED. Widened for Task 10:
        # select/radio/checkbox route through the matcher with value→option mapping
        # (V7) applied before execution. New questions stay unanswered here on
        # purpose: rung (c) repairs first, ask comes last (ordering rule below).
        self._fill_dropdowns_from_profile(keys, index, filled, failed_keys, actions, failed)

        pending_ask: list[str] = []
        for key in keys:
            if key in filled or key not in index:
                continue
            entry = index[key]
            if not entry.get("required") or entry["kind"] not in _ANSWERABLE_KINDS:
                continue
            kind = entry["kind"]
            answer = self.templates.answer_for(key, self.context) if kind == "text" else None
            if answer is None and kind == "text" and self.templates.matches(key):
                continue  # needs the role/company: left unfilled and reported — never matched, asked, or saved
            source = "template"
            if answer is None and self.matcher is not None:
                if self.guard is not None:
                    self.guard.check_budget()  # V8: token/$ caps bound this call like any AI call
                try:
                    answer = self.matcher(key)
                except RunLimitExceeded:
                    raise  # V8: a run limit stops the whole run, it is not a field failure
                except Exception as exc:  # noqa: BLE001 — V4-exhausted AI answer: fail THIS field, keep the run
                    logger.warning("matcher failed for %r: %s", key, exc)
                    failed.append(f"{key}: {exc}")
                    failed_keys.add(key)
                    continue
                source = "matcher"
            if answer is None:
                pending_ask.append(key)
                continue
            if self._apply_answer(key, entry, answer, source, filled, actions, failed):
                continue
            failed_keys.add(key)

        # ── rung (c): ONE repair call, after the deterministic paths and before
        # ask(). Triggers: T1 = a matched step surviving (a)+(b) with no unique
        # locator; T2 = a required/unaskable field left unfilled while an unmatched
        # playbook step plausibly drives it (label similarity / sole claim).
        if self.repair is not None:
            self._repair_pass(
                snapshot=snapshot,
                playbook=playbook,
                keys=keys,
                index=index,
                filled=filled,
                actions=actions,
                failed=failed,
                failed_keys=failed_keys,
                matched_keys=matched_keys,
                unmatched_steps=unmatched_steps,
                locator_failed=locator_failed,
                order=order,
            )

        # T1: report only what rung (c) could not place either — the message still
        # names the selectors tried (no silent skips).
        for matched_key, step, reason in locator_failed:
            if matched_key not in filled and matched_key not in failed_keys:
                failed.append(f"{matched_key}: {reason}")

        # ── ask pass (last): only fields still unfilled with NO label-similar
        # playbook candidate (bare kind compatibility is superset noise). A
        # renamed learned field is repaired and re-keyed by rung (c) — never
        # re-asked as 'new' (that would spend new-question rows and bypass the
        # playbook patch).
        if self.ask_matcher is not None:
            for key in pending_ask:
                if key in filled or key in failed_keys or key not in index:
                    continue
                entry = index[key]
                if _sensitive_key(key) or _field_is_sensitive(entry):
                    continue  # V6: no profile value → stays unfilled and reported, never asked
                if self._has_playbook_candidate(key, entry, matched_keys, unmatched_steps):
                    continue
                if self.guard is not None:
                    self.guard.check_budget()  # V8: token/$ caps bound this call like any AI call
                try:
                    answer = self.ask_matcher(key)
                except RunLimitExceeded:
                    raise  # V8: a run limit stops the whole run
                except Exception as exc:  # noqa: BLE001 — one field fails, the run continues
                    logger.warning("ask failed for %r: %s", key, exc)
                    failed.append(f"{key}: {exc}")
                    failed_keys.add(key)
                    continue
                if answer is None:
                    continue
                if self._apply_answer(key, entry, answer, "matcher", filled, actions, failed):
                    continue
                failed_keys.add(key)

        # A learned upload that repair could not place is a failure while a file
        # field is still empty: an optional field never reaches `unfilled`, so
        # without this the run would report ok and the playbook would never heal.
        spare_file_field = any(
            entry["kind"] == "file" and key not in filled and key not in failed_keys for key, entry in index.items()
        )
        if spare_file_field:
            for step in unmatched_steps:
                if step.action == "upload_file":
                    failed.append(f"{step.field}: learned upload matched none of the page's empty file fields")

        # final V2 re-read of every filled field, after a short hold — catches page-side overwrites
        # (auto-fill after an upload; a client app that re-renders after it went quiet). A field the page
        # cleared is re-filled ONCE from the same value (no model call, uploads first), then held and re-read;
        # what is still wrong fails honestly. A bounded page-settle step, never a retry of an AI answer (V4).
        wiped = self._wiped_after_hold(actions, index)
        if wiped:
            for action, _exc in sorted(wiped, key=lambda pair: pair[0].action != "upload_file"):
                entry = index[action.field]
                try:
                    self._execute_and_verify(action.field, action.action, action.value, entry, entry["selector"])
                    logger.warning("re-filled %r after the page cleared it", action.field)
                except RunLimitExceeded:
                    raise
                except Exception as exc:  # noqa: BLE001 — reported by the re-read below
                    logger.warning("re-fill of %r failed: %s", action.field, exc)
            wiped = self._wiped_after_hold(actions, index)
        for action, exc in wiped:
            logger.warning("final read-back failed for %r: %s", action.field, exc)
            failed.append(f"{action.field}: final read-back failed — {exc}")

        unfilled = tuple(key for key in keys if key in index and index[key].get("required") and key not in filled)
        # Reported in playbook order, not repair-append order: a run that heals (repaired
        # steps land last) and the post-patch run that matches them directly then produce
        # the same log. Fields outside the playbook (template/matcher) keep their order at the end.
        actions.sort(key=lambda action: order.get(action.field, len(playbook.steps)))
        return ReplayResult(family, tuple(actions), tuple(failed), unfilled)
