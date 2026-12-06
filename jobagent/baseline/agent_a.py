"""Baseline A — AI on every step: one metered LLM call per decision, shared success gate.

Every decision (which field, what value, when to submit) is an LLM call recorded by
the shared meter. Validation runs on every response (V1), every action is read back
(V2), the page state is classified (V3), and a failed step gets exactly one retry
with error feedback (V4). V8 run limits (token cap, dollar cap, max actions per page)
are enforced by a RunGuard around every call and action; the domain check rides along
in BrowserSession. Sensitive profile answers (V6 constraint, active from Phase 1) are
filled by code from the fixed profile — never asked of, nor accepted from, the LLM.
The run's verdict comes from the ONE shared success gate — real-domain branch
(Submit found ∧ not clicked) or mock branch (POST received).
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import time
from collections.abc import Collection
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

from jobagent.browser import combobox
from jobagent.browser.dom import (
    CANONICAL_FIELDS,
)
from jobagent.browser.dom import esc as _esc
from jobagent.browser.dom import kind_for as _kind_for_impl
from jobagent.browser.dom import radio_label as _radio_label
from jobagent.browser.dom import read_field
from jobagent.browser.dom import resolve_radio_value as _resolve_radio_value
from jobagent.browser.session import SUBMIT_LIKE, BrowserSession, SubmitBlockedError, is_local_host
from jobagent.config import (
    ProfileError,
    hide_local_paths,
    llm_profile,
    load_profile,
    profile_fingerprint,
    profile_resume,
    sensitive_value,
)
from jobagent.llm.client import LLMClient
from jobagent.llm.meter import Meter
from jobagent.metrics.manifest import append_manifest, manifest_path_for
from jobagent.recorder import PlaybookBuilder, PlaybookStore, ats_family, ranked_strategies
from jobagent.validation import ValidationError
from jobagent.validation.ai_output import validate_ai_output
from jobagent.validation.retry import RunGuard, RunLimitExceeded, RunLimits, run_with_one_retry
from jobagent.validation.verify import (
    GateResult,
    PageState,
    classify_page_state,
    success_gate,
    verify_readback,
)

logger = logging.getLogger(__name__)

# canonical page label (lowercased) → profile path, for the gate's correctness check
# Sensitive categories (specs/validation.md amendment (a); V6 text lands Phase 2, the
# constraint applies from Phase 1 on): answered ONLY from profile["sensitive"] by code.
# Word-boundary patterns: bare substring "race" would match inside "trace", etc.
# value = (pattern, profile["sensitive"] key)
SENSITIVE_MARKERS: dict[str, tuple[str, str]] = {
    # Demographic-data consent only (edge-cases.md #13): "consent" within 120 chars of
    # demographic / self-identif / voluntary, either order. A privacy-policy or
    # data-retention consent box is NOT matched. The user sets it; the AI never answers it.
    # FIRST on purpose: _sensitive_key takes the first match, and EEO consent text often
    # names gender / race / disability / veteran status.
    "demographic consent": (
        r"\bconsent\b.{0,120}\b(?:demographic|self-identif\w*|voluntary)\b"
        r"|\b(?:demographic|self-identif\w*|voluntary)\b.{0,120}\bconsent\b",
        "consent_demographic_data",
    ),
    # Agreeing to a candidate privacy policy (Reddit: 'By selecting "I agree," I understand that the information
    # ... Candidate Privacy Policy'): the user's consent to give, never the model's (Phase 5, like the one above).
    "privacy policy consent": (
        r"\b(?:agree|consent|acknowledge|understand|accept)\b.{0,240}\bprivacy (?:policy|notice)\b"
        r"|\bprivacy (?:policy|notice)\b.{0,240}\b(?:agree|consent|acknowledge|accept)\b",
        "consent_privacy_policy",
    ),
    "gender": (r"\bgender\b", "gender"),
    "race": (r"\brace\b", "race"),
    "ethnicity": (r"\bethnicit(?:y|ies)\b", "race"),
    "disability": (r"\bdisability\b", "disability"),
    "veteran": (r"\bveterans?\b", "veteran_status"),
    "military": (r"\bmilitary (?:status|service)\b|\bserved in the military\b", "veteran_status"),
    "salary": (r"\bsalary\b", "salary"),
    # "How did you hear about us?" and the real Affirm wording "How did you first learn about Affirm?"
    "how did you hear": (r"\bhow did you (?:first )?(?:hear|learn|find out)\b", "how_did_you_hear"),
    "lgbtq": (r"\blgbtq\b", "lgbtq"),
    "transgender": (r"\btransgender\b", "lgbtq"),
    "sexual orientation": (r"\bsexual orientation\b", "lgbtq"),
    "pronoun": (r"\bpronouns?\b", "pronouns"),
    "criminal": (r"\bcriminals?\b", "criminal_record"),
    "conviction": (r"\bconvictions?\b", "criminal_record"),
}


def _is_custom_dropdown(field: dict) -> bool:
    """react-select-style combobox input — NOT a native <select> carrying the ARIA role."""
    return str(field.get("role") or "").lower() == "combobox" and field.get("tag") != "select"


def _sensitive_key(field_key: str) -> str | None:
    """Map a page field key to its profile['sensitive'] key, or None if not sensitive."""
    low = field_key.lower()
    for pattern, profile_key in SENSITIVE_MARKERS.values():
        if re.search(pattern, low):
            return profile_key
    return None


def _candidate_field(field: str, entry: dict[str, Any]) -> dict[str, Any]:
    """Snapshot-like dict so ranked_strategies can build the portable candidate ladder."""
    ids = entry.get("ids") or ([entry["id"]] if entry.get("id") else [])
    is_button = entry["kind"] == "button"
    return {
        "label": field,
        "name": entry.get("name") or "",
        "id": ids[0] if ids else "",
        "tag": "button" if is_button else "",
        "text": field if is_button else "",
    }


def _strategy_type(selector: str) -> str:
    """Classify a selector string the way the plan's strategy ladder names them."""
    if selector.startswith("//") or selector.startswith("xpath="):
        return "xpath"
    if selector.startswith("[id="):
        return "css"
    if selector.startswith("[name="):
        return "name"
    if selector.startswith("text=") or selector.startswith("button:"):
        return "text"
    return "role+label"


