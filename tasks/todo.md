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

# Phase 3b / 3c / 4 — Task List (remaining)

Context: tasks/plan.md · one branch + one PR per task · user approves every merge · TDD · paste `make lint` + `make test` into every PR description. PAID steps need your go-ahead each time.

## Phase 3b — One-command apply
- [x] **Task 15: profile-and-resume-location** — PRs #29 (merged)
- [x] **Task 16: add-apply-command** — PR #31 (merged)
- [x] **Task 17: document-apply-command** — README fixed to match the code (setup, profile, the one command, costs, limits)
  - Deps: Tasks 15–16 · Scope: S

### Checkpoint F — one-command exit check (user present, PAID)
- [x] Fresh profile in `~/.jobagent/` + one real URL: unknown family learns and fills; a second run makes 0 learn calls; numbers logged in `PHASES.md`; user approves

## Phase 3c — Close the known issues (decisions first)
- [x] **Task 18: add-dockerfile-and-smoke-run** — Dockerfile + mock smoke run in the container (no key, no cost); logged in `PHASES.md`
  - Deps: none · Scope: S–M
- [x] **Task 19: add-consent-setting** — consent checkbox from a profile setting; AI never answers it · *needs: name/default (recommended `sensitive.consent_demographic_data`, no default)*
  - Deps: decision · Scope: M
- [x] **Task 20: handle-current-company-question** — `facts.current_employer` answered free; missing value fails honestly, no call · *needs: your choice*
  - Deps: decision · Scope: S
- [x] **Task 21: keep-both-names-on-rekey** — repair keeps the old and new step names · *needs: your OK (recommended yes)*
  - Deps: decision · Scope: S–M
- [x] **Task 22: explain-repair-call-variance** (3 paid runs, no repeat) — cause of the 2 repair calls on replay 4, or 3 clean runs; PAID (about $0.01 per demo run) · *needs: repro plan OK*
  - Deps: decision · Scope: S–M

### Checkpoint G — known issues closed (user present)
- [x] Tasks 18–22 merged or dropped by you; open items resolved or moved to `docs/edge-cases.md`; Task 14 demo run once more (PAID, about $0.01)

## Phase 4 — Compare and package
- [x] **Task 23: add-baseline-b** — AI once per page, shared gate + meter (first to cut)
  - Deps: Checkpoint G · Scope: M
- [x] **Task 24: freeze-the-job-set** — `demo/pick_jobs.py` + `demo/jobs.json`, seeded · *needs: N (recommended 5 + mock)*
  - Deps: none · Scope: S
- [x] **Task 26: add-run-manifests-and-metrics-report** — manifests + `jobagent/metrics/report.py` (md + csv)
  - Deps: Task 23 · Scope: M
- [x] **Task 27: add-scenario-drivers-1-3** (code done; real runs at Checkpoint H) — self-asserting drivers; PAID on real forms
  - Deps: Tasks 24, 26 · Scope: M
- [x] **Task 28: add-baseline-comparison-and-run-all** (code done; paid run at Checkpoint H) — `scenario5_baselines.py` + `run_all.sh` → `docs/metrics.md`; PAID
  - Deps: Tasks 23, 26, 27 · Scope: M

### Checkpoint H — comparison run (user present, PAID)
- [x] Measured per-run costs stated first and approved; three-way table from one full run; numbers in `PHASES.md`; user approves

- [x] **Task 29: measure-snapshot-vs-full-page-tokens** — tokenizer count, no LLM calls · *needs: `tiktoken` OK*
  - Deps: Task 24 · Scope: S
- [x] **Task 30: finish-research-doc** (numbers wait for your approval) — Q1, Q4, Q7 filled from measured numbers; 8 questions; ≤5pp
  - Deps: Checkpoint H, Task 29 · Scope: M
