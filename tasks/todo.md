# Phase 1 — Task List (remaining)

Context: tasks/plan.md · PRs 1–3 merged · one branch + one PR per task · user approves every merge · TDD · paste `make lint` + `make test` into every PR description.

## Phase A — Metering and validation (never-cut core)

- [x] **Task 1: add-token-meter** — `jobagent/llm/client.py` + `meter.py` + `pricing.json` + `config.load_pricing()`; tests for cost math, JSONL row shape, failure rows, missing-model error (SDK mocked, no network)
  - Deps: none (PR 2 done) · Scope: M · AC + verification: tasks/plan.md
- [x] **Task 2: implement-validation-rules** — V1 `ai_output.py` → V2/V3/shared success gate `verify.py` → V4 + V8 caps `retry.py`; tests cite `specs/validation.md` rule IDs; 3 commits, 1 PR
  - Deps: Task 1 (V8 $/token caps) · Scope: L

### Checkpoint A (after Tasks 1–2)
- [ ] Full suite green; V1–V4 + V8 each have passing tests against the spec
- [ ] Both PRs merged with local check outputs; **user review before Phase B**

## Phase B — Browser, mock, docs

- [x] **Task 3: add-browser-session** — `session.py` (hard Submit block on real domains, V8 domain check, break-injection hook) + `snapshot.py` (form-scoped compact a11y JSON); `playwright install chromium`; tests against local pages only
  - Deps: Task 2 · Scope: M
- [x] **Task 4: add-mock-ats** — FastAPI variant A Greenhouse-like form + full-submit path (only place Submit is clicked); `TestClient` tests
  - Deps: none (kept serial for PR approvals) · Scope: S–M
- [x] **Task 5: document-edge-cases** — `docs/edge-cases.md`, all 10 starting entries marked handled / tested / known limitation
  - Deps: Tasks 3–4 · Scope: S

### Checkpoint B (after Tasks 3–5)
- [ ] Full suite green; Submit blocked + domain check proven locally; mock fills and receives POST
- [ ] All PRs merged; **user review before Phase C**

## Phase C — Baseline A and exit check

- [x] **Task 6: add-baseline-agent-a** — `agent_a.py` AI-per-step wired to shared success gate + meter; fill-only on real domains; fill-after-resume-upload + read-back; run prints measured tokens/cost
  - Deps: Tasks 1–4 · Scope: M

### Checkpoint C — Phase 1 exit check (user present)
- [x] Baseline A fills the mock form (POST received), tokens/cost printed
- [x] Baseline A fills one real Greenhouse form: fill-only, Submit found ∧ not clicked, read-back verified on every field
- [x] `PHASES.md` exit-check logged; user approves → Phase 2

# Phase 2 — Task List (remaining)

Context: tasks/plan.md · one branch + one PR per task · user approves every merge · TDD · paste `make lint` + `make test` into every PR description. **Phase 3 starts by 2026-12-03 02:27 PKT.**

- [x] **Task 7: add-v5-v7-validation-spec** — V5/V6/V7 rule text into `specs/validation.md`, staging notes removed; spec first
  - Deps: none · Scope: S · AC + verification: tasks/plan.md
- [x] **Task 8: add-recorder-and-playbook-store** — per-field playbook + per-selector-type success counters + fingerprint + gitignored store; V5 storage-diff test
  - Deps: Task 7 · Scope: M
- [x] **Task 9: add-replay-executor** — per-field routing + free-text templates, 0-LLM replay, determinism (two identical action logs)
  - Deps: Task 8 · Scope: M
- [x] **Task 10: add-question-matcher** — rapidfuzz + token-set + synonyms, 0.82 tuned via tests, guard words + opposite pairs (V7), real Greenhouse `?questions=true` fixtures; value→option by meaning; sensitive → 0 LLM calls; widen replay fall-through beyond text fields
  - Deps: Tasks 7–8 · Scope: L
- [x] **Task 11: add-research-doc-skeleton** — `docs/research.md` skeleton (Q1, 2, 3, 5, 6, 8); measured numbers marked for Phase 4, no estimates
  - Deps: none · Scope: S

### Phase 2 exit check (user present)
- [x] Second Greenhouse company filled with near-zero tokens; two replays give identical action logs — logged in `PHASES.md`; user approves → Phase 3

# Phase 3 — Task List (remaining)

Context: tasks/plan.md · one branch + one PR per task · user approves every merge · TDD · paste `make lint` + `make test` into every PR description. Started 2026-12-03 (hour-36 time gate missed — noted in `PHASES.md`).

- [x] **Task 12: add-self-healing-ladder** — rung (b) deterministic re-locate (entry selector → label/aria arms → rapidfuzz ≥0.82; sibling guard with stated anchor-ambiguity rule) + rung (c) ONE metered `repair` call (`gpt-4o`, `_llm_visible_snapshot`-filtered prompt, no `value` payload, sensitive-targeting replacements rejected per V6) → validate locator → execute playbook value → V2 → V5-patched playbook → re-run 0; **runs before `ask()`** (renamed fields repaired, never re-asked — assert 0 `new-question` rows on hard break); re-scope failed-selector test (heal-logged vs genuinely-unlocatable: dup names, no id, no unique label/aria)
  - Deps: none (PR #19 merged) · Scope: L
- [x] **Task 13: setup-break-surface** — `broken_page/`: saved real Greenhouse form `original.html` + deterministic `break.py` (soft rewires `<label for>` to renamed ids; hard +labels) + local serve helper + behave-like-real parity check vs committed live index; fallbacks documented (route interception → mock B); edge-cases.md entry
  - Deps: none · Scope: M
- [x] **Task 14: add-broken-flow-demo** — `demo/scenario4_broken.py`: learn intact → soft break heals 0 rows → hard break = exactly 1 repair row + re-keyed playbook → two re-runs 0 rows + IDENTICAL; `--family` pinned on **both** soft and hard replays (local `ats_family` hashes labels — a label-less field changes it even on soft breaks); self-asserting, prints measured numbers
  - Deps: Tasks 12–13 · Scope: M

### Phase 3 exit check (user present)
- [x] Broken page heals; the next run costs zero tokens — meter-row deltas logged in `PHASES.md`; user approves → Phase 4
