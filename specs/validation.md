# Validation rules — V1–V8 (single source of truth)

**Single-copy statement:** the V1–V8 rule text lives only in this file. `docs/plan.md` and `README.md` link here; neither (nor any other document) duplicates the rules. A rule changes only by editing this file.

**Staging:** this file currently defines **V1–V4 + V8** (Phase 1). V5–V7 are staged for Phase 2 — see *Staging notes* at the end; they have no rule text yet.

## Review amendments (mandatory)

These amendments were required at review and are part of this spec from day one:

**(a) Sensitive categories — fixed answers only, never AI.** Gender, race, disability, veteran status, salary, how-did-you-hear, LGBTQ, pronouns, and criminal record/conviction questions are answered **only** from fixed test-profile values. The AI is never asked for them and AI output for them is never accepted. (Codified as rule V6 in Phase 2; the constraint applies from Phase 1 on.)

**(b) Matcher threshold is a starting guess.** The matcher's minimum score of **0.82** is a starting guess and must be tuned with tests before it is trusted. (Applies to rule V7, Phase 2.)

## Rules

### V1 — AI output validation (before use)

- **ID:** V1
- **Trigger:** every AI response, before any part of it is used to drive a browser action.
- **Behavior:** the response must pass **all** of the following, checked by code:
  1. **JSON parse** — the response parses as the expected JSON structure (no prose around it, no truncation).
  2. **Action vocabulary** — the action type is one of the allowed actions (e.g. fill text, select option, check/uncheck, upload file, click); anything else is rejected.
  3. **Field existence** — the target field exists and is unambiguous in the current page snapshot (exactly one match).
  4. **Real-option check** — a dropdown/select value is one of the **actual options present in the DOM** for that field; an upload action names a file that exists on disk.
- **Failure mode:** the response is discarded without side effects — it never reaches the page, memory, or playbooks. The failure feeds V4's one-retry ladder with the concrete error (which of the four checks failed, and why).

### V2 — Post-action verification (read-back)

- **ID:** V2
- **Trigger:** immediately after every executed action, before the next action is decided.
- **Behavior:** read the field back from the page and compare against the intended value, per action type:
  - **text/input** — the input's current value equals the intended text;
  - **dropdown / radio / checkbox** — the selected option/state equals the intended value;
  - **upload** — the field shows the uploaded file (name present);
  - **phone normalization** — phone comparisons ignore formatting: `(555) 123-4567` ≡ `5551234567` (both normalize to `5551234567` before comparison).
- **Failure mode:** the action is treated as failed even if it appeared to succeed (e.g. the page auto-filled or overwrote the value — a known real-form quirk). The failure feeds V4's one-retry ladder with the read-back mismatch.

### V3 — Page-end gate

- **ID:** V3
- **Trigger:** after each action (or batch of actions) on a page, before deciding the next step.
- **Behavior:** classify the page state into exactly one of:
  - **continue** — the form is still open with unfilled required fields → keep filling;
  - **page advanced** — the form moved to a new page/section → reset the per-page action counter and continue;
  - **page complete** — all required fields are filled and Submit is present → run the shared success gate (fill-only runs stop here, Submit is never clicked on real domains);
  - **unknown/broken** — the page state cannot be classified (navigation error, unexpected layout) → stop the run and report it.
- **Failure mode:** an unknown state **stops the run** with a report; the agent never keeps acting on a page it cannot classify, and never loops hoping the state resolves.

### V4 — One-retry ladder with error feedback (the only AI retry)

- **ID:** V4
- **Trigger:** any V1, V2, or V3 failure attributable to an AI response or an AI-driven action.
- **Behavior:** **exactly one retry** — the same request is re-sent with the specific error feedback appended (failed check + reason, e.g. "dropdown value `Maybe` not in options: Yes/No"). If the retry also fails → **field-fail**: mark the field as failed, log it, move on. This is the **only** retry system for AI anywhere in the agent; there is no second retry, no exponential backoff, no generic "try again" loop.
- **Failure mode:** after one retry, the field is failed permanently for this run. It is reported in the run summary. (The Phase 2 self-healing ladder is a separate, also-single-call mechanism for replay failures — it does not add retries to AI answers.)

### V8 — Run limits and domain check

- **ID:** V8
- **Trigger:** continuously during every run; checked before each AI call and each action.
- **Behavior:** **exactly these four checks**, no others:
  1. **Token cap per run** — cumulative metered tokens for the run; when exceeded → stop the run and report which limit tripped.
  2. **Dollar cap per run** — cumulative metered cost ($) for the run; when exceeded → stop the run and report which limit tripped.
  3. **Max actions per page** — actions executed on the current page; when exceeded → stop the run and report which limit tripped (prevents action loops on a stuck form).
  4. **Domain check** — before continuing, the browser's current URL must still be on the expected ATS domain; if the browser has **left the expected ATS domain** → stop the run immediately and report it.
- **Failure mode:** a tripped limit or domain violation **ends the run** with a clear report naming the check (token cap / dollar cap / max actions per page / domain check) and the measured value at the stop. The run is not paused, resumed, or silently continued.

## Staging notes (no rule text)

- **V5 — save-only-validated:** lands in Phase 2, when the memory/playbook store exists. Rule text will state that only answers that passed validation may be persisted.
- **V6 — sensitive fixed answers:** lands in Phase 2. Will codify review amendment (a): sensitive categories answered only from fixed test-profile values, never AI.
- **V7 — matcher safety:** lands in Phase 2, when the question matcher exists. Will cover the threshold (0.82 — a starting guess to be tuned with tests, per amendment (b)), guard keywords, and opposite pairs.

No rule text for V5–V7 exists anywhere yet — intentionally. They are written here, in Phase 2, alongside the code that implements them.
