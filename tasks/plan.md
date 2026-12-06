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

- [x] **Task 12: `add-self-healing-ladder`** — rungs (b)+(c) of the ladder (rung (a) = ranked strategy bundle, exists from Task 8; wrong-element guard from PR #19):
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

- [x] **Task 13: `setup-break-surface`** — `broken_page/` (plan's primary surface): `original.html` = saved local copy of a real Greenhouse form (captured from a live page via the browser session); `break.py` deterministically derives `soft.html` (ids+names renamed — **`<label for="…">` is rewired to the new ids in the same pass**, otherwise soft breaks unbind their labels and silently degrade into hard/unkeyed breaks) and `hard.html` (ids+names+labels renamed); a small local serve helper; and the plan-mandated **behave-like-real check before any break test runs**: field-index parity (keys/kinds/required) between `original.html` and `expected_index.json` captured from the live page. Fallbacks documented, not built unless the copy misbehaves: Playwright route interception (rewrite the real page's HTML in flight) → mock variant B (cut-able per cut order). `docs/edge-cases.md` gains the surface entry (which surface is primary, fallback order, and the copy's external-script dependency noted honestly).
  - *Acceptance criteria:*
    - [ ] parity test passes: `original.html` field index == committed live-captured index (offline, no network in tests)
    - [ ] `break.py` is deterministic (same input → same bytes) and changes only ids/names (soft) / + labels (hard); every `<label for>` in `soft.html` points at a renamed id (label↔control binding preserved — asserted)
    - [ ] serve helper starts/stops cleanly in tests (no hardcoded ports)
    - [ ] edge-cases.md names the surface + fallback order + external-script dependency
  - *Verification:* pytest for parity + break determinism; full `make lint` + `make test`
  - *Dependencies:* none (parallelizable with Task 12; kept serial per PR workflow)
  - *Files:* `broken_page/{original.html,soft.html,hard.html,break.py,serve.py,expected_index.json}`, `docs/edge-cases.md`, tests
  - *Scope:* M

- [x] **Task 14: `add-broken-flow-demo`** — `demo/scenario4_broken.py` (first `demo/` driver; `run_all.sh` + report are Phase 4): serve the intact copy → learn (fill-only, gate asserted, metered) → soft break → replay: assert **0** new meter rows + `result.ok` + heal logged → hard break → replay: assert exactly **1** `repair` row + playbook re-keyed → two further replays: **0** rows each and **IDENTICAL** action logs. **`--family` is passed on BOTH the soft and the hard replay** (the runner gains the explicit override): `ats_family` hashes label-or-name-or-id for local URLs, so even a soft break changes the family when any field lacks a label — pinning `--family` to the learned playbook's key makes the demo deterministic either way. The driver self-asserts (non-zero exit on any violation) and prints measured numbers only (meter rows, tokens, $ read from `storage/runs/tokens.jsonl`).
  - *Verification:* run the driver once locally — measured numbers feed the Phase 3 exit log; full `make lint` + `make test`
  - *Dependencies:* Tasks 12, 13
  - *Files:* `demo/scenario4_broken.py`, `jobagent/replay/__main__.py` (`--family` override), tests
  - *Scope:* M

**Checkpoint E — Phase 3 exit check (user present):**
- [x] A broken page heals, and the next run costs **zero tokens** — measured meter-row deltas from `storage/runs/tokens.jsonl`; result logged in `PHASES.md`; user approves → Phase 4 starts

## Phase 3b — One-command apply (added after Checkpoint E planning)

Context: the user should only paste a job URL. The command decides by itself whether to learn or replay. Starts after Checkpoint E (Tasks 12–14 stay as planned). Decisions taken: (1) profile and resume live in a user folder, not the repo; (2) an unknown ATS family is learned automatically, with the expected cost printed first; (3) a failed replay is reported and stops — no automatic re-learn; `--relearn` opts in. `agent_a` and `replay` stay as the underlying modules. One branch + one PR per task; TDD; `make lint` + `make test` in every PR description.

- [x] **Task 15: `profile-and-resume-location`** — profile and resume move out of the repo into `~/.jobagent/` (`profile.json` + `resume.pdf` side by side). `load_profile()` takes an optional path; default `~/.jobagent/profile.json`; `--profile PATH` overrides it. `resume_path` in the profile is resolved relative to the profile file's folder. `test_data/` stays as the test fixture; tests pass their path explicitly.
  - *Acceptance criteria:*
    - [ ] default path resolves to `~/.jobagent/profile.json`; a missing file gives one clear error naming the expected path
    - [ ] a relative `resume_path` resolves against the profile's folder; an absolute one is used as-is
    - [ ] existing tests still pass unchanged against `test_data/`
  - *Verification:* `pytest tests/test_config.py` (new cases) + full `make lint` + `make test`
  - *Dependencies:* none (can run before Task 12 if preferred)
  - *Files:* `jobagent/config.py`, tests
  - *Scope:* S

- [x] **Task 16: `add-apply-command`** — one entry point: `python -m jobagent.apply <url>`. Flow: (1) identify the ATS family from the URL and page (existing fingerprint); (2) playbook exists → replay; (3) no playbook → print the expected learn cost (from the Phase 2 measured learn leg), learn fill-only, then replay; (4) replay fails → print the failed fields and stop; `--relearn` re-learns once explicitly. Role and company come from the page title and URL host; `--role` / `--company` override them. Real domains stay fill-only (Submit blocked, as today).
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

- [x] **Task 17: `document-apply-command`** (done 2026-12-06, pushed to `main` as 6fe4056 at the user's instruction) — README exists but is stale (it predates `~/.jobagent/` and `python -m jobagent.apply`; its profile example uses wrong key names and it lists test files that do not exist). Fix it to match the code: setup, where the profile goes, the one command, what it costs, the fill-only limit, `--mock` needs `--company`, free text from templates, and the custom-dropdown known limit (`docs/edge-cases.md` #1). The final polish (metrics, Docker) lands in Task 31.
  - *Stale items found in the README (2026-12-06):*
    - "Run a Demo" and Setup never mention `python -m jobagent.apply`, the main command.
    - The profile JSON example is fine in shape, but the Prerequisites say "Python 3.12 (via pyenv)" while the code requires only `>=3.12`.
    - The test list names `test_validation.py`, which does not exist (the files are `test_validation_*.py`); `test_apply.py` and `test_profile_privacy.py` are missing.
    - The project tree omits `apply.py`, `replay/runner.py`, and `replay/templates.py`'s role as the free-text owner; it lists `agent_a.py` options that have changed.
    - The Phase list says Phase 3 is in progress with a "Last updated" line that is now wrong.
    - "Real Site Behavior" is right but does not say that `--mock` is localhost-only and needs `--company`.
  - *Changes:* add a "Run it on a job" section (setup → profile → one command → what the output means → cost of the first run vs later runs, quoting the measured $0.002157 learn leg and 0 for replay); fix the tree, test list, phase status and date; add the `--relearn` and `--role/--company` rules; link `docs/edge-cases.md` #1. Docker lines are **not** added here: Task 18 adds them.
  - *Acceptance criteria:*
    - [ ] a new user can follow the README from clone to a first run without reading code
    - [ ] every command in the README was run once and its output matches the README (commands that cost money are marked paid and run only with the user's go-ahead; otherwise checked with `--help` and the mock)
    - [ ] every file named in the README exists (checked with a short script)
  - *Verification:* run each README command; list each mismatch in the PR; `make lint` + `make test` (docs only, so the numbers should not move)
  - *Dependencies:* Tasks 15–16 (both merged)
  - *Files:* `README.md`
  - *Scope:* S

**Checkpoint F — one-command exit check (user present):**
- [ ] A fresh profile in `~/.jobagent/` plus one URL: a first run on an unknown family learns and fills; a second run on the same family makes zero learn calls; measured numbers logged in `PHASES.md`; user approves

## Phase 3c — Close the known issues (decisions first)

Context: the Reddit run and the Task 14 demo left seven open items (listed in `tasks/todo.md`). Three change the numbers the final table will show (a failing "current company" field, a re-keyed field, repair variance), so they are settled **before** any comparison run. Each needs a decision from the user; the recommendation is stated. The submission date has passed: **do only what changes a reported number or a wrong behavior**.

- [x] **Task 18: `add-dockerfile-and-smoke-run`** (done: PR #32, smoke run logged in `PHASES.md`; playbook files now save as `host_hash.json`) — a small Dockerfile (graded: the agent must run in a container). Playwright base image, installs the package, default command prints usage; smoke run = `python -m jobagent.apply --mock` against the mock ATS inside the container with the test profile and a scripted-free path (known family from a seeded playbook, so no API key and no cost).
  - *Findings from reading the code (2026-12-06):*
    - **No `docker` or `podman` on this machine**, so the build and smoke run cannot be verified here. The user runs them (or tells me where to).
    - `apply` does not start the mock ATS, so the smoke needs a small script (`docker/smoke.sh`) that starts `uvicorn mock_ats.app:app` in the container, waits for it, then runs `apply --mock`.
    - `storage/` is gitignored, so the "seeded playbook" must be a committed fixture (`docker/seed/playbooks/<family>.json`) copied to the store at smoke time. The mock family key is `127.0.0.1:<12-char DOM hash>` (port-independent, host-dependent), so the smoke must use `127.0.0.1`, not `localhost`.
    - The playbook is bound to the test profile's fingerprint (`profile_id`). If `test_data/profile.json` changes, the seed goes stale and replay refuses it. A test guards that.
    - **The seed costs nothing to make.** `tests/test_apply.py::_mock_learn_script` already scripts the learn leg with a fake SDK, so a `docker/make_seed.py` can write the playbook with no API call.
    - `BrowserSession` is headless already. The unknown is Chromium's sandbox as non-root in Docker.
    - `get_api_key()` is lazy, so a replay-only run needs no key.
  - *Design:*
    - `Dockerfile`: `FROM mcr.microsoft.com/playwright/python:v1.65.2-noble` (tag matches the pinned `playwright==1.65.2`; browsers already installed). Copy only `pyproject.toml`, `jobagent/`, `mock_ats/`, `test_data/`, `docker/`; `pip install .`; run as the image's `pwuser`; `CMD ["python", "-m", "jobagent.apply", "--help"]`.
    - `.dockerignore`: `.env`, `.venv`, `storage/`, `.git`, `tests/`, caches. `test_data/` stays in because it is the fixture profile, not the user's.
    - Real runs mount the user's data: `-v ~/.jobagent:/home/pwuser/.jobagent:ro -e OPENAI_API_KEY` (documented in the README, not baked in).
  - *Acceptance criteria:*
    - [ ] `docker build` succeeds from a clean clone; the image runs as non-root and contains no `.env`, `~/.jobagent` or `storage/`
    - [ ] `docker run <image>` prints usage and exits 0
    - [ ] the smoke run exits 0, the mock receives one POST, and `storage/runs/tokens.jsonl` has 0 rows (no key set)
    - [ ] a test fails if the seed playbook's `profile_id` or family no longer matches `test_data/profile.json` and the mock form
    - [ ] the smoke command and its measured output are in `PHASES.md`
  - *Verification:* `docker build -t jobagent .`; `docker run --rm jobagent`; `docker run --rm --ipc=host jobagent bash docker/smoke.sh`; `make lint` + `make test` (the seed-staleness test runs without Docker)
  - *Dependencies:* none (graded and independent: do it early)
  - *Risks:* (1) Chromium sandbox as non-root can fail to launch; first try `--ipc=host` (Playwright's documented flag), and only if that fails gate `chromium_sandbox=False` behind an env var set in the Dockerfile, never on by default. (2) Seed drift: covered by the test. (3) Cannot build locally: the user runs the two commands and pastes the output.
  - *Files:* `Dockerfile`, `.dockerignore`, `docker/smoke.sh`, `docker/make_seed.py`, `docker/seed/playbooks/*.json`, one test, `PHASES.md`, README line
  - *Scope:* M (about 7 files, all small)

- [x] **Task 19: `add-consent-setting`** (done: PR #34) — edge case #13. A `consent` entry in the profile set by the user; code fills the consent checkbox from it; the AI never answers it and it is never saved as a general answer; a missing setting leaves the box empty and the run reports `ok: False`.
  - *Needs from you:* the setting's name and default. **Recommended:** `sensitive.consent_demographic_data`, no default (missing → honest failure).
  - *Findings from reading the code (2026-12-06):*
    - V6 already has the machinery: `SENSITIVE_MARKERS` in `jobagent/baseline/agent_a.py` maps a page label (word-boundary regex) to a `profile["sensitive"]` key; `_fill_sensitive` fills it by code (checkbox → `check`/`uncheck` from `yes/true/1/checked`), the resolver and the replay executor both refuse to send it to the model, and repair refuses it as a target. **So consent is one new marker plus one profile key, not a new mechanism.**
    - Nothing else is needed for "never saved as a general answer": sensitive answers never go through the resolver's save path.
    - Open point: what the consent label says. Only the Reddit run's text is known (demographic-data consent). A broad `\bconsent\b` would also capture a privacy-policy or data-retention consent box. **Recommended:** a narrow pattern (`consent` near `demographic`/`self-identif`/`voluntary`) so only that box is user-set; other consent boxes stay out of scope and are listed in `docs/edge-cases.md`.
    - Missing setting: `_fill_sensitive` already skips a key the profile lacks, so the box stays empty; the required-field check then makes the run `ok: False`. A test must prove that, not assume it.
  - *Test data:* `test_data/profile.json` gets `consent_demographic_data` (value `"No"`, the safe default for a fixture), so tests cover both the set and the missing case.
  - *Acceptance criteria:*
    - [ ] a consent checkbox is filled from the profile with 0 LLM calls (V6 applies)
    - [ ] with the setting missing, the field stays empty and the run is not ok
    - [ ] no consent answer is written to `answers-*.json`
  - *Verification:* new tests in `tests/test_baseline_a.py` / `tests/test_replay.py`; `make lint` + `make test`
  - *Dependencies:* decision
  - *Files:* `jobagent/baseline/agent_a.py`, `jobagent/replay/executor.py`, `test_data/profile.json`, `specs/validation.md` (V6 list, if the category set changes), tests
  - *Scope:* M

- [x] **Task 20: `handle-current-company-question`** (done: PR #35) — the profile has no company, the AI invented a field name, and each attempt wastes 2 calls. *Needs from you:* **Recommended:** add `facts.current_employer` (test value) to the test profile and answer it as a fact; a profile without it leaves the field empty and reports it, with no AI call.

  - *Findings from reading the code (2026-12-06):*
    - Facts are matched in `jobagent/matcher/matcher.py` against `profile["facts"][*]["accepted_wordings"]`, with guard words that stop a near-miss from matching. **Adding `facts.current_employer` with wordings like "current company", "current employer", "most recent employer" is data plus one guard-word check, not a new mechanism.**
    - The "no call is spent when the fact is missing" half is the real work: today an unmatched question falls through to one metered AI call (`resolver.py`). That fall-through needs a narrow exception for employer questions, or the AI will keep inventing a value. Decide in the PR whether that is a marker list like V6 (preferred, one place) or a profile-key check.
  - *Acceptance criteria:*
    - [ ] the question resolves from the profile with 0 LLM calls
    - [ ] without the profile value the field fails honestly and no call is spent
  - *Verification:* matcher + replay tests; `make lint` + `make test`
  - *Dependencies:* decision
  - *Files:* `test_data/profile.json`, `jobagent/matcher/`, tests
  - *Scope:* S

- [x] **Task 21: `keep-both-names-on-rekey`** (done: PR #36) — "Preferred Name" was re-keyed to "Preferred First Name" on Reddit, which can break the Affirm playbook. Repair keeps the old step and adds the new one instead of replacing it. *Recommended:* yes.
  - *Acceptance criteria:*
    - [ ] after a re-key both names replay from one playbook
    - [ ] the Task 14 demo still reports exactly 1 repair row on the hard break
  - *Verification:* `tests/test_healing.py` new case; `make lint` + `make test`
  - *Dependencies:* decision
  - *Files:* `jobagent/replay/executor.py`, tests
  - *Scope:* S–M

- [x] **Task 22: `explain-repair-call-variance`** (done: this PR; 3 paid runs, no repeat) — a second full demo run spent 2 repair calls where 0 were expected on replay 4. Find the cause before reporting "0 tokens" in the table. **Paid:** each demo run is about $0.01 measured (Phase 3 log: $0.010397). *Needs from you:* agree the repro plan (**Recommended:** 3 runs of `demo/scenario4_broken.py` with `-v` logging of which repair call fired and why; stop at the first repeat).
  - *Acceptance criteria:*
    - [ ] the cause is written down with the measured rows that show it, or the variance is shown not to repeat in 3 runs
    - [ ] if it is a bug, a failing test first, then a fix
  - *Verification:* the logged runs + `make lint` + `make test`
  - *Dependencies:* decision on paid runs
  - *Files:* `PHASES.md`, `docs/edge-cases.md`, possibly `jobagent/replay/executor.py`
  - *Scope:* S–M

- [ ] **Custom dropdowns (edge case #1) — no task.** 9 required fields on the Affirm form stay empty, so a real application cannot be sent. **Recommended:** keep it a documented known limit (fill-only is the graded mode and the gate says which fields were skipped); building it is L and would need its own plan.

**Checkpoint G — known issues closed (user present):**
- [ ] Tasks 18–22 merged or explicitly dropped by you; the open items in `tasks/todo.md` are resolved or moved to `docs/edge-cases.md`
- [ ] Task 14 demo run once more: 1 repair row on the hard break, 0 on replays 4 and 5 (paid, about $0.01)

## Phase 4 — Compare and package

Context: `docs/plan.md` Phase 4. Final deliverables: three-way metrics table, research doc (≤5pp, all 8 questions), README, Dockerfile smoke run, demo video, packaging. **Cut order if behind (plan):** Baseline B → mock extras; **never cut:** validation layer, real-form replay. Everything printed is measured. Paid steps are marked **PAID** and need your go-ahead each time.

Dependency graph:

```
Task 17 README ─────────────────────────────────────────┐
Task 18 Dockerfile ─────────────────────────────────────┤
Tasks 19–22 known issues ─► Checkpoint G                │
        │                                               │
        ├─► Task 23 Baseline B ─┐                       │
        ├─► Task 24 job set ────┼─► Task 26 run manifests + report ─► Task 27 scenarios 1–3
        │                       │                                  └► Task 28 scenario 5 + run_all ─► Checkpoint H (PAID)
        └─► Task 29 snapshot-vs-page tokens (no LLM) ──────────────────────────┐                      │
                                                                               ▼                      ▼
                                                              Task 30 research doc (Q1, Q4, Q7) ─► Task 31 demo script + packaging ─► Checkpoint I
```

- [x] **Task 23: `add-baseline-b`** (done: this PR) — `jobagent/baseline/agent_b.py`: AI once per page, no memory. One metered call returns every action for the page as a JSON array; each action goes through V1, executes, V2 read-back, the shared success gate; V4 allows one retry of the page call with the concrete errors. *First to cut if behind (plan).*
  - *Acceptance criteria:*
    - [ ] mock form: POST received with exactly 1 step-decision call (+ at most 1 retry), metered through the shared client
    - [ ] a real-domain run is fill-only with the same gate as Baseline A and ours; sensitive fields are code-filled (V6), never sent to the model
    - [ ] an invalid action in the array fails only that field (V1) and is reported
  - *Verification:* `tests/test_baseline_b.py` with the SDK mocked; `make lint` + `make test`
  - *Dependencies:* Checkpoint G (so the numbers are not redone)
  - *Files:* `jobagent/baseline/agent_b.py`, `tests/test_baseline_b.py`
  - *Scope:* M

- [x] **Task 24: `freeze-the-job-set`** (done: this PR) — the three agents must run the same jobs. `demo/jobs.json` lists N real Greenhouse URLs picked with a fixed seed from the public boards API (`?questions=true` kept for question texts), plus the mock URL; a small `demo/pick_jobs.py` regenerates it. *Needs from you:* N. **Recommended:** 5 real Greenhouse jobs across 5 companies + the mock form.
  - *Acceptance criteria:*
    - [ ] the same seed gives the same list; the file records seed, date and board names
    - [ ] every URL is on a Greenhouse host the domain check accepts after redirects (canonical `job-boards.greenhouse.io` form)
  - *Verification:* `tests/test_pick_jobs.py` with the HTTP client mocked; one real run of the picker (public API, no LLM)
  - *Dependencies:* none
  - *Files:* `demo/pick_jobs.py`, `demo/jobs.json`, tests
  - *Scope:* S

- [x] **Task 26: `add-run-manifests-and-metrics-report`** (done: this PR) — each runner appends one row to `storage/runs/manifests.jsonl` (run_id, agent, job URL, ok, failed checks, wall seconds, determinism where measured). `jobagent/metrics/report.py` joins it with `tokens.jsonl` and renders the required table (tokens/run, $/run, success %, time/run, LLM calls/run, determinism) as Markdown and CSV.
  - *Acceptance criteria:*
    - [ ] the table has one column per agent (AI every step, AI once per page, ours) and is built only from files, never from literals
    - [ ] an agent with no rows is shown as "not run", never as zero
    - [ ] rows for the same run_id across learn and replay are summed under one job
  - *Verification:* `tests/test_metrics_report.py` on synthetic rows; render against the real `tokens.jsonl`
  - *Dependencies:* Task 23 (for the Baseline B column; the report works without it)
  - *Files:* `jobagent/metrics/report.py`, manifest writes in `agent_a.py`, `agent_b.py`, `apply.py`, tests
  - *Scope:* M

- [x] **Task 27: `add-scenario-drivers-1-3`** (code done: this PR; real runs logged at Checkpoint H) — `demo/scenario1_new_site.py` … `scenario3_something_new.py`: new site learned once with tokens printed live; similar forms replay at 0 calls with identical action logs; a paraphrased fact is free, a template is labeled, one truly new question costs exactly 1 call then 0 on re-run. Each driver self-asserts from meter rows (like `scenario4_broken.py`). **PAID** when run on real forms.
  - *Acceptance criteria:*
    - [ ] each driver exits non-zero on any violated criterion and prints only measured numbers
    - [ ] drivers read their URLs from `demo/jobs.json`
  - *Verification:* driver unit tests on parsed output (as `test_demo_scenario4.py`); one real run of each, logged
  - *Dependencies:* Tasks 24, 26
  - *Files:* `demo/scenario1_new_site.py`, `scenario2_similar_forms.py`, `scenario3_something_new.py`, tests
  - *Scope:* M (split per scenario if one grows)

- [x] **Task 28: `add-baseline-comparison-and-run-all`** (code done: this PR; the paid run is Checkpoint H) — `demo/scenario5_baselines.py` runs Baseline A, Baseline B and our agent on the frozen job set; `demo/run_all.sh` runs scenarios 1–5 and writes `docs/metrics.md`. **PAID.**
  - *Acceptance criteria:*
    - [ ] all three agents use the same jobs, the same profile and the shared success gate
    - [ ] `docs/metrics.md` is generated by `jobagent/metrics/report.py`, not edited by hand
    - [ ] the token counter is visible in every run's output
  - *Verification:* `bash demo/run_all.sh`; check the table against the raw meter rows
  - *Dependencies:* Tasks 23, 26, 27
  - *Files:* `demo/scenario5_baselines.py`, `demo/run_all.sh`, `docs/metrics.md`
  - *Scope:* M

**Checkpoint H — comparison run (user present, PAID):**
- [ ] before the run I state what it will do and the measured per-run costs from the log (Phase 2 learn on a real form: $0.002157; Phase 3 demo: $0.010397; mock learn: $0.001106) and you approve
- [ ] `docs/metrics.md` holds the three-way table from one full run; any agent that failed a job is shown as failed
- [ ] numbers logged in `PHASES.md`; you approve before the research doc uses them

- [x] **Task 29: `measure-snapshot-vs-full-page-tokens`** (done: this PR) — research Q1 needs the token cost of the form-scoped snapshot against the full page HTML for the frozen jobs. Count with a pinned tokenizer (no LLM calls, no cost); add the tokenizer as a pinned dependency. *Needs from you:* OK to add `tiktoken` (**Recommended**), or one tiny paid call per page to read `prompt_tokens`.
  - *Acceptance criteria:*
    - [ ] a script prints snapshot tokens vs full-page tokens per job and the ratio
    - [ ] the tokenizer matches the model named in `pricing.json`
  - *Verification:* unit test on a fixed HTML string; run on `demo/jobs.json`
  - *Dependencies:* Task 24
  - *Files:* `demo/measure_snapshot.py`, `pyproject.toml`, test
  - *Scope:* S

- [x] **Task 30: `finish-research-doc`** (done: this PR; numbers wait for your Checkpoint H approval) — fill the **[measured in Phase 4]** slots in `docs/research.md` (Q1 from Task 29, Q7 from Checkpoint H), write **Q4** (self-healing, from the Task 14 numbers) and **Q7**, and check the 5-page cap and all 8 questions.
  - *Acceptance criteria:*
    - [ ] all 8 questions answered; no remaining "[measured in Phase 4]" slot; every number cites its source (`PHASES.md` or `docs/metrics.md`)
    - [ ] length ≤5 pages when exported (page count checked, not guessed)
    - [ ] V1–V8 rule text is linked to `specs/validation.md`, not copied
  - *Verification:* `grep "measured in Phase 4" docs/research.md` is empty; export and count pages
  - *Dependencies:* Checkpoint H, Task 29
  - *Files:* `docs/research.md`
  - *Scope:* M

- [x] **Task 31: `write-demo-script-and-submission-drafts`** (done: this PR; you record the video and send the email) — `docs/demo-script.md`: a 5–10 minute shot list with the exact commands per scenario, what to say, and the required disclosure (which break surface was used and that we broke the page ourselves). `docs/submission.md`: the draft email to shohzotnurullayev@gmail.com, daily-update drafts, the booking-link reminder. Final README polish (metrics link, Docker, validation lines linking to `specs/validation.md`, "templates, not AI answers"). **You** record the video and send the email.
  - *Acceptance criteria:*
    - [ ] every command in the script was run once and its output matches
    - [ ] the email lists each deliverable with a working path or link
  - *Verification:* run each scripted command; check README links
  - *Dependencies:* Tasks 17, 18, 28, 30
  - *Files:* `docs/demo-script.md`, `docs/submission.md`, `README.md`
  - *Scope:* M

**Checkpoint I — Phase 4 exit check (user present):**
- [ ] `make lint` + `make test` green; Docker smoke run logged; research doc ≤5pp with all 8 answers; `docs/metrics.md` generated; README commands verified
- [ ] `PHASES.md` Phase 4 entry logged with measured numbers; you approve the package

**Parallelizable:** Tasks 17, 18 and 24 are independent; Task 29 needs only Task 24; Tasks 19–22 are independent of each other (but each waits for your decision). Sequential: Task 26 → 27 → 28 → Checkpoint H → 30.

## Phase 5 — Honest gate, custom dropdowns, transfer

Context: `docs/plan.md` Phase 5, started 2026-12-07 after Checkpoint I. Evidence: `python -m jobagent.apply https://job-boards.greenhouse.io/affirm/jobs/8017286003 --relearn` skipped 6 required custom dropdowns (Country, Pronouns, sponsorship in Canada, U.S. state or Canadian province, how did you first learn about Affirm, previously employed at Affirm) and both the learn gate and the replay gate said `ok=True`. Cause: `build_field_index` (`jobagent/baseline/agent_a.py`) drops every combobox, and it is the only source of the required-field list for Baseline A, Baseline B and replay.

Measured on the real form (free, no model call, 2026-12-07): each react-select dropdown is an `input.select__input[role=combobox]` with `aria-required="true"` and a `<label for>`; its options appear only after it is opened, in `#react-select-<id>-listbox`; the phone widget has its own hidden `role=combobox` search box and `role=option` list, so options must be read from the dropdown's own listbox; typing filters the list; after a pick the Country box shows only `+1`, but the reopened list marks the chosen option `aria-selected="true"`. Option counts: Country 244, Pronouns 6, sponsorship 2 (Yes/No), state/province 61, how did you learn 22, previously employed 5.

**Decisions:**
- Dropdowns are filled **by code from the profile in every agent** (the same mechanics for Baseline A, Baseline B and ours), never offered to the model in the page snapshot. Long option lists never reach a prompt. This keeps the comparison fair: the agents still differ in how they decide the other fields.
- A required dropdown the code cannot fill is a **named gate failure**, never a skip. A question the profile should answer but cannot (sponsorship for a country the profile does not cover; a sensitive question with no matching option) fails honestly with no model call.
- **Decision 0 is yours** (before Checkpoint L): hold the submission and redo the package with the new numbers, or ship Phase 5 as a dated addendum without touching the approved Phase 4 numbers.

Dependency graph:

```
Task 32 honest gate ─► Task 33 count on the job set (free)
        └─► Task 34 combobox driver ─► Task 35 profile values ─► Task 36 record + replay ─► Task 37 ask once
                                                                         └─► Checkpoint J (real form) ─► Task 38 transfer ─► Checkpoint K (PAID)
                                                                         └─► Task 39 portable values (cut first)
Checkpoint L (docs per Decision 0)
```

- [x] **Task 32: `count-required-dropdowns-in-the-gate`** — the snapshot marks a combobox that is not rendered (`hidden`); `build_field_index` keeps visible comboboxes as `kind="combobox"` and drops hidden ones; nothing fills them yet, so a required one ends the run unfilled. The shared gate names each required field left wrong or empty (`field:<label>`) after `required_fields_correct`. Comboboxes stay out of the model's snapshot and its field keys.
  - *Acceptance criteria:*
    - [ ] a page with a required visible combobox gives `ok=False` with `field:<label>` on Baseline A, Baseline B and replay
    - [ ] an optional combobox and the hidden phone-widget search box leave the verdict unchanged
    - [ ] the Docker seed, the mock form and every existing test still pass; the model never sees a combobox
  - *Verification:* tests in `tests/test_baseline_a.py`, `test_baseline_b.py`, `test_replay.py`, `test_browser_snapshot.py`; `make lint` + `make test`
  - *Files:* `jobagent/browser/snapshot.py`, `jobagent/baseline/agent_a.py`, `agent_b.py`, `jobagent/replay/executor.py`, `jobagent/validation/verify.py`, `apply.py`, tests, `docs/edge-cases.md` #1
  - *Scope:* M

- [x] **Task 33: `measure-required-dropdowns-on-the-job-set`** — the comparison logs hold verdicts, not snapshots, so they cannot be re-scored directly. Since no agent filled a dropdown in the Phase 4 run, a job's old pass turns into a fail under the new gate exactly when its form has a required visible dropdown. `demo/count_required_dropdowns.py` loads each `demo/jobs.json` form (no model call) and prints the count per job and the new-gate verdict for each old pass. `docs/metrics.md` stays byte-for-byte as generated (Checkpoint I).
  - *Acceptance criteria:* [ ] one line per job with the date it was measured; a closed job is reported as closed, never guessed
  - *Verification:* unit test on a parsed snapshot; one real run (free)
  - *Files:* `demo/count_required_dropdowns.py`, test, `PHASES.md`
  - *Scope:* S

- [x] **Task 34: `add-combobox-driver`** — `jobagent/browser/combobox.py`: `options()` opens the dropdown and reads its own listbox (`aria-controls`, else `react-select-<id>-listbox`), typing a query when the list is empty (async lists); `select()` clicks the option with that exact text; `read()` reopens the list and returns the `aria-selected` option (falls back to the shown value). `read_field` handles `kind="combobox"`, so V2 and the final read-back work in every agent. A react-select-style fixture form is served at the mock's `/dropdowns` (the `/` form and the Docker seed are untouched).
  - *Acceptance criteria:*
    - [ ] the fixture's options are read without the phone widget's options; a pick reads back as the option text even when the box shows a short form (`+1`)
    - [ ] an option missing from the live list raises before any click (V1 real-option check)
  - *Verification:* `tests/test_combobox.py` against the fixture
  - *Files:* `jobagent/browser/combobox.py`, `jobagent/browser/dom.py`, `mock_ats/app.py`, tests
  - *Scope:* M

- [x] **Task 35: `fill-dropdowns-from-the-profile`** — `jobagent/matcher/profile_answers.py` answers a dropdown question from the profile, or says it cannot (no model call): sensitive (V6) → worked here before → country / state or province / city (only when the question is about where the applicant lives) → facts through the matcher, country-aware. New profile keys: `standard.country`, `standard.region`, `facts.<fact>.by_country` (a fact's `value` is for `standard.country`, default United States; a question naming another country uses `by_country` or fails honestly), `history.previous_employers` (a list; "worked here before?" is Yes only for a listed company, a profile without `history` fails it honestly). A sensitive value may be a list (first one that maps to an option wins; text fields use the first). V6's "how did you hear" pattern widens to "how did you (first) hear / learn / find out". "Location (City)" (an async search on 4 of the 5 frozen jobs) types `standard.city` and picks the one option naming the city and `standard.region` (or the country); two candidates → fail by name. A privacy-policy agreement ("I agree" to a candidate privacy policy, Reddit) is answered only from a user-set `sensitive.consent_privacy_policy` value (V6), never by the model, like the demographic consent. `map_value_to_option` gains four rules: a bare Yes/No picks the one option left after the opposite side was excluded (Affirm's "I have not previously been employed at Affirm"); "Yes" picks the one agreement option ("I agree"); a decline ("Prefer not to say") picks the one decline option ("I don't wish to answer"); `unique=True` refuses ties (several Springfields). V6 also covers "military status / service" (veteran). Baseline A and B code-fill every visible dropdown after the sensitive pass.
  - *Acceptance criteria:*
    - [ ] the 6 Affirm questions (fixture copy) are all filled from the test profile, 0 model calls
    - [ ] sponsorship for a country with no `by_country` entry, and a sensitive value with no matching option, fail by name with no model call
    - [ ] V6 still holds: no sensitive question, option or value reaches a prompt (`tests/test_profile_privacy.py`)
  - *Verification:* `tests/test_profile_answers.py`, `test_mapping`/`test_matcher` additions, Baseline A/B fixture tests; regenerate the Docker seed (`docker/make_seed.py`, no API call) because the test profile changes
  - *Files:* `jobagent/matcher/profile_answers.py`, `mapping.py`, `agent_a.py`, `agent_b.py`, `test_data/profile.json`, `specs/validation.md` (V6 wording), docs
  - *Scope:* M

- [x] **Task 36: `record-and-replay-dropdowns`** — a learn run records each verified dropdown pick as a `select_option` step; replay drives it with the driver (0 calls), the settle hold re-reads it, and a required dropdown with no step is answered from the profile in the deterministic pass. Option text is recorded as today's values are (the playbook's profile check still applies; Task 39 makes it portable).
  - *Acceptance criteria:* [ ] fixture: learn then 2 replays fill every dropdown with 0 calls and IDENTICAL action logs; a wiped dropdown is re-picked once in the hold
  - *Files:* `jobagent/replay/executor.py`, tests
  - *Scope:* M

- [x] **Task 37: `ask-once-for-unknown-dropdowns`** — a non-sensitive dropdown the profile cannot answer gets at most one call (question + live options, at most 40 + `standard`, `facts` and `history`); the reply is an exact live option or `null` (abstain), V1-checked, one V4 retry; learn records it after read-back (V5); replay saves it with the answer store so the next run is free. More than 40 options: fail by name, no call.
  - *Acceptance criteria:* [ ] one metered call then 0 on re-run; an invented option is rejected and never saved; a sensitive dropdown is never asked
  - *Files:* `jobagent/matcher/profile_answers.py` or a new `ask_option`, agents, executor, tests
  - *Scope:* M

**Checkpoint J — dropdowns on the real form (user present):**
- [ ] free: lint + tests green; a code-only dropdown fill on the real Affirm form (no model call) fills all 6 and reads them back
- [ ] PAID (about $0.002, stated and approved first): `python -m jobagent.apply <affirm 8017286003> --relearn` with the test profile, then 2 replays: every dropdown filled or named in the gate; replays 0 calls; determinism IDENTICAL; numbers in `PHASES.md`

- [ ] **Task 38: `add-transfer-scenario`** — `demo/scenario6_transfer.py` with one shared store and its own `JOBAGENT_RUNS_DIR`, the test profile, fill-only. Job 1 = the first job in `demo/jobs.json` order whose learn passes (skips logged with reasons). Jobs 2–5: exactly ONE first attempt through replay (no learn fallback) with tokens, calls (new-question and repair counted apart), cost, wall time (fresh: the 3.2 s figure predates the settle wait), required fields filled of total, gate and failed checks; then a second attempt on the same state for determinism, labelled "same-state replay". Baseline A on the same 4 jobs under the same gate. Savings = 1 − transfer tokens / Job 1 tokens (Job 1 with 0 tokens → absolute counts, percentage "undefined"). The report renders a transfer table from the run files.
  - *Acceptance criteria:* [ ] self-asserting like scenarios 1–5; every job reported, failures included; misses of the 95% and the Baseline A targets flagged, not hidden
  - *Files:* `demo/scenario6_transfer.py`, `jobagent/metrics/report.py`, tests
  - *Scope:* M

**Checkpoint K — transfer run (user present, PAID; cost stated from measured per-run figures first):**
- [ ] all 4 transfers in the generated table and in `PHASES.md`; targets: ≥95% fewer tokens than Job 1 per passing transfer (99% stretch), transfer success ≥ Baseline A's on the same 4 jobs

- [ ] **Task 39: `resolve-playbook-values-from-the-profile`** (cut first) — `Step.source` (`profile:<key>`, `fact:<key>`, `template:<id>`, `answer:<id>`, `literal`), set only when exactly one profile value matches; replay resolves sourced values from the current profile and keeps the profile check for `literal` steps only; an old playbook loads as all `literal`.
  - *Acceptance criteria:* [ ] mock-only: learn under profile A, replay under profile B fills B's values at 0 calls; Docker smoke unchanged
  - *Files:* `jobagent/recorder/builder.py`, `store.py`, `jobagent/replay/executor.py`, tests
  - *Scope:* M

**Checkpoint L — Phase 5 exit check (user present):**
- [ ] docs updated per Decision 0 (metrics, research doc ≤5pp, README, demo script/video, or a dated addendum); lint + tests green; Docker smoke; `PHASES.md` Phase 5 logged; you approve

## Risks and Mitigations

| Risk | Impact | Mitigation |
|------|--------|------------|
| Real Greenhouse quirks (iframes, auto-fill overwrite, custom dropdowns) | High — exit check | Read-back after upload (plan-mandated); quirks logged in `docs/edge-cases.md` as they surface; mock ATS guarantees a completable demo |
| Playwright/Chromium install or version issues | Med — blocks Task 3 | Install in Task 3 first commit; tests run against local pages only |
| Real-site anti-bot / network flakiness | Med — exit check | Fill-only + polite delays; mock path is the deterministic proof; failures reported honestly |
| Time budget (Phase 3 start ≤ 2026-12-03 02:27 PKT) | High | 6 small PRs, serial, ~2h each max; Checkpoints A/B are go/no-go; cut order above |
| Accidental LLM spend in tests | Low | Tests mock the SDK boundary; real calls only in exit-check runs, metered |
| Comparison run (Checkpoint H) costs more or fails on a real form | Med | State the measured per-run costs first and get your OK; a failed job stays in the table as failed; custom dropdowns are a documented limit |
| Reported "0 tokens" rests on one logged demo run (a second run spent 2 repair calls) | High — headline claim | Task 22 explains it before any number is published |
| Docker smoke run fails late (Chromium deps, non-root user) | Med — graded | Task 18 is done early, with no API key and no cost |
| Real profile data reaches the model during Checkpoint F / H | Med | Only non-sensitive sections are sent (V6); use a profile you are happy to send to OpenAI; `sensitive` never leaves the machine |
| Submission date has passed | High | Scope is limited to what changes a reported number; cut order Baseline B → mock extras |

## Open Questions

- Is the assignment still being submitted late, or is Phase 4 for the portfolio only? (It changes whether the email draft and daily updates are worth writing; the plan keeps them as the last, smallest task.)
- Decisions needed before Phase 3c starts: consent setting name/default (Task 19), current-employer handling (Task 20), keep-both-names on re-key (Task 21), the paid repro plan (Task 22).
- N for the frozen job set (Task 24) — recommended 5 real jobs + the mock form.
- Tokenizer dependency for research Q1 (Task 29) — recommended `tiktoken`.
- Checkpoint F (a first real run with your own profile in `~/.jobagent/`) is still open: it needs you to fill `profile.json` and to accept that its non-sensitive sections go to OpenAI.