def _unique(key: str, index: dict[str, dict[str, Any]]) -> str:
    if key not in index:
        return key
    n = 2
    while f"{key}#{n}" in index:
        n += 1
    return f"{key}#{n}"


def _selector_for(field: dict[str, Any]) -> str:
    """Attribute-form selectors — safe for ids/names with CSS-special characters."""
    if field.get("id"):
        return f'[id="{_esc(field["id"])}"]'
    if field.get("name"):
        return f'[name="{_esc(field["name"])}"]'
    return ""


def _button_selector(button: dict[str, Any]) -> str:
    """Exact-text button selectors — never matches arbitrary page text."""
    if button.get("id"):
        return f'[id="{_esc(button["id"])}"]'
    text = (button.get("text") or "").strip()
    esc = _esc(text)
    return (
        f'button:text-is("{esc}"), button[aria-label="{esc}"], '
        f'input[type="submit"][value="{esc}"], input[type="button"][value="{esc}"], '
        f'input[type="submit"][aria-label="{esc}"], input[type="button"][aria-label="{esc}"], '
        f'input[type="image"][alt="{esc}"]'
    )


def build_field_index(snapshot: dict) -> tuple[list[str], dict[str, dict[str, Any]]]:
    """One unique V1 key per snapshot entry; radio groups collapse to a single key.

    Key preference: label (or fieldset legend for radios) → name → id. Buttons are
    keyed by their text. Returns (keys for validate_ai_output, key → execution entry).
    """
    index: dict[str, dict[str, Any]] = {}
    for field in snapshot.get("fields", []):
        if _is_custom_dropdown(field):
            # a custom dropdown stays in the index so a required one counts (edge-cases.md #1);
            # one the user cannot see (the phone widget's country search) is not a question
            selector = _selector_for(field)
            key = _unique(field.get("label") or field.get("name") or field.get("id") or "", index)
            if field.get("hidden") or not selector or not key:
                continue
            index[key] = {
                "kind": "combobox",
                "required": bool(field.get("required")),
                "selector": selector,
                "name": str(field.get("name") or ""),
                "id": str(field.get("id") or ""),
            }
            continue
        ftype = field.get("type", "")
        if ftype == "radio":
            name = field.get("name") or field.get("id")
            if not name:
                continue
            existing = next((e for e in index.values() if e.get("kind") == "radio" and e.get("name") == name), None)
            if existing is not None:
                existing["required"] = existing.get("required") or bool(field.get("required"))
                existing["values"].append(str(field.get("value", "")))
                existing["labels"].append(str(field.get("label", "")))
                option_id = str(field.get("id") or "")
                if option_id and option_id not in existing["ids"]:
                    existing["ids"].append(option_id)
                continue
            key = _unique(field.get("legend") or field.get("label") or name, index)
            index[key] = {
                "kind": "radio",
                "name": name,
                "ids": [str(field.get("id") or "")] if field.get("id") else [],
                "required": bool(field.get("required")),
                "selector": f'[name="{_esc(name)}"]',
                "values": [str(field.get("value", ""))],
                "labels": [str(field.get("label", ""))],
            }
            continue
        kind = {"file": "file", "checkbox": "checkbox"}.get(ftype)
        if kind is None:
            kind = "select" if field.get("tag") == "select" else "text"
        selector = _selector_for(field)
        if not selector:
            continue
        key = _unique(field.get("label") or field.get("name") or field.get("id") or "", index)
        if not key:
            continue
        entry: dict[str, Any] = {
            "kind": kind,
            "required": bool(field.get("required")),
            "selector": selector,
            "name": str(field.get("name") or ""),
            "id": str(field.get("id") or ""),
        }
        if kind == "select":
            entry["options"] = list(field.get("options", []))
        index[key] = entry
    for button in snapshot.get("buttons", []):
        text = (button.get("text") or "").strip()
        if not text:
            continue
        index[_unique(text, index)] = {
            "kind": "button",
            "required": False,
            "selector": _button_selector(button),
        }
    return list(index), index


