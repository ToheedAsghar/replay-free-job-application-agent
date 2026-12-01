"""Baseline A — AI on every step: one metered LLM call per decision, shared success gate.

Every decision (which field, what value, when to submit) is an LLM call recorded by
the shared meter. Validation runs on every response (V1), every action is read back
(V2), the page state is classified (V3), and a failed step gets exactly one retry
with error feedback (V4). The run's verdict comes from the ONE shared success gate —
real-domain branch (Submit found ∧ not clicked) or mock branch (POST received).
"""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

from jobagent.browser.session import SUBMIT_LIKE, BrowserSession, SubmitBlockedError
from jobagent.config import REPO_ROOT, load_profile
from jobagent.llm.client import LLMClient
from jobagent.llm.meter import Meter
from jobagent.validation import ValidationError
from jobagent.validation.ai_output import validate_ai_output
from jobagent.validation.retry import run_with_one_retry
from jobagent.validation.verify import (
    PageState,
    classify_page_state,
    success_gate,
    verify_readback,
)

logger = logging.getLogger(__name__)

# canonical page label (lowercased) → profile path, for the gate's correctness check
CANONICAL_FIELDS = {
    "full name": ("standard", "full_name"),
    "email": ("standard", "email"),
    "phone": ("standard", "phone"),
    "city": ("standard", "city"),
}


def _unique(key: str, index: dict[str, dict[str, Any]]) -> str:
    if key not in index:
        return key
    n = 2
    while f"{key}#{n}" in index:
        n += 1
    return f"{key}#{n}"


def _selector_for(field: dict[str, Any]) -> str:
    if field.get("id"):
        return f"#{field['id']}"
    if field.get("name"):
        return f'[name="{field["name"]}"]'
    return ""


