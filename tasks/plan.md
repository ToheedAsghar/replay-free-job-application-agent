# Implementation Plan: Phase 1 (complete), Phase 2 (complete), and Phase 3 — Transfer and heal

## Overview

PRs 1–3 of 8 are merged: `specs/validation.md` (V1–V4 + V8), pinned deps + `jobagent/config.py` + `test_data/profile.json` (+ resume.pdf), and the review fixes. This plan covers the **remaining six Phase-1 PRs** in `PHASES.md` dependency order, ending at the Phase 1 exit check (Baseline A fills the mock form and one real Greenhouse form, fill-only, tokens/cost printed). Source of truth for requirements: `docs/plan.md` (Validation layer, Phases, test suite) and `specs/validation.md`. Phase 3 must start by **2026-12-03 02:27 PKT** — this plan must finish before then.

## Architecture Decisions

- **One branch + one PR per task** below (names already fixed in `PHASES.md`), squash merge, user approval before every merge, `gh pr create` with full description incl. pasted `make lint` / `make test` outputs. Never commit to `main`.
- **TDD everywhere**: failing test first, minimal implementation, full suite green, one `docs:`/`feat:`/`test:` commit per slice, no co-authored trailers.
- **Shared LLM client + meter** (`jobagent/llm/`): every agent (Baseline A/B, learn-once, repair) goes through the same client so token/cost comparison is honest. One JSONL row per call at `storage/runs/tokens.jsonl` (gitignored): `run_id, purpose, model, prompt_tokens, completion_tokens, cost_usd, latency_ms, timestamp`.
- **`pricing.json`** holds *published* OpenAI prices (static config); `cost_usd` is computed from metered tokens × published price. All *run outputs* are measured numbers — unit tests never call the real API (mock at the SDK boundary).
- **One shared success gate** in `jobagent/validation/verify.py`: `all required fields correct ∧ Submit found ∧ Submit not clicked` (real) / `POST received` (mock); logs **which check** failed; all three agents call it.
- **V8 split** (per plan repo tree): token/$ caps + max-actions-per-page live in `validation/retry.py`; the **domain check** lives in `browser/session.py`. Both stop the run and report which limit tripped.
- **Single-copy rule**: validation rule text exists only in `specs/validation.md`; code tests cite rule IDs (V1…V8), never restate rules.
- **V5–V7 are Phase 2** — this plan must not implement them.

## Task List

### Phase A — Metering and validation (the never-cut core)

- [x] **Task 1: `add-token-meter`** — `jobagent/llm/client.py` + `meter.py` + `pricing.json` (+ `config.load_pricing()`), tests.
  - *Acceptance criteria:*
    - [x] `jobagent/llm/pricing.json` exists with input/output $ per 1M tokens for `gpt-4o-mini` and `gpt-4o` (published prices)
    - [x] `meter.record(...)` appends exactly one JSONL row per call with all 8 fields; `cost_usd` math verified against pricing (known token counts → exact $)
    - [x] `client.complete(run_id, purpose, model, ...)` wraps the OpenAI SDK and always records through the meter — including when the call fails (failure rows carry an error marker)
    - [x] Missing model in pricing raises a clear error; `.env` key is read via existing `config.get_api_key()`; no real network in tests
  - *Verification:* `pytest tests/test_meter.py tests/test_client.py`; full `make lint` + `make test`
  - *Dependencies:* PR 2 (done) — `config.py`
  - *Files:* `jobagent/llm/__init__.py`, `client.py`, `meter.py`, `pricing.json`; `jobagent/config.py` (+`load_pricing`); `tests/test_meter.py`, `tests/test_client.py`
  - *Scope:* M (4–6 files)

