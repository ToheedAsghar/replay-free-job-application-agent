"""Baseline B — AI once per page, no memory.

One metered call per page returns every action for that page as a JSON array. Each action
then goes through the same checks as Baseline A: V1 validation, execution, V2 read-back.
V4 allows exactly one retry of the page call, carrying the concrete errors of the fields
that failed; a field that fails twice is reported and the run moves on. Sensitive answers
are filled by code from the fixed profile (V6) and never reach the model. The verdict
comes from the same shared success gate as Baseline A and the learn-once agent.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import time
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

from playwright.sync_api import TimeoutError as PlaywrightTimeout

from jobagent.baseline.agent_a import (
    BaselineA,
    _alias_map,
    _has_drivable,
    _llm_visible_snapshot,
    _submit_found,
    build_field_index,
    mock_post_received,
    model_keys,
)
from jobagent.browser.session import SUBMIT_LIKE, BrowserSession, SubmitBlockedError, is_local_host
from jobagent.config import ProfileError, hide_local_paths, llm_profile, load_profile
from jobagent.llm.client import LLMClient
from jobagent.llm.meter import Meter
from jobagent.metrics.manifest import append_manifest, manifest_path_for
from jobagent.validation import ValidationError
from jobagent.validation.ai_output import validate_ai_output
from jobagent.validation.retry import RunLimitExceeded
from jobagent.validation.verify import GateResult, success_gate

logger = logging.getLogger(__name__)

MAX_PAGES = 5  # one page call per page: a form longer than this is reported, not looped on


class BaselineB(BaselineA):
    """AI-once-per-page baseline. Reuses Baseline A's execution, read-back and gate."""

    label = "Baseline B"

    # ── prompting ────────────────────────────────────────────────────────

    def _page_messages(self, snapshot: dict, filled: dict[str, str], feedback: str | None) -> list[dict]:
        visible_filled = self._model_filled(filled)  # V6, and no custom dropdown
        system = (
            "You are filling ONE page of a job application form. Answer ONLY from this profile JSON. "
            "Reply with exactly one JSON array and nothing else (no code fences, no prose), one element per field to act on: "
            '{"action": "fill_text"|"select_option"|"check"|"uncheck"|"upload_file"|"click", '
            '"field": "<the field\'s label text exactly as shown in the snapshot — not the name/id attribute>", '
            '"value": "<answer>"}. '
            "For select and radio fields give the option's label text exactly as shown, not its value attribute. "
            "Upload the resume FIRST, then fill the other fields (page auto-fill can overwrite them). "
            "Finish with a click on the submit button. "
            f"Profile: {json.dumps(llm_profile(self.profile))}"
        )
        user = (
            f"Form snapshot: {json.dumps(_llm_visible_snapshot(snapshot))}\n"
            f"Already filled: {json.dumps(visible_filled)}"
        )
        if feedback:
            user += f"\nThese actions failed: {feedback}\nReply again with a JSON array holding ONLY corrected actions."
        user = hide_local_paths(user, self.profile)
        return [{"role": "system", "content": system}, {"role": "user", "content": user}]

    def _page_call(self, snapshot: dict, filled: dict[str, str], feedback: str | None) -> list[Any]:
        """One metered page call → the parsed action array (ValidationError if it is not one)."""
        self.guard.check_budget()  # V8: token cap + dollar cap before every AI call
        raw = self.client.complete(
            purpose="step-decision", model=self.model, messages=self._page_messages(snapshot, filled, feedback)
        )
        text = raw.strip() if isinstance(raw, str) else raw
        if isinstance(text, str) and text.startswith("```"):  # a fenced array is observed model behaviour
            text = re.sub(r"\s*```$", "", re.sub(r"^```[a-zA-Z]*\s*", "", text))
        try:
            parsed = json.loads(text)
        except (json.JSONDecodeError, TypeError) as exc:
            raise ValidationError("V1", f"response is not valid JSON: {exc}") from exc
        if not isinstance(parsed, list):
            raise ValidationError("V1", f"response is not a JSON array: {type(parsed).__name__}")
        return parsed

    # ── one action: V1 → execute → V2 ────────────────────────────────────

    def _prepare(self, item: Any, keys: list[str], index: dict[str, dict[str, Any]]) -> Any:
        """Resolve label aliases and the resume placeholder, as Baseline A does for its one action."""
        if not (isinstance(item, dict) and isinstance(item.get("field"), str)):
            return item
        item = dict(item)
        visible = {k: index[k] for k in keys}  # V6 defense-in-depth: sensitive keys never alias
        item["field"] = _alias_map(visible).get(item["field"].strip().casefold(), item["field"])
        if self.resume is not None and item.get("action") == "upload_file" and item.get("value") == self.resume.name:
            item["value"] = str(self.resume)
        return item

    def _apply(
        self, item: Any, keys: list[str], index: dict[str, dict[str, Any]], filled: dict[str, str]
    ) -> tuple[dict[str, Any] | None, str]:
        """(click action, "") for a click; (None, "") when applied; (None, error) when it failed."""
        item = self._prepare(item, keys, index)
        label = str(item.get("field", "?")) if isinstance(item, dict) else "?"
        try:
            action = validate_ai_output(
                json.dumps(item),
                fields=keys,
                options=self._options(index),
                allowed_uploads=self.allowed_uploads,
            )
            label = action["field"]
            if action["action"] == "click":
                return action, ""
            self._execute_and_verify(action, index[action["field"]])
            self.guard.note_action()  # V8: max actions per page
            filled[action["field"]] = str(action.get("value", ""))
            return None, ""
        except RunLimitExceeded:
            raise
        except Exception as exc:  # noqa: BLE001 — one field fails, the page goes on (V1 / V2 / V4)
            logger.warning("action on %r failed: %s", label, exc)
            return None, f"{label}: {exc}"

    def _click(self, action: dict[str, Any], index: dict[str, dict[str, Any]]) -> tuple[bool, bool | None, bool]:
        """Execute a click. Returns (submit_clicked, post_received or None, stop)."""
        entry = index[action["field"]]
        is_submit = bool(SUBMIT_LIKE.search(action["field"]))
        try:
            if is_submit and self.session.allow_submit:
                try:
                    with self.session.page.expect_navigation(wait_until="load", timeout=10_000):
                        self.session.click(entry["selector"])
                except PlaywrightTimeout:
                    return True, False, True  # the form refused the submit: no POST, a failed gate, not a crash
                self.guard.note_action()
                return True, mock_post_received(self.session.page), True
            self.session.click(entry["selector"])  # real mode: the hard Submit block fires here
            self.guard.note_action()
            if is_submit:
                return True, None, True
            self.session.page.wait_for_load_state("load")
            return False, None, False
        except SubmitBlockedError:
            return False, None, True  # fill-only run: Submit found ∧ not clicked

    # ── the run ──────────────────────────────────────────────────────────

    def run(self, url: str) -> GateResult:
        """Fill the form one page call at a time; return the shared success gate result."""
        self.session.goto(url)
        filled: dict[str, str] = {}
        submit_clicked = False
        post_received: bool | None = False if self.session.allow_submit else None
        last_snapshot = self.session.snapshot()
        last_url = self.session.page.url
        pages_ok = True  # every page's required fields re-read correct BEFORE its click (V2)
        failed_fields: dict[str, str] = {}
        dropdowns_failed: set[str] = set()  # custom dropdowns the profile could not answer (named by the gate)
        try:
            for _ in range(MAX_PAGES):
                snapshot = last_snapshot
                keys, index = build_field_index(snapshot)
                self._fill_sensitive(index, filled)  # V6: by code, never offered to the model
                self._fill_dropdowns(index, filled, dropdowns_failed)  # Phase 5: from the profile, by code
                llm_keys = model_keys(keys, index)
                if self.session.page.url != last_url:
                    self.guard.reset_page_actions()
                    last_url = self.session.page.url
                if not (_has_drivable(index) or filled):
                    break  # nothing on this page the agent can drive
                page_required = [k for k in keys if index[k]["required"] and index[k]["kind"] != "button"]
                clicks: list[dict[str, Any]] = []
                errors: dict[str, str] = {}
                feedback: str | None = None
                for attempt in range(2):  # the page call, plus at most ONE retry (V4)
                    try:
                        items = self._page_call(snapshot, filled, feedback)
                    except ValidationError as exc:
                        errors = {"(response)": str(exc)}
                        feedback = str(exc)
                        continue
                    errors = {}
                    for item in items:
                        click, error = self._apply(item, llm_keys, index, filled)
                        # a "corrected actions only" retry reply has no click: keep the first reply's
                        if click is not None and click["field"] not in {c["field"] for c in clicks}:
                            clicks.append(click)
                        elif error:
                            errors[error.split(":", 1)[0]] = error
                    if not errors:  # a reply with no bad action can still have left a required field out (V2)
                        problems = self._final_problems(index, filled, page_required)
                        # V6: a sensitive field the code could not fill is never named to the model, nor is a custom
                        # dropdown (filled by code) — pages_ok still counts both
                        errors = {k: f"{k}: {p}" for k, p in problems.items() if k in llm_keys}
                    if not errors:
                        break
                    feedback = "; ".join(errors.values())
                for field, error in errors.items():
                    logger.warning("field-fail (V4): %s", error)
                # verify against the profile BEFORE a click replaces the page
                page_problems = self._final_problems(index, filled, page_required)
                if page_problems:
                    failed_fields.update(page_problems)  # named by the gate
                pages_ok = pages_ok and not page_problems
                stop = False
                advanced = False
                if not pages_ok:
                    clicks = []  # like Baseline A: an unverified page is never submitted or advanced
                    stop = True
                for click in clicks:
                    clicked, post, stop = self._click(click, index)
                    submit_clicked = submit_clicked or clicked
                    post_received = post if post is not None else post_received
                    if stop:
                        break
                    advanced = True
                if stop or not advanced:
                    break
                last_snapshot = self.session.snapshot()
        except RunLimitExceeded as exc:
            print(f"run stopped (V8): {exc}")
            self._print_totals()
            return GateResult(ok=False, failed_checks=(f"run_limit:{exc.check}",))

        if not submit_clicked:
            last_snapshot = self.session.snapshot()  # the form is still on screen
        keys, index = build_field_index(last_snapshot)
        verified = pages_ok and (_has_drivable(index) or bool(filled))  # never a vacuous pass
        gate = success_gate(
            required_fields_correct=verified,
            submit_found=_submit_found(last_snapshot),
            submit_clicked=submit_clicked,
            post_received=post_received,
            failed_fields=tuple(failed_fields),
        )
        if not gate.ok:
            logger.warning("success gate failed: %s", ", ".join(gate.failed_checks))
        self._print_totals()
        return gate


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Baseline B — AI once per page")
    parser.add_argument("url", help="form URL to fill")
    parser.add_argument("--mock", action="store_true", help="mock full-submit path (localhost only)")
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--model", default="gpt-4o-mini")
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
    started = time.perf_counter()
    with BrowserSession(expected_domain=domain, allow_submit=args.mock) as session:
        gate = BaselineB(client=client, session=session, profile=profile, model=args.model, run_id=run_id).run(args.url)
    append_manifest(
        agent="baseline_b",
        job=args.url,
        run_id=run_id,
        ok=gate.ok,
        failed_checks=gate.failed_checks,
        wall_seconds=time.perf_counter() - started,
        path=manifest_path_for(client.meter.path),
    )
    print(f"success gate: ok={gate.ok} failed_checks={list(gate.failed_checks)}")
    return 0 if gate.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