def build_field_index(snapshot: dict) -> tuple[list[str], dict[str, dict[str, Any]]]:
    """One unique V1 key per snapshot entry; radio groups collapse to a single key.

    Key preference: label (or fieldset legend for radios) → name → id. Buttons are
    keyed by their text. Returns (keys for validate_ai_output, key → execution entry).
    """
    index: dict[str, dict[str, Any]] = {}
    for field in snapshot.get("fields", []):
        ftype = field.get("type", "")
        if ftype == "radio":
            name = field.get("name") or field.get("id")
            if not name:
                continue
            existing = next((e for e in index.values() if e.get("kind") == "radio" and e.get("name") == name), None)
            if existing is not None:
                existing["required"] = existing.get("required") or bool(field.get("required"))
                continue
            key = _unique(field.get("legend") or field.get("label") or name, index)
            index[key] = {
                "kind": "radio",
                "name": name,
                "required": bool(field.get("required")),
                "selector": f'[name="{name}"]',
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
        entry: dict[str, Any] = {"kind": kind, "required": bool(field.get("required")), "selector": selector}
        if kind == "select":
            entry["options"] = list(field.get("options", []))
        index[key] = entry
    for button in snapshot.get("buttons", []):
        text = (button.get("text") or "").strip()
        if not text:
            continue
        index[_unique(text, index)] = {"kind": "button", "required": False, "selector": f'text="{text}"'}
    return list(index), index


def _submit_found(snapshot: dict) -> bool:
    return any(SUBMIT_LIKE.search(b.get("text", "")) for b in snapshot.get("buttons", []))


class BaselineA:
    """AI-every-step baseline: fill the form, then report through the shared success gate."""

    def __init__(
        self,
        *,
        client: LLMClient,
        session: BrowserSession,
        profile: dict,
        model: str = "gpt-4o-mini",
        run_id: str | None = None,
        max_steps: int = 30,
        upload_dir: Path | None = None,
    ) -> None:
        self.client = client
        self.session = session
        self.profile = profile
        self.model = model
        self.run_id = run_id or uuid4().hex[:12]
        self.max_steps = max_steps
        self.upload_dir = upload_dir if upload_dir is not None else (REPO_ROOT / "test_data")

    # ── prompting ────────────────────────────────────────────────────────

    def _messages(self, snapshot: dict, filled: dict[str, str], hint: str, feedback: str | None) -> list[dict]:
        system = (
            "You are driving a job application form, one action at a time. "
            "Answer ONLY from this profile JSON. Reply with exactly one JSON object and nothing else: "
            '{"action": "fill_text"|"select_option"|"check"|"uncheck"|"upload_file"|"click", '
            '"field": "<field key from the snapshot>", "value": "<answer>"}. '
            "Upload the resume FIRST, then fill the other fields (page auto-fill can overwrite them). "
            "When every required field is filled, use action click on the submit button. "
            f"Profile: {json.dumps(self.profile)}"
        )
        user = f"Form snapshot: {json.dumps(snapshot)}\nAlready filled: {json.dumps(filled)}\nNext: {hint}"
        if feedback:
            user += f"\nPrevious attempt failed: {feedback}\nFix it and reply again with one JSON object."
        return [{"role": "system", "content": system}, {"role": "user", "content": user}]

    # ── DOM helpers ──────────────────────────────────────────────────────

    def _read(self, entry: dict[str, Any], value: str | None = None) -> str:
        kind = entry["kind"]
        selector = entry["selector"]
        if kind == "radio":
            if value is not None:
                selector = f'{selector}[value="{value}"]'
            return self.session.page.evaluate(
                "s => { const el = document.querySelector(s); return el && el.checked ? el.value : ''; }",
                selector,
            )
        if kind == "button":
            return ""
        if kind == "checkbox":
            return self.session.page.evaluate(
                "s => { const el = document.querySelector(s); return el && el.checked ? 'checked' : 'unchecked'; }",
                selector,
            )
        return self.session.page.evaluate(
            "s => { const el = document.querySelector(s); return el ? el.value : ''; }", selector
        )

    @staticmethod
    def _kind_for(key: str) -> str:
        path = CANONICAL_FIELDS.get(key.lower())
        return "phone" if path == ("standard", "phone") else "text"

    def _expected(self, key: str, entry: dict[str, Any]) -> str | None:
        """Profile-expected value for a field; None = free text (presence only)."""
        if entry["kind"] == "file":
            return Path(self.profile["standard"]["resume_path"]).name
        if entry["kind"] == "radio" and entry.get("name") in self.profile.get("facts", {}):
            return str(self.profile["facts"][entry["name"]]["value"])
        path = CANONICAL_FIELDS.get(key.lower())
        if path:
            section, field = path
            return str(self.profile[section][field])
        return None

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
        raw = self.client.complete(
            purpose="step-decision",
            model=self.model,
            messages=self._messages(snapshot, filled, hint, feedback),
        )
        action = validate_ai_output(
            raw,
            fields=keys,
            options=self._options(index),
            allowed_upload_dir=self.upload_dir,
        )
        holder["field"] = action.get("field", "")
        if action["action"] == "click":
            return action  # executed by run() — Submit block / submit handling live there
        self._execute_and_verify(action, index[action["field"]])
        return action

    def _execute_and_verify(self, action: dict[str, Any], entry: dict[str, Any]) -> None:
        kind, selector, at = entry["kind"], entry["selector"], action["action"]
        value = action.get("value")
        page = self.session.page
        if kind == "button":
            raise ValueError(f"{at} cannot target button {action['field']!r} as a field action")

        if at == "fill_text":
            if kind not in ("text", "select"):
                raise ValueError(f"fill_text is not valid for {kind} field {action['field']!r}")
            if kind == "select":
                page.select_option(selector, str(value))
            else:
                page.fill(selector, str(value))
            actual = self._read(entry)
            verify_readback(
                action_type="fill_text",
                intended=str(value),
                actual=actual,
                kind=self._kind_for(action["field"]),
            )
        elif at == "select_option":
            if kind == "select":
                page.select_option(selector, str(value))
                actual = self._read(entry)
            elif kind == "radio":
                page.check(f'{selector}[value="{value}"]')
                actual = self._read(entry, str(value))
            else:
                raise ValueError(f"select_option is not valid for {kind} field {action['field']!r}")
            verify_readback(action_type="select_option", intended=str(value), actual=actual)
        elif at == "check":
            if kind == "radio":
                if value is None:
                    raise ValueError(f"radio check on {action['field']!r} requires a value")
                page.check(f'{selector}[value="{value}"]')
                actual = self._read(entry, str(value))
                verify_readback(action_type="select_option", intended=str(value), actual=actual)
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
            page.set_input_files(selector, str(value))
            verify_readback(action_type="upload_file", intended=str(value), actual=self._read(entry))

    # ── final verification + gate ────────────────────────────────────────

    def _final_problems(
        self, index: dict[str, dict[str, Any]], filled: dict[str, str], required: list[str]
    ) -> dict[str, str]:
        """Re-read every required field from the DOM and compare against the profile (V2).

        Returns {field_key: problem} — empty dict means every required field is correct.
        """
        problems: dict[str, str] = {}
        for key in required:
            entry = index[key]
            if key not in filled:
                problems[key] = "never filled"
                continue
            expected = self._expected(key, entry)
            try:
                if entry["kind"] == "file":
                    verify_readback(action_type="upload_file", intended=str(expected), actual=self._read(entry))
                elif entry["kind"] == "radio":
                    verify_readback(
                        action_type="select_option",
                        intended=str(expected),
                        actual=self._read(entry, filled[key]),
                    )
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

    def _post_received(self) -> bool:
        page = self.session.page
        try:
            page.wait_for_load_state("load", timeout=10_000)
            return json.loads(page.inner_text("body").strip()).get("status") == "received"
        except Exception:  # noqa: BLE001 — a missing/unparseable page is simply "not received"
            return False

    def _print_totals(self) -> None:
        totals = self.client.meter.totals(self.run_id)
        tokens = totals["prompt_tokens"] + totals["completion_tokens"]
        print(
            f"Baseline A run {self.run_id}: {totals['calls']} LLM calls, "
            f"{tokens} tokens ({totals['prompt_tokens']} prompt + {totals['completion_tokens']} completion), "
            f"cost ${totals['cost_usd']:.6f}"
        )

    # ── the run ──────────────────────────────────────────────────────────

    def run(self, url: str) -> Any:
        """Fill the form one LLM decision at a time; return the shared success gate result."""
        self.session.goto(url)
        filled: dict[str, str] = {}
        failed: set[str] = set()
        submit_clicked = False
        post_received: bool | None = False if self.session.allow_submit else None
        verified: bool | None = None  # final check result while the form is still on screen
        last_snapshot = self.session.snapshot()
        index: dict[str, dict[str, Any]] = {}

        for _ in range(self.max_steps):
            snapshot = last_snapshot
            keys, index = build_field_index(snapshot)
            required = [k for k in keys if index[k]["required"] and index[k]["kind"] != "button"]
            missing = [k for k in required if k not in filled and k not in failed]
            state = classify_page_state(
                required_remaining=len(missing),
                submit_found=_submit_found(snapshot),
                recognizable=bool(snapshot.get("fields")),
            )
            if state is PageState.UNKNOWN:
                break
            if state is PageState.PAGE_COMPLETE:
                # verify against the profile BEFORE the submit click replaces the page
                problems = self._final_problems(index, filled, required)
                if problems:
                    verified = False
                    for key in problems:
                        filled.pop(key, None)  # force a re-fill of wrong/empty fields
                    hint = f"These fields are wrong or empty — fix them: {sorted(problems)}"
                else:
                    verified = True
                    hint = "Every required field is filled and verified — click the submit button now."
            else:
                hint = f"Fill a required field that is still missing: {missing}"
            holder: dict[str, str] = {}

            def attempt(
                feedback: str | None = None,
                snapshot=snapshot,
                keys=keys,
                index=index,
                hint=hint,
                holder=holder,
            ) -> dict[str, Any]:
                return self._attempt(snapshot, keys, index, filled, hint, feedback, holder)

            outcome = run_with_one_retry(attempt, field="step-decision")
            if not outcome.ok:
                failed.add(holder.get("field", "(unparseable response)"))
                last_snapshot = self.session.snapshot()
                continue
            action = outcome.value
            if action["action"] == "click":
                entry = index[action["field"]]
                try:
                    if self.session.allow_submit:
                        with self.session.page.expect_navigation(wait_until="load", timeout=10_000):
                            self.session.click(entry["selector"])
                        submit_clicked = True
                        post_received = self._post_received()
                    else:
                        self.session.click(entry["selector"])  # hard Submit block fires here
                        submit_clicked = True
                except SubmitBlockedError:
                    break  # fill-only run: Submit found ∧ not clicked
                break
            filled[action["field"]] = str(action.get("value", ""))
            last_snapshot = self.session.snapshot()

        if verified is None:
            # exited without a clean verify (early click, blocked click, step cap) —
            # the form is still on screen in those cases, so re-read it now
            keys, index = build_field_index(last_snapshot)
            required = [k for k in keys if index[k]["required"] and index[k]["kind"] != "button"]
            verified = not self._final_problems(index, filled, required)
        gate = success_gate(
            required_fields_correct=verified,
            submit_found=_submit_found(last_snapshot),
            submit_clicked=submit_clicked,
            post_received=post_received,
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
    args = parser.parse_args(argv)

    run_id = args.run_id or uuid4().hex[:12]
    client = LLMClient(meter=Meter(), run_id=run_id)
    profile = load_profile()
    domain = urlparse(args.url).hostname or ""
    with BrowserSession(expected_domain=domain, allow_submit=args.mock) as session:
        agent = BaselineA(client=client, session=session, profile=profile, model=args.model, run_id=run_id)
        gate = agent.run(args.url)
    print(f"success gate: ok={gate.ok} failed_checks={list(gate.failed_checks)}")
    return 0 if gate.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
