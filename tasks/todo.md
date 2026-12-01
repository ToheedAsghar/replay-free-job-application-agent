# Phase 1 — Task List (remaining)

Context: tasks/plan.md · PRs 1–3 merged · one branch + one PR per task · user approves every merge · TDD · paste `make lint` + `make test` into every PR description.

## Phase A — Metering and validation (never-cut core)

- [x] **Task 1: add-token-meter** — `jobagent/llm/client.py` + `meter.py` + `pricing.json` + `config.load_pricing()`; tests for cost math, JSONL row shape, failure rows, missing-model error (SDK mocked, no network)
  - Deps: none (PR 2 done) · Scope: M · AC + verification: tasks/plan.md
- [ ] **Task 2: implement-validation-rules** — V1 `ai_output.py` → V2/V3/shared success gate `verify.py` → V4 + V8 caps `retry.py`; tests cite `specs/validation.md` rule IDs; 3 commits, 1 PR
  - Deps: Task 1 (V8 $/token caps) · Scope: L

### Checkpoint A (after Tasks 1–2)
- [ ] Full suite green; V1–V4 + V8 each have passing tests against the spec
- [ ] Both PRs merged with local check outputs; **user review before Phase B**

## Phase B — Browser, mock, docs

- [ ] **Task 3: add-browser-session** — `session.py` (hard Submit block on real domains, V8 domain check, break-injection hook) + `snapshot.py` (form-scoped compact a11y JSON); `playwright install chromium`; tests against local pages only
  - Deps: Task 2 · Scope: M
- [ ] **Task 4: add-mock-ats** — FastAPI variant A Greenhouse-like form + full-submit path (only place Submit is clicked); `TestClient` tests
  - Deps: none (kept serial for PR approvals) · Scope: S–M
- [ ] **Task 5: document-edge-cases** — `docs/edge-cases.md`, all 10 starting entries marked handled / tested / known limitation
  - Deps: Tasks 3–4 · Scope: S

### Checkpoint B (after Tasks 3–5)
- [ ] Full suite green; Submit blocked + domain check proven locally; mock fills and receives POST
- [ ] All PRs merged; **user review before Phase C**

## Phase C — Baseline A and exit check

- [ ] **Task 6: add-baseline-agent-a** — `agent_a.py` AI-per-step wired to shared success gate + meter; fill-only on real domains; fill-after-resume-upload + read-back; run prints measured tokens/cost
  - Deps: Tasks 1–4 · Scope: M

### Checkpoint C — Phase 1 exit check (user present)
- [ ] Baseline A fills the mock form (POST received), tokens/cost printed
- [ ] Baseline A fills one real Greenhouse form: fill-only, Submit found ∧ not clicked, read-back verified on every field
- [ ] `PHASES.md` exit-check logged; user approves → Phase 2
