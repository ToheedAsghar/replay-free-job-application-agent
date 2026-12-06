# Validation rules — V1–V8 (single source of truth)

**Single-copy statement:** the V1–V8 rule text lives only in this file. `docs/plan.md` and `README.md` link here; neither (nor any other document) duplicates the rules. A rule changes only by editing this file.

**Staging:** this file defines **V1–V8** — V1–V4 + V8 written in Phase 1; V5–V7 written in Phase 2 (when the matcher and memory store exist).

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
  4. **Real-option check** — a dropdown/select value is one of the **actual options present in the DOM** for that field; an upload action names a file that exists on disk and is the resume file named in the profile — no other file, not even one in the same folder (a replayed upload step always uploads that file, whatever the playbook recorded).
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

### V5 — Save-only-validated (persistence gate)

- **ID:** V5
- **Trigger:** any write to persistent storage — saved answers, playbook entries, memory — at the moment the write is about to happen.
- **Behavior:** only content that **passed validation** may be persisted:
  1. an AI answer — only after V1 passed (and V2, for an action that executed);
  2. a matcher-derived answer — only after the match passed V7's threshold and safety checks;
  3. a sensitive-category answer — only as a fixed profile value under V6;
  4. a recorded playbook step (or a Phase 3 repaired selector) — only after the underlying action passed V1 **and** its V2 read-back succeeded.
  Everything else (V1/V2 failures, V4 field-fails, sub-threshold matches) exists only in the run log and is never written.
- **Failure mode:** a persistence attempt carrying unvalidated content is refused by code before the store is touched. The invariant is asserted by a storage-diff test: **a failed V1 answer never reaches memory/playbooks**.

### V6 — Sensitive categories: fixed answers only, never AI

- **ID:** V6
- **Trigger:** two points — (1) when building anything the AI sees (prompt, snapshot sent for a decision), and (2) when accepting an AI response — for any question in a sensitive category: gender, race, disability, veteran status, salary, how-did-you-hear, LGBTQ, pronouns, criminal record/conviction, consent to demographic-data collection, and agreement to a candidate privacy policy (both user-set profile values; narrow patterns, other consent boxes are not covered). How-did-you-hear covers "how did you (first) hear / learn / find out" (Phase 5).
- **Behavior:**
  1. **Never asked** — sensitive questions **and their answers** are excluded from everything the AI is shown: the question text in prompts and snapshots, `profile["sensitive"]` itself, and already-filled sensitive values. They are answered by code from the fixed profile values, and **zero LLM calls** are metered for them.
  2. **Never accepted** — AI output naming a sensitive field is rejected before use, exactly as if it had failed V1.
- **Failure mode:** rejected AI output never reaches the page and, under V5, never reaches storage. If a fixed profile value cannot satisfy the field (e.g. the option is absent from the DOM), the field **fails honestly and is reported** — there is no AI fallback for a sensitive answer. A profile value may list fallbacks; for a dropdown the first one that maps to a live option by meaning (V7) is used. (Codifies review amendment (a), which has applied since Phase 1.)

### V7 — Matcher safety (threshold, guard keywords, opposite pairs)

- **ID:** V7
- **Trigger:** every question-matcher decision — matching a page question to a canonical question or saved answer, and mapping a profile value onto a dropdown option.
- **Behavior:**
  1. **Minimum score 0.82** — a match below the threshold is **no match**: the question is treated as new (one metered AI call through V1/V4, then V5). The 0.82 value is a **starting guess that must be tuned with the tests before it is trusted** (amendment (b)); a forced match at any score is forbidden.
  2. **Guard keywords** — guard words in the question override similarity: they pin the question's meaning, and a match that conflicts with a guard is rejected rather than accepted on score alone.
  3. **Opposite pairs** — at minimum: authorized-to-work ↔ require-sponsorship, relocate ↔ no-relocate, veteran ↔ not. An answer drawn from one side of a pair can **never** satisfy the other side (a "yes" can never select a sponsorship-required option); a cross-pair attempt is rejected outright and reported.
  4. **Value → option by meaning** — profile values map to dropdown options through accepted wordings, never raw string equality.
- **Failure mode:** a sub-threshold, guard-conflicting, or cross-opposite-pair decision is rejected: the question falls back to the new-question path (one metered AI call, V1, then V5) or the field fails — never a silent wrong match. **V6 takes precedence:** if the field is sensitive (e.g. the veteran ↔ not pair), there is **no AI fallback** — the field fails directly under V6, and V7's fallback path never routes a sensitive field to the LLM.

### V8 — Run limits and domain check

- **ID:** V8
- **Trigger:** continuously during every run; checked before each AI call and each action.
- **Behavior:** **exactly these four checks**, no others:
  1. **Token cap per run** — cumulative metered tokens for the run; when exceeded → stop the run and report which limit tripped.
  2. **Dollar cap per run** — cumulative metered cost ($) for the run; when exceeded → stop the run and report which limit tripped.
  3. **Max actions per page** — actions executed on the current page; when exceeded → stop the run and report which limit tripped (prevents action loops on a stuck form).
  4. **Domain check** — before continuing, the browser's current URL must still be on the expected ATS domain; if the browser has **left the expected ATS domain** → stop the run immediately and report it.
- **Failure mode:** a tripped limit or domain violation **ends the run** with a clear report naming the check (token cap / dollar cap / max actions per page / domain check) and the measured value at the stop. The run is not paused, resumed, or silently continued.