def _alias_map(index: dict[str, dict[str, Any]]) -> dict[str, str]:
    """casefolded alias → canonical key, only when unambiguous across ALL sources.

    Sources: key itself, name, id, radio option ids, unique radio option labels.
    Any alias claimed by more than one field is dropped (V1's unambiguous-match rule) —
    callers scope the index to the keys the LLM actually sees, so sensitive fields
    cannot create phantom ambiguity.
    """
    candidates: dict[str, set[str]] = {}

    def add(alias: Any, key: str) -> None:
        normalized = str(alias or "").strip().casefold()
        if normalized:
            candidates.setdefault(normalized, set()).add(key)

    for key, entry in index.items():
        add(key, key)
        add(entry.get("name"), key)
        add(entry.get("id"), key)
        for option_id in entry.get("ids") or []:
            add(option_id, key)
        if entry.get("kind") == "radio":
            for label in entry.get("labels") or []:
                add(label, key)
    return {alias: next(iter(keys)) for alias, keys in candidates.items() if len(keys) == 1}


def _submit_found(snapshot: dict) -> bool:
    return any(SUBMIT_LIKE.search(b.get("text", "")) for b in snapshot.get("buttons", []))


# Field kinds the model is never offered: buttons are clicked, custom dropdowns are filled by code
# (Phase 5) — they never reach the snapshot the model sees, so they are never its field keys either.
_NOT_FOR_THE_MODEL = frozenset({"button", "combobox"})


def _has_drivable(index: dict[str, dict[str, Any]]) -> bool:
    """Any field the agent could actually fill (buttons and comboboxes excluded)."""
    return any(entry["kind"] not in _NOT_FOR_THE_MODEL for entry in index.values())


def model_keys(keys: list[str], index: dict[str, dict[str, Any]]) -> list[str]:
    """The field keys the model may name (V1): no sensitive question (V6), no custom dropdown."""
    return [k for k in keys if _sensitive_key(k) is None and index[k]["kind"] != "combobox"]


def _field_is_sensitive(field: dict) -> bool:
    """True when any readable part of the field (incl. fieldset legend) is a sensitive question."""
    for candidate in (field.get("label"), field.get("legend"), field.get("name"), field.get("id")):
        if candidate and _sensitive_key(str(candidate)):
            return True
    return False


def _llm_visible_snapshot(snapshot: dict) -> dict:
    """Snapshot fields the LLM may see: no sensitive questions (V6 constraint) and no
    custom-dropdown comboboxes it cannot drive (edge-cases.md #1)."""
    return {
        **snapshot,
        "fields": [f for f in snapshot.get("fields", []) if not _field_is_sensitive(f) and not _is_custom_dropdown(f)],
    }


def mock_post_received(page: Any) -> bool:
    """The mock ATS success signal on the page that follows a Submit click."""
    try:
        page.wait_for_load_state("load", timeout=10_000)
        return json.loads(page.inner_text("body").strip()).get("status") == "received"
    except Exception:  # noqa: BLE001 — a missing/unparseable page is simply "not received"
        return False


def save_playbook(builder: PlaybookBuilder, store: PlaybookStore, *, replace: bool = False) -> Path | None:
    """Persist a gate-passing learn run; accumulates onto the same profile's playbook unless `replace`."""
    saved = builder.build()
    existing = None if replace else store.load(saved.ats_family)
    if existing is not None and existing.profile_id != saved.profile_id:
        print("replacing a playbook learned with a different or unrecorded profile")
    elif existing is not None:
        merged = PlaybookBuilder.from_playbook(existing)  # accumulate across learn runs
        merged.absorb(saved)
        saved = merged.build()
    if not saved.steps:
        print("playbook not saved (nothing recorded)")
        return None
    path = store.save(saved)
    print(f"playbook saved: {path}")
    return path