- [x] **Task 31: write-demo-script-and-submission-drafts** (you record and send) — shot list, email + daily-update drafts, README final polish; you record and send
  - Deps: Tasks 17, 18, 28, 30 · Scope: M

### Checkpoint I — Phase 4 exit check (user present)
- [x] Lint + tests green; Docker smoke logged; research doc ≤5pp with 8 answers; `docs/metrics.md` generated; README commands verified; `PHASES.md` Phase 4 logged; user approves the package

## Phase 5 — Honest gate, custom dropdowns, transfer
Context: tasks/plan.md Phase 5 · stacked local branches (no `gh` on this machine: you push and open the PRs, merge in order) · TDD · `make lint` + `make test` in every PR description.

- [ ] **Decision 0** (before Checkpoint L): (a) hold the submission and redo metrics, research doc, README and video with the new numbers, or (b) submit Phase 4 as approved and ship Phase 5 as a dated addendum
- [x] **Task 32: count-required-dropdowns-in-the-gate** — visible comboboxes stay in the field index (`kind="combobox"`); a required one left empty fails the gate by name in all three agents; hidden widget comboboxes (the phone country search) are ignored
  - Deps: none · Scope: M
- [x] **Task 33: measure-required-dropdowns-on-the-job-set** — free script: required visible comboboxes per frozen job; old pass → new-gate verdict per job (no model call)
  - Deps: Task 32 · Scope: S
- [x] **Task 34: add-combobox-driver** — open, read the dropdown's own listbox options, pick, read back via `aria-selected`; type-to-filter when the list is empty; react-select-style fixture at mock `/dropdowns`
  - Deps: Task 32 · Scope: M
- [x] **Task 35: fill-dropdowns-from-the-profile** — `standard.country`, `standard.region`, per-country facts (`by_country`), `history.previous_employers`, sensitive values with fallbacks, V6 pattern widened to "how did you (first) learn/find", Location (City) search from `standard.city`, privacy-policy agreement from a user-set `sensitive.consent_privacy_policy` (V6, never the model); code-filled in Baseline A and B, never offered to the model
  - Deps: Task 34 · Scope: M
- [x] **Task 36: record-and-replay-dropdowns** — learn records `select_option` on comboboxes; replay drives them at 0 calls and reads them in the settle hold; a new dropdown question on replay is answered from the profile first
  - Deps: Task 35 · Scope: M
- [x] **Task 37: ask-once-for-unknown-dropdowns** — at most one bounded call (question + live options ≤ 40 + standard/facts/history), the answer must be a live option or abstain (V1), saved only after read-back (V5); never for sensitive questions
  - Deps: Task 36 · Scope: M

### Checkpoint J — dropdowns on the real form (user present; learn is PAID, about $0.002)
- [ ] Free: fixture tests green; dropdown fill on the real Affirm form with no model call. Paid: learn + 2 replays on Affirm 8017286003, all 6 dropdowns filled or named in the gate, replays 0 calls and IDENTICAL

- [x] **Task 38: add-transfer-scenario** — `demo/scenario6_transfer.py`: one shared store, Job 1 by a fixed rule, ONE first attempt on Jobs 2–5, Baseline A on the same 4 jobs, a same-state second attempt for determinism; transfer table in `jobagent/metrics/report.py`
  - Deps: Checkpoint J · Scope: M

### Checkpoint K — transfer run (user present, PAID; cost stated first)
- [ ] All 4 transfers reported with failures; ≥95% fewer tokens than Job 1 per passing transfer; transfer success ≥ Baseline A's on the same jobs; misses flagged

- [ ] **Task 39: resolve-playbook-values-from-the-profile** (cut first) — `Step.source`; replay resolves profile-bound values from the current profile; old playbooks load as `literal`
  - Deps: Task 36 · Scope: M

### Checkpoint L — Phase 5 exit check (user present)
- [ ] Docs per Decision 0; lint + tests green; Docker smoke; `PHASES.md` Phase 5 logged; you approve