- [x] **Task 2: `implement-validation-rules`** — `jobagent/validation/`: V1 `ai_output.py`; V2 read-back + V3 page gate + shared success gate `verify.py`; V4 one-retry ladder + V8 run limits `retry.py`, tests.
  - *Acceptance criteria (mirrors plan's validation suite):*
    - [x] V1 rejects: invalid JSON, illegal action, missing-or-ambiguous field, dropdown value not in DOM options, upload file missing — each with the specific error fed to V4
    - [x] V2 read-back per action type incl. phone normalization `(555) 123-4567` ≡ `5551234567`
    - [x] V3 page-end gate states (continue / page advanced / page complete / unknown→stop) each covered
    - [x] V4: exactly one retry with error feedback, then field-fail; no other AI retry exists anywhere
    - [x] V8: token cap, dollar cap, max actions per page each stop an over-budget run **and report which check tripped**; domain check stops a run that leaves the expected ATS domain
    - [x] Shared success gate: each of the three checks fails independently and the log names the failed check
    - [x] Tests cite `specs/validation.md` rule IDs; no rule text duplicated outside the spec
  - *Verification:* `pytest tests/test_validation_*.py`; full `make lint` + `make test`
  - *Dependencies:* Task 1 (V8 $/token caps consume meter state)
  - *Files:* `jobagent/validation/{__init__,ai_output,verify,retry}.py`; `tests/test_validation_{ai_output,verify,retry}.py`
  - *Scope:* L — split into 3 commits (V1 → V2/V3/gate → V4/V8), one PR

**Checkpoint A (after Tasks 1–2):** full suite green; V1–V4 + V8 all have passing tests against the spec; PRs merged with local check outputs. *Review with user before continuing.*

### Phase B — Browser, mock, docs

- [x] **Task 3: `add-browser-session`** — `jobagent/browser/session.py` (Playwright headless chromium, screenshots, waits, **hard Submit block** on real domains, **domain check** (V8), break-injection hook) + `snapshot.py` (form-scoped a11y snapshot → compact JSON, NOT full page), tests.
  - *Acceptance criteria:*
    - [x] Submit-like click on a real domain **fails**; the same click on the mock/local domain is allowed (flag-controlled)
    - [x] Domain check: navigation off the expected ATS domain stops the session with a report
    - [x] Snapshot is form-scoped compact JSON (asserts it does not include full-page boilerplate — this is where tokens go)
    - [x] `playwright install chromium` documented in the PR; session works headless
  - *Verification:* `pytest tests/test_browser_*.py` (Playwright sync API against a local `data:`/file page — no real sites in tests); full `make lint` + `make test`
  - *Dependencies:* Task 2 (calls V8 domain check / stop-report contract)
  - *Files:* `jobagent/browser/{__init__,session,snapshot}.py`; `tests/test_browser_{session,snapshot}.py`
  - *Scope:* M (4 files)

- [x] **Task 4: `add-mock-ats`** — `mock_ats/` minimal FastAPI variant A: Greenhouse-like form (standard fields + resume upload + custom question) with the **full-submit path** (the only place Submit is ever clicked).
  - *Acceptance criteria:*
    - [x] `uvicorn mock_ats.app:app` serves a fillable form; POST on submit returns/records `received` (the mock success-gate signal)
    - [x] FastAPI `TestClient` tests: form renders, field types present, submit POST accepted
    - [x] README-level run instructions in the PR description (no README rewrite yet — Phase 4)
  - *Verification:* `pytest tests/test_mock_ats.py`; full `make lint` + `make test`
  - *Dependencies:* None (parallelizable with Tasks 2–3; kept serial per PR-approval workflow)
  - *Files:* `mock_ats/{__init__,app}.py` + templates or inline HTML; `tests/test_mock_ats.py`
  - *Scope:* S–M (3–4 files)

- [x] **Task 5: `document-edge-cases`** — `docs/edge-cases.md` starting list from the plan intro, each marked **handled / tested / known limitation**.
  - *Acceptance criteria:*
    - [x] All 10 starting entries present: custom dropdowns, searchable dropdowns, resume upload + auto-fill overwrite, iframes, shadow DOM, conditional fields, captcha, apply opening a new tab, selector matching two elements, healed target being the wrong field
    - [x] Each has a status + one-line pointer (which test / which mechanism, e.g. hard Submit block, read-back-after-upload)
    - [x] States explicitly which entries are still **known limitations** (honest, not aspirational)
  - *Verification:* manual read-through vs plan line; full `make lint` + `make test`
  - *Dependencies:* Tasks 3–4 (statuses reflect what exists)
  - *Files:* `docs/edge-cases.md`
  - *Scope:* S (1 file)

**Checkpoint B (after Tasks 3–5):** full suite green; browser session blocks Submit and checks domain on local pages; mock ATS fills+submits under `TestClient`; edge-cases doc complete. *Review with user before continuing.*

### Phase C — Baseline A and exit check

- [x] **Task 6: `add-baseline-agent-a`** — `jobagent/baseline/agent_a.py`: AI on every step, wired to the **shared success gate** + **meter**; real-form exit procedure (Greenhouse, fill-only, read-back).
  - *Acceptance criteria:*
    - [x] Agent drives a form end-to-end against the mock ATS: every step is an LLM call recorded by the meter; final result comes from the shared success gate
    - [x] On a real domain, Submit is **never** clicked (hard Submit block enforced); resume-upload quirk handled: other fields filled **after** upload finishes, then **every field read back**
    - [x] Run output prints tokens + cost measured from the meter (JSONL row count == number of LLM calls)
    - [x] Exit-check procedure scripted/documented: mock fill + one seeded-random real Greenhouse job, fill-only
    - [x] Question text visible to the matcher on the mock form: the work-auth question lives in `<fieldset><legend>`, which `snapshot.py` (Task 3) does not capture — extend the snapshot (or map radio `name` → question text) before relying on the matcher there
  - *Verification:* `pytest tests/test_baseline_a.py` (mock, with SDK mocked); full `make lint` + `make test`; **manual exit-check run** for the Phase 1 gate
  - *Files:* `jobagent/baseline/{__init__,agent_a}.py`; `tests/test_baseline_a.py`; `PHASES.md` (exit-check log)
  - *Scope:* M (3–4 files)

**Checkpoint C — Phase 1 exit check (user present):**
- [x] Baseline A fills the **mock** form (POST received) with tokens/cost printed
- [x] Baseline A fills **one real Greenhouse form** — fill-only, Submit found ∧ not clicked, other fields filled after resume upload, all fields verified by read-back
- [x] `PHASES.md` Phase 1 exit-check result logged; user approves phase close → Phase 2 starts

## Phase 2 — Learn and replay

Context: `docs/plan.md` (Phase 2, Key mechanics, Demo scenarios, Research doc). Single-copy rule unchanged: validation rule text lives only in `specs/validation.md`. One branch + one PR per task; TDD; paste `make lint` + `make test` into every PR description. **Phase 3 must start by 2026-12-03 02:27 PKT.**

- [x] **Task 7: `add-v5-v7-validation-spec`** — V5 (save-only-validated), V6 (sensitive fixed answers), V7 (matcher safety) rule text into `specs/validation.md`, replacing the *Staging notes* section.
  - *Acceptance criteria:*
    - [x] V5: only answers that passed validation may be persisted to memory/playbooks; a failed V1 answer never reaches storage (storage diff asserted when the store lands)
    - [x] V6: codifies review amendment (a) — gender, race, disability, veteran status, salary, how-did-you-hear, LGBTQ, pronouns, criminal record/conviction answered only from fixed profile values; the AI is never asked for them and AI output for them is never accepted
    - [x] V7: matcher safety — minimum score **0.82 as a starting guess tuned with tests** (amendment (b)), guard keywords, opposite pairs (authorized-to-work ↔ require-sponsorship, relocate ↔ no-relocate, veteran ↔ not)
    - [x] *Staging notes* section removed (no "no rule text exists yet" claim remains); V1–V4 + V8 and the amendments untouched; no rule text added anywhere else
  - *Verification:* read-through vs `docs/plan.md` Phase 2 + spec amendments; full `make lint` + `make test`
  - *Dependencies:* none (spec first, mirroring Phase 1 PR 1)
  - *Files:* `specs/validation.md`
  - *Scope:* S (1 file)

- [x] **Task 8: `add-recorder-and-playbook-store`** — recorder → per-field playbook builder (incl. per-selector-type success counters) + page fingerprint + gitignored store; V5 enforced.
  - *Acceptance criteria:*
    - [x] Recorded actions become per-field playbook entries (field → ordered steps with selector strategies and intended values)
    - [x] Per-selector-type success counters per field; winning selector promoted to rank 1 (feeds research Q5, "best path")
    - [x] Page fingerprint (ats_family: URL/DOM signature) gates reuse — same fingerprint → same playbook routed
    - [x] Store under gitignored `storage/`; only validated entries persisted — **V5 storage-diff test: a failed V1 answer never reaches the store**
    - [x] Round-trip: build a playbook from a recorded run → serialize → reload → identical
  - *Verification:* `pytest` on the recorder/playbook/store tests (names at implementation); full `make lint` + `make test`
  - *Dependencies:* Task 7 (V5 rule text)
  - *Files:* `jobagent/recorder/` (builder, fingerprint, store) + tests — exact split at implementation
  - *Scope:* M

- [x] **Task 9: `add-replay-executor`** — replay executor: per-field routing incl. free-text templates; zero-LLM for learned fields.
  - *Acceptance criteria:*
    - [x] Matching fingerprint → every learned field replays from the playbook with **0 LLM calls** (meter rows prove it)
    - [x] Per-field routing: standard fields via playbook; custom questions fall through to the matcher (Task 10) or fail honestly
    - [x] Common free-text questions answered from code templates — shown as template, **0 tokens**
    - [x] **Determinism:** two replays of the same job produce identical intent/value action logs (asserted)
    - [x] A failed replay step reports which field/selector failed — no silent skips
  - *Verification:* `pytest` on the replay tests (names at implementation); full `make lint` + `make test`
  - *Dependencies:* Task 8
  - *Files:* `jobagent/replay/` + tests — names at implementation
  - *Scope:* M

- [x] **Task 10: `add-question-matcher`** — question matcher + profile facts + value→dropdown-option mapping by meaning; V7 safety tested.
  - *Acceptance criteria:*
    - [x] Normalization (casefold) + rapidfuzz + token-set overlap + synonym table (seeded: US ↔ United States, "right to work" ↔ "authorized to work", …) against a ~15-entry canonical question list; **no embeddings unless tests fail**
    - [x] Fact questions map via each fact's `accepted_wordings`; known questions → saved answers; truly new question → one metered AI call → V1-validated → saved (V5) → immediate re-run at **0 calls**
    - [x] Minimum score **0.82 starting guess tuned with the tests**
    - [x] V7 guard keywords + opposite-pair tests: authorized-to-work ↔ require-sponsorship, relocate ↔ no-relocate, veteran ↔ not — a "yes" can never select a sponsorship-required option
    - [x] Value → option mapping by **meaning** (accepted wordings), never raw string equality; opposite-pair test included
    - [x] Test cases built from **real Greenhouse `?questions=true` texts**, committed as fixtures (tests run offline)
    - [x] Sensitive categories (V6) trigger **zero LLM calls** — routed to fixed profile values
    - [x] `ReplayExecutor` fall-through widened beyond `kind == "text"`: required select/radio/checkbox fields route through the matcher with value→option mapping applied (Task 9 review FYI — `jobagent/replay/executor.py` text-only filter lifted)
  - *Verification:* `pytest` on the matcher/mapping tests (names at implementation); full `make lint` + `make test`
  - *Dependencies:* Tasks 7 (V7), 8 (store for saved answers)
  - *Files:* `jobagent/matcher/` + committed question-text fixtures — names at implementation
  - *Scope:* L

- [x] **Task 11: `add-research-doc-skeleton`** — `docs/research.md` skeleton (≤5pp) answering Q1, 2, 3, 5, 6, 8; measured numbers left as explicit Phase-4 slots.
  - *Acceptance criteria:*
    - [x] All six skeleton questions present with structure; Q6 existing-tools survey cites Playwright (substrate), Stagehand/Agent-E (borrow), browser-use/Skyvern/computer-use (the paradigm we beat), UiPath record-replay + OPAL/form-taxonomy + WebLists/TESSARA (closest prior work + gap: per-field playbook, zero-LLM replay, transfer, self-heal, honest token accounting)
    - [x] Q8 roadmap (week 1 / month 1 / month 3); every measured-number slot explicitly marked "measured in Phase 4" — **no estimates**
  - *Verification:* read-through vs `docs/plan.md` "Research doc"; full `make lint` + `make test`
  - *Dependencies:* none (parallelizable; kept serial per PR-approval workflow)
  - *Files:* `docs/research.md`
  - *Scope:* S

**Checkpoint D — Phase 2 exit check (user present):**
- [x] Full suite green; V7 matcher-safety tests pass against `specs/validation.md`; determinism (two identical replay action logs) asserted
- [x] **Exit check:** second Greenhouse company filled with **near-zero tokens**; two replays give identical action logs — result logged in `PHASES.md`; user approves → Phase 3 starts
- [ ] Time gate: Phase 3 starts by 2026-12-03 02:27 PKT — cut order if behind: Baseline B → mock extras; **never cut**: validation layer, real-form replay — **MISSED**: exit check completed 2026-12-03 ~08:00 PKT (3 bug-fix cycles, PR #19); noted in `PHASES.md`

## Phase 3 — Transfer and heal

Context: `docs/plan.md` Phase 3 + Demo scenario 4. **Already delivered in Phase 2 — no rework:** the new-field path (one metered call → V5-saved → 0 on re-run — proven in the exit check: "Preferred Name" cost 1 call · 363 tokens · $0.000063, then free) and paraphrased-question matching (matcher synonym table + `tests/test_matcher.py`). Phase 3 delivers the remaining two: the **self-healing ladder** and the **break-surface + broken-flow demo**. One branch + one PR per task; TDD; paste `make lint` + `make test` into every PR description. Cut order if behind: Baseline B → mock extras (both Phase 4); **never cut**: validation layer, real-form replay. Plan-sanctioned break-surface fallbacks if the primary copy misbehaves: route interception → mock variant B.

- [ ] **Task 12: `add-self-healing-ladder`** — rungs (b)+(c) of the ladder (rung (a) = ranked strategy bundle, exists from Task 8; wrong-element guard from PR #19):
  - **Rung (b) — deterministic re-locate, 0 calls:** when no recorded strategy resolves to the matched entry, re-locate by (i) the entry's own fresh-snapshot selector, else (ii) label/aria text from the playbook step's field — exact `@for` / aria-label / label-text arms, then rapidfuzz ≥ 0.82 (the V7-tuned threshold) against page labels. Sibling guard, stated precisely: the same-element check runs **only when the entry anchor resolves to exactly one element** (`count() == 1`) — then a re-located element that differs from the anchor is rejected, the entry wins (the PR #19 invariant). When the anchor is ambiguous (`count() >= 2`, e.g. duplicate `name`s with no `id`) the check cannot compare, so rung (b)(ii) proceeds **only on its own uniqueness rule** (its selector must resolve to exactly one element) — never silently against an ambiguous anchor, and a selector resolving to ≥2 is still rejected.
  - **Rung (c) — ONE metered repair call:** `jobagent/healing/repair.py`, model `gpt-4o` (configurable per `docs/plan.md`; priced in `jobagent/llm/pricing.json`). Trigger: a matched step survives (a)+(b) with no unique locator, **or** a required/unaskable field is left unfilled while an unmatched playbook step of compatible action kind exists (label drift). ONE call per replay run (`purpose="repair"`) covering all failed steps: form-scoped snapshot **filtered through `_llm_visible_snapshot`** (sensitive questions and custom dropdowns never reach the prompt — V6, `jobagent/baseline/agent_a.py:255`) + failed steps (**field, action, failure reason — no `value`**: the AI maps locators and never sees answers) + the filtered page-field list → JSON replacements `[{step_field, page_key, selector}]`. The AI supplies locators and key-mapping **only** — action and value always come from the playbook (no AI-authored content). **V6 on both sides:** any replacement whose `step_field`/`page_key` maps to a sensitive field (`_field_is_sensitive`) is rejected before use exactly as if it failed V1 — never executed, never persisted; sensitive fields are also filtered out of the prompt so the AI is never even asked to target them. Validate every surviving replacement: non-empty selector resolving to exactly one element (V1-analog locator check); execute the playbook's action/value; V2 read-back; only after locator-check + V2 pass → patch the playbook (re-key the step, record the selector with successes=1 — V5 storage-diff: rejected replacements never touch the store). Two boundaries on that check: the repair call runs through the shared metered client under **V8/RunGuard** (token/$ caps and max-actions bound it like any AI call), and **radio groups are excluded from the `count() == 1` rule** — their entry selector is a group-level `[name="…"]` that legitimately matches N options (the executor's radio path already scopes the option separately), so a group target passes on `count() >= 1` with its option check, never on the scalar rule. Immediate re-run: 0 calls. Never repeated — the ladder is the only replay-repair path (V4 untouched: this is locator repair, not an AI-answer retry).
  - **Ordering vs `ask()` (stated explicitly — protects Task 14's "exactly 1 repair row"):** in `ReplayExecutor.run`, rung (c) runs **after** the deterministic paths — playbook rungs (a)+(b), templates, and the matcher's zero-call routes (V6 sensitive → facts → saved/canonical answers) — and **before** `QuestionResolver.answer()` is allowed to reach `ask()`. Concretely: the fall-through resolves with ask disabled first (deterministic pass), then rung (c) repairs, and only fields still unfilled with **no** compatible playbook candidate get the ask pass for genuinely new questions. A renamed learned field is therefore repaired and re-keyed into the playbook, never re-asked as "new" (which would spend `new-question` rows and bypass the playbook patch).
  - **Test re-scope (flagged for review):** `test_replay_reports_failed_selector_without_silent_skip` encodes Phase 2's interim "broken recorded selector → fail" behavior; rung (b) supersedes it (a locatable field now heals). Re-scope to: (1) heal-when-locatable asserts the fill **and** the heal log line; (2) honest failure moves to the genuinely-unlocatable case: a matched entry with an ambiguous selector (duplicate `name`s, **no `id` and no unique `label`/`aria-label` text** — otherwise rung (b)(ii) would heal it) **and** whose recorded strategies miss. All three conditions are asserted in the test so it can never silently become a heal case. The "no silent skips" AC is preserved: heals are logged, genuine failures still name the selectors tried.
  - *Acceptance criteria:*
    - [ ] soft break (ids renamed, labels intact): replay fills via rung (b) with **0** meter rows; heal logged
    - [ ] hard break (ids + labels renamed): exactly **1** `repair` row (one call covers all failed steps) and **0** `new-question` rows — rung (c) ran before `ask()` (ordering rule above) → playbook re-keyed + selectors recorded (V5 storage-diff asserted) → immediate re-run **0** rows
    - [ ] two post-patch re-runs produce **IDENTICAL** action logs (determinism)
    - [ ] a repair replacement failing the locator check (0 or ≥2 matches, empty) is rejected — store untouched (V5), field reported, no second call (no generic retry)
    - [ ] sibling guard (unique anchor): a strategy or repair locator resolving to a different element than the matched entry is rejected (PR #19 invariant held); with an ambiguous anchor the same rules as rung (b) apply (own-uniqueness only)
    - [ ] V6: the repair prompt contains no sensitive fields/questions (filtered via `_llm_visible_snapshot`) and no `value` payload; a replacement naming a sensitive field is rejected before execution and never persisted (storage-diff asserted)
  - *Verification:* `pytest tests/test_healing.py` + the re-scoped `tests/test_replay.py`; full `make lint` + `make test`
  - *Dependencies:* none (PR #19 merged ✓)
  - *Files:* `jobagent/healing/{__init__,repair}.py`, `jobagent/replay/executor.py` (rungs b/c wiring), `jobagent/replay/__main__.py` (wire repair + meter), tests
  - *Scope:* L

- [ ] **Task 13: `setup-break-surface`** — `broken_page/` (plan's primary surface): `original.html` = saved local copy of a real Greenhouse form (captured from a live page via the browser session); `break.py` deterministically derives `soft.html` (ids+names renamed — **`<label for="…">` is rewired to the new ids in the same pass**, otherwise soft breaks unbind their labels and silently degrade into hard/unkeyed breaks) and `hard.html` (ids+names+labels renamed); a small local serve helper; and the plan-mandated **behave-like-real check before any break test runs**: field-index parity (keys/kinds/required) between `original.html` and `expected_index.json` captured from the live page. Fallbacks documented, not built unless the copy misbehaves: Playwright route interception (rewrite the real page's HTML in flight) → mock variant B (cut-able per cut order). `docs/edge-cases.md` gains the surface entry (which surface is primary, fallback order, and the copy's external-script dependency noted honestly).
  - *Acceptance criteria:*
    - [ ] parity test passes: `original.html` field index == committed live-captured index (offline, no network in tests)
    - [ ] `break.py` is deterministic (same input → same bytes) and changes only ids/names (soft) / + labels (hard); every `<label for>` in `soft.html` points at a renamed id (label↔control binding preserved — asserted)
    - [ ] serve helper starts/stops cleanly in tests (no hardcoded ports)
    - [ ] edge-cases.md names the surface + fallback order + external-script dependency
  - *Verification:* pytest for parity + break determinism; full `make lint` + `make test`
  - *Dependencies:* none (parallelizable with Task 12; kept serial per PR workflow)
  - *Files:* `broken_page/{original.html,soft.html,hard.html,break.py,serve.py,expected_index.json}`, `docs/edge-cases.md`, tests
  - *Scope:* M

- [ ] **Task 14: `add-broken-flow-demo`** — `demo/scenario4_broken.py` (first `demo/` driver; `run_all.sh` + report are Phase 4): serve the intact copy → learn (fill-only, gate asserted, metered) → soft break → replay: assert **0** new meter rows + `result.ok` + heal logged → hard break → replay: assert exactly **1** `repair` row + playbook re-keyed → two further replays: **0** rows each and **IDENTICAL** action logs. **`--family` is passed on BOTH the soft and the hard replay** (the runner gains the explicit override): `ats_family` hashes label-or-name-or-id for local URLs, so even a soft break changes the family when any field lacks a label — pinning `--family` to the learned playbook's key makes the demo deterministic either way. The driver self-asserts (non-zero exit on any violation) and prints measured numbers only (meter rows, tokens, $ read from `storage/runs/tokens.jsonl`).
  - *Verification:* run the driver once locally — measured numbers feed the Phase 3 exit log; full `make lint` + `make test`
  - *Dependencies:* Tasks 12, 13
  - *Files:* `demo/scenario4_broken.py`, `jobagent/replay/__main__.py` (`--family` override), tests
  - *Scope:* M

**Checkpoint E — Phase 3 exit check (user present):**
- [ ] A broken page heals, and the next run costs **zero tokens** — measured meter-row deltas from `storage/runs/tokens.jsonl`; result logged in `PHASES.md`; user approves → Phase 4 starts

## Phase 3b — One-command apply (added after Checkpoint E planning)

Context: the user should only paste a job URL. The command decides by itself whether to learn or replay. Starts after Checkpoint E (Tasks 12–14 stay as planned). Decisions taken: (1) profile and resume live in a user folder, not the repo; (2) an unknown ATS family is learned automatically, with the expected cost printed first; (3) a failed replay is reported and stops — no automatic re-learn; `--relearn` opts in. `agent_a` and `replay` stay as the underlying modules. One branch + one PR per task; TDD; `make lint` + `make test` in every PR description.

- [ ] **Task 15: `profile-and-resume-location`** — profile and resume move out of the repo into `~/.jobagent/` (`profile.json` + `resume.pdf` side by side). `load_profile()` takes an optional path; default `~/.jobagent/profile.json`; `--profile PATH` overrides it. `resume_path` in the profile is resolved relative to the profile file's folder. `test_data/` stays as the test fixture; tests pass their path explicitly.
  - *Acceptance criteria:*
    - [ ] default path resolves to `~/.jobagent/profile.json`; a missing file gives one clear error naming the expected path
    - [ ] a relative `resume_path` resolves against the profile's folder; an absolute one is used as-is
    - [ ] existing tests still pass unchanged against `test_data/`
  - *Verification:* `pytest tests/test_config.py` (new cases) + full `make lint` + `make test`
  - *Dependencies:* none (can run before Task 12 if preferred)
  - *Files:* `jobagent/config.py`, tests
  - *Scope:* S

- [ ] **Task 16: `add-apply-command`** — one entry point: `python -m jobagent.apply <url>`. Flow: (1) identify the ATS family from the URL and page (existing fingerprint); (2) playbook exists → replay; (3) no playbook → print the expected learn cost (from the Phase 2 measured learn leg), learn fill-only, then replay; (4) replay fails → print the failed fields and stop; `--relearn` re-learns once explicitly. Role and company come from the page title and URL host; `--role` / `--company` override them. Real domains stay fill-only (Submit blocked, as today).
  - *Acceptance criteria:*
    - [ ] known family → zero learn calls; the run shows `replay` only
    - [ ] unknown family → learn runs once, playbook saved, replay follows; the expected cost is printed before any call
    - [ ] a failed replay does **not** trigger a learn; `--relearn` does, exactly once
    - [ ] role/company are derived when not given; overrides win
    - [ ] mock path still works (`--mock` on localhost, POST received)
  - *Verification:* `pytest tests/test_apply.py` with the SDK mocked (no network); one local mock run; full `make lint` + `make test`
  - *Dependencies:* Task 15 (profile path), Checkpoint E (replay ladder finished)
  - *Files:* `jobagent/apply.py` (new), `jobagent/__main__`-style entry, tests
  - *Scope:* M

- [ ] **Task 17: `document-apply-command`** — README is currently empty (0 lines). Write it: setup, where the profile goes, the one command, what it costs, the fill-only limit, and the custom-dropdown known limit (`docs/edge-cases.md` #1).
  - *Acceptance criteria:*
    - [ ] a new user can follow the README from clone to a first run without reading code
    - [ ] every command in the README was run once and its output matches the README
  - *Verification:* run each README command; note any mismatch in the PR
  - *Dependencies:* Tasks 15–16
  - *Files:* `README.md`
  - *Scope:* S

**Checkpoint F — one-command exit check (user present):**
- [ ] A fresh profile in `~/.jobagent/` plus one URL: a first run on an unknown family learns and fills; a second run on the same family makes zero learn calls; measured numbers logged in `PHASES.md`; user approves

## Beyond Phase 3 (not in this plan)

Phase 4 (Baseline B, three-way metrics table, research-doc measured numbers + finish, README, Dockerfile smoke run, demo video, deliverable packaging) follows `docs/plan.md` — re-plan at Checkpoint E. Cut order if behind: Baseline B → mock extras; **never cut**: validation layer, real-form replay.

## Risks and Mitigations

| Risk | Impact | Mitigation |
|------|--------|------------|
| Real Greenhouse quirks (iframes, auto-fill overwrite, custom dropdowns) | High — exit check | Read-back after upload (plan-mandated); quirks logged in `docs/edge-cases.md` as they surface; mock ATS guarantees a completable demo |
| Playwright/Chromium install or version issues | Med — blocks Task 3 | Install in Task 3 first commit; tests run against local pages only |
| Real-site anti-bot / network flakiness | Med — exit check | Fill-only + polite delays; mock path is the deterministic proof; failures reported honestly |
| Time budget (Phase 3 start ≤ 2026-12-03 02:27 PKT) | High | 6 small PRs, serial, ~2h each max; Checkpoints A/B are go/no-go; cut order above |
| Accidental LLM spend in tests | Low | Tests mock the SDK boundary; real calls only in exit-check runs, metered |

## Open Questions

- None blocking. (Exit-check target company is seeded-random at run time per plan; pricing.json uses current published OpenAI prices — both plan-sanctioned defaults.)