class BaselineA:
    """AI-every-step baseline: fill the form, then report through the shared success gate."""

    label = "Baseline A"  # printed with the run totals; Baseline B overrides it

    def __init__(
        self,
        *,
        client: LLMClient,
        session: BrowserSession,
        profile: dict,
        model: str = "gpt-4o-mini",
        run_id: str | None = None,
        max_steps: int = 30,
        allowed_uploads: Collection[Path] | None = None,
        limits: RunLimits | None = None,
        builder: PlaybookBuilder | None = None,
    ) -> None:
        self.client = client
        self.session = session
        self.profile = profile
        self.model = model
        self.run_id = run_id or uuid4().hex[:12]
        self.max_steps = max_steps
        self.resume = profile_resume(profile)
        from jobagent.replay.templates import FreeTextTemplates  # replay imports this module: import late

        self.templates = FreeTextTemplates(profile.get("templates", {}))  # their questions are never recorded
        if allowed_uploads is None:
            allowed_uploads = [self.resume] if self.resume is not None else []
        self.allowed_uploads = list(allowed_uploads)
        self.limits = limits or RunLimits(
            max_tokens_per_run=1_000_000,
            max_usd_per_run=10.0,
            max_actions_per_page=100,
            expected_domain=session.expected_domain,
        )
        self.guard = RunGuard(run_id=self.run_id, meter=client.meter, limits=self.limits)
        self.builder = builder  # optional: records verified actions into a playbook (learn-once seam)
        self.last_problems: dict[str, str] = {}  # the latest final read-back's failures, named by the gate
        self.dropdown_keys: set[str] = set()  # custom dropdowns seen this run: never shown to the model
        from jobagent.matcher.matcher import QuestionMatcher  # the matcher package imports this module: import late

        self.matcher = QuestionMatcher(profile=profile)  # V7 fact matching for dropdowns — code, never a model call
        from jobagent.matcher.ask_option import make_ask_option

        # Task 37: one bounded, metered call for a non-sensitive dropdown the profile cannot answer
        self.ask_option = make_ask_option(client, profile, model=model)

    # ── prompting ────────────────────────────────────────────────────────

    def _model_filled(self, filled: dict[str, str]) -> dict[str, str]:
        """Already-filled values the model may see: no sensitive answer (V6), no custom dropdown (filled by code)."""
        return {k: v for k, v in filled.items() if _sensitive_key(k) is None and k not in self.dropdown_keys}

    def _messages(self, snapshot: dict, filled: dict[str, str], hint: str, feedback: str | None) -> list[dict]:
        # V6 constraint (active from Phase 1): sensitive answers never reach the LLM —
        # not as profile data, not as questions, not as already-filled values.
        visible_filled = self._model_filled(filled)
        system = (
            "You are driving a job application form, one action at a time. "
            "Answer ONLY from this profile JSON. Reply with exactly one JSON object and nothing else: "
            '{"action": "fill_text"|"select_option"|"check"|"uncheck"|"upload_file"|"click", '
            '"field": "<the field\'s label text exactly as shown in the snapshot — not the name/id attribute>", '
            '"value": "<answer>"}. '
            "Upload the resume FIRST, then fill the other fields (page auto-fill can overwrite them). "
            "When every required field is filled, use action click on the submit button. "
            f"Profile: {json.dumps(llm_profile(self.profile))}"
        )
        user = (
            f"Form snapshot: {json.dumps(_llm_visible_snapshot(snapshot))}\n"
            f"Already filled: {json.dumps(visible_filled)}\n"
            f"Next: {hint}"
        )
        if feedback:
            user += f"\nPrevious attempt failed: {feedback}\nFix it and reply again with one JSON object."
        # filled values and error feedback can echo the resume's full path
        user = hide_local_paths(user, self.profile)
        return [{"role": "system", "content": system}, {"role": "user", "content": user}]

    # ── DOM helpers ──────────────────────────────────────────────────────

    def _read(self, entry: dict[str, Any], value: str | None = None) -> str:
        """V2 read-back — shared implementation in jobagent.browser.dom (with replay)."""
        return read_field(self.session.page, entry, value)

    @staticmethod
    def _kind_for(key: str) -> str:
        return _kind_for_impl(key)

    def _expected(self, key: str, entry: dict[str, Any]) -> str | None:
        """Profile-expected value for a field; None = no fixed answer (presence only)."""
        # sensitive categories first: fixed profile value, whatever the widget kind
        sensitive_key = _sensitive_key(key)
        if sensitive_key and sensitive_value(self.profile, sensitive_key) is not None:
            return sensitive_value(self.profile, sensitive_key)
        kind = entry["kind"]
        if kind == "file":
            low = key.lower()
            if "resume" in low or low == "cv":
                return Path(self.profile["standard"]["resume_path"]).name
            return None  # other file inputs (cover letter etc.): presence only
        if kind == "checkbox":
            return "checked"  # a required checkbox must end up checked
        if kind == "radio":
            name = entry.get("name")
            facts = self.profile.get("facts", {})
            if name in facts:
                return str(facts[name]["value"])
            return None  # non-fact radio: presence only, never the string "None"
        path = CANONICAL_FIELDS.get(key.lower())
        if path:
            section, field = path
            return str(self.profile[section][field])
        return None

    # ── sensitive fields: answered by code, never by the LLM ─────────────

    def _fill_sensitive(self, index: dict[str, dict[str, Any]], filled: dict[str, str]) -> None:
        """Fill every not-yet-filled sensitive field from profile['sensitive'] (0 tokens)."""
        for key, entry in list(index.items()):
            if entry["kind"] in {"button", "combobox"} or key in filled:
                continue  # a sensitive custom dropdown is filled by _fill_dropdowns, from the same profile values
            profile_key = _sensitive_key(key)
            value = sensitive_value(self.profile, profile_key) if profile_key is not None else None
            if value is None:
                continue
            kind = entry["kind"]
            try:
                if kind == "text":
                    action = {"action": "fill_text", "field": key, "value": value}
                elif kind == "select":
                    action = {"action": "select_option", "field": key, "value": value}
                elif kind == "radio":
                    action = {"action": "check", "field": key, "value": value}
                elif kind == "checkbox":
                    action = {
                        "action": "check" if value.lower() in {"yes", "true", "1", "checked"} else "uncheck",
                        "field": key,
                        "value": value,
                    }
                else:
                    continue  # no fixed-answer file fields
                self._execute_and_verify(action, entry)
                filled[key] = str(action.get("value", ""))
                logger.info("step: %s field=%r (sensitive, code-filled)", action["action"], key)
                self.guard.note_action()
            except RunLimitExceeded:
                raise  # a tripped V8 limit stops the run — never swallowed here
            except Exception as exc:  # noqa: BLE001 — a fill failure is reported by the gate, not fatal
                logger.warning("sensitive field %r not auto-filled from profile: %s", key, exc)

    # ── custom dropdowns: answered from the profile by code (Phase 5), never offered to the model ──

    def _fill_dropdowns(self, index: dict[str, dict[str, Any]], filled: dict[str, str], failed: set[str]) -> None:
        """Fill each custom dropdown from the profile by code; ask once only where the profile has no answer.

        The profile answer comes from `profile_answers` (V6 sensitive values first, then fixed profile keys,
        then facts through the V7 matcher); the option is chosen by meaning among the LIVE options (V7, no
        ties), 0 tokens. A sensitive question, or one the profile should answer but has no value for, is
        never asked: it is left empty and named by the gate. A non-sensitive question the profile does not
        hold — or answers with no single matching option — gets ONE bounded call (`ask_option`, Task 37):
        the model picks a live option or abstains. A required dropdown left empty fails by name.
        """
        from jobagent.matcher.profile_answers import answer, choose_option  # imports this module: import late

        for key, entry in list(index.items()):
            if entry["kind"] != "combobox":
                continue
            self.dropdown_keys.add(key)
            if key in filled or key in failed:
                continue
            found = answer(key, self.profile, matcher=self.matcher)
            if found is not None and not found.values:
                if entry.get("required"):
                    failed.add(key)
                    logger.warning("required dropdown %r: no profile value (%s) — never asked", key, found.source)
                continue
            if found is None and not entry.get("required"):
                continue  # an optional question the profile does not hold is left alone: no call for it
            try:
                options = combobox.options(self.session.page, entry, query=found.query if found else None)
                option = choose_option(found, options, key) if found is not None else None
                if option is None:
                    # V6: only a non-sensitive question ever reaches the model
                    sensitive = _sensitive_key(key) is not None or (
                        found is not None and found.source.startswith("sensitive:")
                    )
                    if sensitive:
                        raise ValidationError("V6", f"no live option means the profile's answer ({found.source})")
                    self.guard.check_budget()  # V8: like any AI call
                    option = self.ask_option(key, options, found.values[0] if found is not None else None)
                    if option is None:
                        raise ValidationError("V1", "the model abstained: the profile does not answer this question")
                self._execute_and_verify({"action": "select_option", "field": key, "value": option}, entry)
            except RunLimitExceeded:
                raise
            except Exception as exc:  # noqa: BLE001 — one dropdown fails, the run goes on; the gate names it
                logger.warning("dropdown %r not filled from the profile: %s", key, exc)
                if entry.get("required"):
                    failed.add(key)
                continue
            filled[key] = option
            logger.info("step: select_option field=%r (dropdown, %s)", key, found.source if found else "asked once")
            self.guard.note_action()

    # ── one validated step ───────────────────────────────────────────────

    def _options(self, index: dict[str, dict[str, Any]]) -> dict[str, list[str]]:
        return {k: e["options"] for k, e in index.items() if e["kind"] == "select"}

    def _attempt(
        self,
        snapshot: dict,
        keys: list[str],
        index: dict[str, dict[str, Any]],
        filled: dict[str, str],
        hint: str,
        feedback: str | None,
        holder: dict[str, str],
    ) -> dict[str, Any]:
        """One LLM decision → V1 validate → execute → V2 read-back (raises to trigger V4)."""
        self.guard.check_budget()  # V8: token cap + dollar cap before every AI call
        raw = self.client.complete(
            purpose="step-decision",
            model=self.model,
            messages=self._messages(snapshot, filled, hint, feedback),
        )
        # best-effort parse: resolve name/id/label/case aliases to the canonical key,
        # then capture the field so a V1 failure still names what it targeted
        try:
            parsed = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            parsed = None
        if isinstance(parsed, dict) and isinstance(parsed.get("field"), str):
            visible = {k: index[k] for k in keys}  # V6 defense-in-depth: sensitive keys never alias
            resolved = _alias_map(visible).get(parsed["field"].strip().casefold(), parsed["field"])
            if resolved != parsed["field"]:
                parsed["field"] = resolved
                raw = json.dumps(parsed)
            holder["field"] = parsed["field"]
            # the prompt names the resume by file name only; code supplies the real path
            if self.resume is not None and parsed.get("action") == "upload_file":
                if parsed.get("value") == self.resume.name:
                    parsed["value"] = str(self.resume)
                    raw = json.dumps(parsed)
        action = validate_ai_output(
            raw,
            fields=keys,
            options=self._options(index),
            allowed_uploads=self.allowed_uploads,
        )
        holder["field"] = action.get("field", "")
        if action["action"] == "click":
            return action  # executed by run() — Submit block / submit handling live there
        self._execute_and_verify(action, index[action["field"]])
        self.guard.note_action()  # V8: max actions per page
        return action

    def _check_radio(self, action: dict[str, Any], entry: dict[str, Any]) -> None:
        value = action.get("value")
        if value is None:
            raise ValueError(f"radio check on {action['field']!r} requires a value")
        resolved = _resolve_radio_value(entry, str(value))  # label → value, or fast ValueError
        action["value"] = resolved  # the DOM-true value is what gets recorded/verified
        selector = f'{entry["selector"]}[value="{_esc(resolved)}"]'
        self.session.page.check(selector, timeout=5_000)
        actual = self._read(entry, resolved)
        verify_readback(
            action_type="select_option",
            intended=_radio_label(entry, resolved),
            actual=actual,
        )

    def _execute_and_verify(self, action: dict[str, Any], entry: dict[str, Any]) -> None:
        kind, selector, at = entry["kind"], entry["selector"], action["action"]
        value = action.get("value")
        page = self.session.page
        if kind == "button":
            raise ValueError(f"{at} cannot target button {action['field']!r} as a field action")

        if at == "fill_text":
            if kind != "text":
                raise ValueError(f"fill_text is not valid for {kind} field {action['field']!r}")
            page.fill(selector, str(value))
            verify_readback(
                action_type="fill_text",
                intended=str(value),
                actual=self._read(entry),
                kind=self._kind_for(action["field"]),
            )
        elif at == "select_option" and kind == "combobox":
            combobox.select(page, entry, str(value))  # V1: an option not in the live list raises before any click
            verify_readback(action_type="select_option", intended=str(value), actual=self._read(entry))
        elif at == "select_option":
            if kind != "select":
                raise ValueError(f"select_option is not valid for {kind} field {action['field']!r}")
            if str(value) in entry.get("options", []):
                page.select_option(selector, label=str(value))  # LLM sees option texts
            else:
                page.select_option(selector, value=str(value))
            verify_readback(action_type="select_option", intended=str(value), actual=self._read(entry))
        elif at == "check":
            if kind == "radio":
                self._check_radio(action, entry)
            elif kind == "checkbox":
                page.check(selector)
                verify_readback(action_type="check", intended="checked", actual=self._read(entry))
            else:
                raise ValueError(f"check is not valid for {kind} field {action['field']!r}")
        elif at == "uncheck":
            if kind != "checkbox":
                raise ValueError(f"uncheck is not valid for {kind} field {action['field']!r}")
            page.uncheck(selector)
            verify_readback(action_type="check", intended="unchecked", actual=self._read(entry))
        elif at == "upload_file":
            if kind != "file":
                raise ValueError(f"upload_file is not valid for {kind} field {action['field']!r}")
            page.set_input_files(selector, str(value), timeout=10_000)
            verify_readback(action_type="upload_file", intended=str(value), actual=self._read(entry, str(value)))
        else:
            raise ValueError(f"unknown action {at!r}")
        # learn-once seam: only verified actions are recorded (V5)
        if self.builder is not None and action["action"] != "click" and not self.templates.matches(action["field"]):
            raw_value = str(action.get("value") or "")
            # radios record the portable LABEL (Company B may use value="true" for "Yes")
            record_value = _radio_label(entry, raw_value) if entry["kind"] == "radio" else raw_value
            self.builder.record_success(
                field=action["field"],
                action=action["action"],
                value=record_value,
                selector=entry["selector"],
                selector_type=_strategy_type(entry["selector"]),
                verified=True,
                candidates=ranked_strategies(_candidate_field(action["field"], entry)),
            )

    # ── final verification + gate ────────────────────────────────────────

    def _final_problems(
        self, index: dict[str, dict[str, Any]], filled: dict[str, str], required: list[str]
    ) -> dict[str, str]:
        """Re-read every required field from the DOM and compare against the profile (V2).

        Returns {field_key: problem} — empty dict means every required field is correct.
        The last result is kept in `last_problems`, so the gate can name the fields.
        """
        problems: dict[str, str] = {}
        self.last_problems = problems
        for key in required:
            entry = index[key]
            if key not in filled:
                problems[key] = "never filled"
                continue
            expected = self._expected(key, entry)
            kind = entry["kind"]
            try:
                if kind == "combobox":
                    # the option the code chose from the profile is what must still be selected
                    verify_readback(action_type="select_option", intended=filled[key], actual=self._read(entry))
                elif kind == "checkbox":
                    verify_readback(action_type="check", intended="checked", actual=self._read(entry))
                elif kind == "file":
                    actual = self._read(entry, filled[key])
                    if expected is None:
                        if not actual.strip():
                            raise ValidationError("V2", "no file selected on final read-back")
                    else:
                        verify_readback(action_type="upload_file", intended=str(expected), actual=actual)
                elif kind == "radio":
                    actual = self._read(entry, filled[key])
                    if expected is None:
                        if not actual.strip():
                            raise ValidationError("V2", "no option selected on final read-back")
                    else:
                        verify_readback(action_type="select_option", intended=str(expected), actual=actual)
                elif expected is None:
                    if not self._read(entry, filled[key]).strip():
                        raise ValidationError("V2", "free-text field is empty on final read-back")
                else:
                    verify_readback(
                        action_type="fill_text",
                        intended=str(expected),
                        actual=self._read(entry, filled[key]),
                        kind=self._kind_for(key),
                    )
            except (ValidationError, ValueError) as exc:
                logger.warning("final read-back failed for %r: %s", key, exc)
                problems[key] = str(exc)
        return problems

    def _print_totals(self) -> None:
        totals = self.client.meter.totals(self.run_id)
        tokens = totals["prompt_tokens"] + totals["completion_tokens"]
        print(
            f"{self.label} run {self.run_id}: {totals['calls']} LLM calls, "
            f"{tokens} tokens ({totals['prompt_tokens']} prompt + {totals['completion_tokens']} completion), "
            f"cost ${totals['cost_usd']:.6f}"
        )

    # ── the run ──────────────────────────────────────────────────────────

    def run(self, url: str) -> GateResult:
        """Fill the form one LLM decision at a time; return the shared success gate result."""
        self.session.goto(url)
        filled: dict[str, str] = {}
        failed: set[str] = set()
        submit_clicked = False
        post_received: bool | None = False if self.session.allow_submit else None
        verified: bool | None = None  # final check result while the form is still on screen
        last_snapshot = self.session.snapshot()
        last_url = self.session.page.url
        if self.builder is not None:
            # snapshot-derived family: matches ReplayExecutor's routing key exactly
            self.builder.ats_family = ats_family(url, last_snapshot)
            self.builder.profile_id = profile_fingerprint(self.profile)
        index: dict[str, dict[str, Any]] = {}
        skipped = [f for f in last_snapshot.get("fields", []) if _is_custom_dropdown(f) and not f.get("hidden")]
        if skipped:
            logger.warning(
                "%d custom dropdown(s): filled from the profile by code, never by the model; a required one it "
                "cannot answer fails the gate (edge-cases.md #1): %s",
                len(skipped),
                ", ".join(str(f.get("label") or f.get("id") or "?") for f in skipped),
            )

        try:
            for _ in range(self.max_steps):
                snapshot = last_snapshot
                keys, index = build_field_index(snapshot)
                # V6 constraint: sensitive fields are filled by code, never offered to the LLM
                self._fill_sensitive(index, filled)
                self._fill_dropdowns(index, filled, failed)  # Phase 5: from the profile, by code
                llm_keys = model_keys(keys, index)
                required = [k for k in keys if index[k]["required"] and index[k]["kind"] != "button"]
                missing = [k for k in required if k not in filled and k not in failed and k in llm_keys]
                page_advanced = self.session.page.url != last_url
                if page_advanced:
                    self.guard.reset_page_actions()  # V8: per-page counter restarts on page advance
                    last_url = self.session.page.url
                state = classify_page_state(
                    required_remaining=len(missing),
                    submit_found=_submit_found(snapshot),
                    page_advanced=page_advanced,
                    # combobox-only pages (nothing drivable, nothing filled) → UNKNOWN, never a
                    # vacuous pass; a page whose fields unmounted AFTER filling stays recognizable
                    recognizable=_has_drivable(index) or bool(filled),
                )
                if state is PageState.UNKNOWN:
                    break
                if state is PageState.PAGE_COMPLETE:
                    # verify against the profile BEFORE the submit click replaces the page
                    problems = self._final_problems(index, filled, required)
                    # V6: a sensitive field the code could not fill is never handed to the AI to "fix";
                    # neither is a custom dropdown (filled by code, never offered to the model)
                    fixable = {k: v for k, v in problems.items() if k not in failed and k in llm_keys}
                    if fixable:
                        verified = False
                        for key in fixable:
                            filled.pop(key, None)  # force a re-fill of wrong/empty fields
                        hint = f"These fields are wrong or empty — fix them: {sorted(fixable)}"
                    elif problems:
                        break  # only V4-permanently-failed fields remain — nothing left to fix
                    else:
                        verified = True
                        hint = "Every required field is filled and verified — click the submit button now."
                else:
                    hint = f"Fill a required field that is still missing: {missing}"
                holder: dict[str, str] = {}

                def attempt(
                    feedback: str | None = None,
                    snapshot=snapshot,
                    llm_keys=llm_keys,
                    index=index,
                    hint=hint,
                    holder=holder,
                ) -> dict[str, Any]:
                    return self._attempt(snapshot, llm_keys, index, filled, hint, feedback, holder)

                outcome = run_with_one_retry(attempt, field="step-decision")
                if not outcome.ok:
                    failed.add(holder.get("field", "(unparseable response)"))
                    last_snapshot = self.session.snapshot()
                    continue
                action = outcome.value
                logger.info("step: %s field=%r", action["action"], action.get("field"))
                if action["action"] == "click":
                    entry = index[action["field"]]
                    is_submit = bool(SUBMIT_LIKE.search(action["field"]))
                    try:
                        if is_submit and self.session.allow_submit:
                            with self.session.page.expect_navigation(wait_until="load", timeout=10_000):
                                self.session.click(entry["selector"])
                            self.guard.note_action()
                            submit_clicked = True
                            post_received = mock_post_received(self.session.page)
                        else:
                            self.session.click(entry["selector"])  # real mode: hard block fires here
                            self.guard.note_action()
                            if is_submit:
                                submit_clicked = True
                            else:
                                self.session.page.wait_for_load_state("load")
                    except SubmitBlockedError:
                        break  # fill-only run: Submit found ∧ not clicked
                    if is_submit:
                        break
                    last_snapshot = self.session.snapshot()
                    continue
                filled[action["field"]] = str(action.get("value", ""))
                verified = None  # a field changed — any earlier verify is stale
                last_snapshot = self.session.snapshot()
        except RunLimitExceeded as exc:
            print(f"run stopped (V8): {exc}")  # names the check and the measured value
            self._print_totals()
            return GateResult(ok=False, failed_checks=(f"run_limit:{exc.check}",))

        if verified is None:
            # exited without a clean verify (early click, blocked click, step cap, UNKNOWN) —
            # the form is still on screen in those cases, so re-read it now
            keys, index = build_field_index(last_snapshot)
            required = [k for k in keys if index[k]["required"] and index[k]["kind"] != "button"]
            if not (_has_drivable(index) or bool(filled)):
                verified = False  # nothing could be (or was) filled — never a vacuous pass
            else:
                verified = not self._final_problems(index, filled, required)
        gate = success_gate(
            required_fields_correct=verified,
            submit_found=_submit_found(last_snapshot),
            submit_clicked=submit_clicked,
            post_received=post_received,
            failed_fields=tuple(self.last_problems),
        )
        if not gate.ok:
            logger.warning("success gate failed: %s", ", ".join(gate.failed_checks))
        self._print_totals()
        return gate


def main(argv: list[str] | None = None) -> int:
    """Exit-check entry point: run Baseline A against a URL (see PR for the procedure)."""
    parser = argparse.ArgumentParser(description="Baseline A — AI on every step")
    parser.add_argument("url", help="form URL to fill")
    parser.add_argument(
        "--mock",
        action="store_true",
        help="mock full-submit path: Submit MAY be clicked (real domains are fill-only)",
    )
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--model", default="gpt-4o-mini")
    parser.add_argument(
        "--record",
        action="store_true",
        help="record verified actions into a playbook and save it after the run (learn-once)",
    )
    parser.add_argument("--store-root", default=None, help="playbook/answer store root (default: storage/)")
    parser.add_argument("--profile", default=None, help="profile JSON (default: ~/.jobagent/profile.json)")
    args = parser.parse_args(argv)
    if args.mock and not is_local_host(urlparse(args.url).hostname or ""):
        parser.error("--mock clicks Submit, so it is allowed on localhost only")
    try:
        profile = load_profile(args.profile)
    except ProfileError as exc:
        parser.error(str(exc))

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    run_id = args.run_id or uuid4().hex[:12]
    client = LLMClient(meter=Meter(), run_id=run_id)
    domain = urlparse(args.url).hostname or ""
    builder = PlaybookBuilder(ats_family(args.url)) if args.record else None
    started = time.perf_counter()
    with BrowserSession(expected_domain=domain, allow_submit=args.mock) as session:
        agent = BaselineA(
            client=client, session=session, profile=profile, model=args.model, run_id=run_id, builder=builder
        )
        gate = agent.run(args.url)
    append_manifest(  # a --record run IS our agent's learn leg; without it this is the Baseline A comparison run
        agent="ours" if args.record else "baseline_a",
        leg="learn" if args.record else "single",
        job=args.url,
        run_id=run_id,
        ok=gate.ok,
        failed_checks=gate.failed_checks,
        wall_seconds=time.perf_counter() - started,
        path=manifest_path_for(client.meter.path),
    )
    print(f"success gate: ok={gate.ok} failed_checks={list(gate.failed_checks)}")
    if builder is not None:
        if not gate.ok:
            print("playbook not saved (run gate failed) — a working playbook is never overwritten")
        else:
            save_playbook(builder, PlaybookStore(root=Path(args.store_root) if args.store_root else None))
    return 0 if gate.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
