# PHASES.md

Committed log: each phase's start time and exit-check result. Source of truth for the plan: `docs/plan.md`.

Phase discipline: a phase starts only after the previous exit check passes. Phase 3 must start by hour 36 at the latest (counting from 2026-12-01 14:27 PKT ⇒ deadline 2026-12-03 02:27 PKT).

## Phase 0 — Repo, tooling, PR workflow

- **Start:** 2026-12-01 14:31 PKT
- **Exit check:** **PASSED (2026-12-01)** — first commit `10ec1ef` on `main` (scaffold, configs, templates); `pre-commit run --all-files` passed; test PR #1 opened with local `make lint` + `make test` results in its description and merged by the user on 2026-12-01 as merge commit `212e39b`.

## Phase 1 — Foundation

- **Start:** 2026-12-01 15:19 PKT (Phase 0 exit check passed)
- **Exit check:** **PASSED (2026-12-02)** — Baseline A filled both forms with real `gpt-4o-mini` calls, all numbers measured from the meter:
  - **Mock full-submit** (`python -m jobagent.baseline.agent_a http://127.0.0.1:8000/ --mock`, run `exit-mock-final2`): gate `ok=True`, POST received — **10 LLM calls · 8,590 tokens (8,364 prompt + 226 completion) · $0.001390**.
  - **Real Greenhouse fill-only** (seeded pick `random.seed(20261201)` → reddit / *Engineering Manager, Ranking Platform*, `job-boards.greenhouse.io/reddit/jobs/8379092`, run `exit-real-traced`): gate `ok=True`, Submit found ∧ **not clicked** (hard Submit block fired), every filled field V2-verified — **11 LLM calls · 15,514 tokens (15,236 prompt + 278 completion) · $0.002452**.
  - The exit check found 6 real-form bugs (vacuous `aria-required` gate pass, label-vs-name field aliasing, unmounted file-input read-back, custom-dropdown handling, sensitive EEO wording, radio option-label aliasing) — all fixed with reproducing tests in PRs #9/#10. 11 custom-dropdown fields on the real form (incl. work-auth, sponsorship, location, all EEO questions) were skipped and logged as known limitation (`docs/edge-cases.md` #1); sensitive EEO fields were code-filled from the profile, never asked of the LLM. Observed quirk: the resume upload node was transient on the real form (V4 recovered it in the passing run). No application was ever submitted on a real form.

### Phase 1 PR-per-spec plan

One branch + one PR per concern, squash merge, user approval before every merge. Open with `gh pr create`; local `make lint` + `make test` results go in every PR description. Branch names are verb-first kebab-case stating the content.

| # | Branch | Concern |
|---|--------|---------|
| 1 | `write-validation-spec` | `specs/validation.md` — V1–V4 + V8 (exact scope) + review amendments; written before any agent code (this PR) |
| 2 | `add-config-and-test-data` | pinned deps in `pyproject.toml`; `jobagent/config.py`; `test_data/profile.json` |
| 3 | `add-token-meter` | `jobagent/llm/client.py` + `meter.py` + `pricing.json`; tests |
| 4 | `implement-validation-rules` | `jobagent/validation/`: V1 (ai_output), V2 read-back + V3 page gate + shared success gate (verify), V4 one-retry ladder + V8 run limits/domain check (retry); tests |
| 5 | `add-browser-session` | `jobagent/browser/session.py` (hard Submit block + domain check) + `snapshot.py` (form-scoped a11y snapshot); tests |
| 6 | `add-mock-ats` | `mock_ats/` minimal variant A (full-submit path) |
| 7 | `document-edge-cases` | `docs/edge-cases.md` starting list, each marked handled / tested / known limitation |
| 8 | `add-baseline-agent-a` | `jobagent/baseline/agent_a.py` wired to shared success gate + meter; real-form exit procedure (Greenhouse, fill-only, read-back) |

## Phase 2 — Learn and replay

- **Start:** 2026-12-02 11:59 PKT (Phase 1 exit check logged in PR #11)
- **Exit check:** **PASSED (2026-12-03 ~08:00 PKT)** — seeded pick `random.seed(20261202)`: Company A = **robinhood** / *Full Stack Software Engineer, Credit Cards & Banking* (`job-boards.greenhouse.io/robinhood/jobs/8008723`) = learn target; Company B = **affirm** / *Software Engineer II, Full Stack (Card Acquisition)* (`job-boards.greenhouse.io/affirm/jobs/8032173003`) = replay target. All numbers measured from the meter (`storage/runs/tokens.jsonl`), no estimates:
  - **Leg 1 — LEARN** (fill-only, hard Submit block; run `learn-p2`): `success gate: ok=True` (fill-only semantics: required fields correct ∧ Submit found ∧ **not clicked** — the hard block fired on the Submit click), every filled field V2-verified — **9 LLM calls · 13,741 tokens (13,529 prompt + 212 completion) · $0.002157**. Playbook saved: `storage/playbooks/greenhouse.json`.
  - **Leg 2 — REPLAY ×2** (fill-only): both runs `ok: True` — First/Last Name, Email, Phone, Attach (resume upload) replayed from the playbook at zero cost; Preferred Name via the question matcher — **LLM calls during replay: 0** (the passing invocation; `wc -l storage/runs/tokens.jsonl` 167 → 167, unchanged) and **REPLAY DETERMINISM: IDENTICAL**, exit 0. Per-field outcome: 6 filled / 0 unfilled / 0 failed on each run.
  - **Token impact of the learn-once property:** the one truly-new question on Company B ("Preferred Name") cost exactly **1 metered call (363 tokens · $0.000063**, run `56cbeec3a545`) and was persisted under V5 to `storage/memory/answers.json`; every later replay answers it free — the measured mechanism the demo claims.
  - The exit check surfaced **3 real-form code bugs**, fixed TDD in PR #19 (`fix-replay-exit-check-gaps`, 230 tests): (1) the question resolver never applied V4's one-retry ladder — a V1-invalid AI answer (observed: ```` ```json ````-fenced output) aborted the whole replay run instead of failing one field; (2) upload V2 read-back raced Greenhouse's post-selection React re-render (the file input detaches and re-attaches carrying `C:\fakepath\...`) — bounded page-settle wait added, V4 semantics untouched; (3) a stale recorded selector could target a **sibling** input (learn-time key drift while the resume input was transiently detached: `Attach` re-keyed to the cover-letter input) — replay strategies are now anchored to the matched entry's element, with the entry's own fresh-snapshot selector as the deterministic fallback.
  - **Honest notes:** 14 custom-dropdown fields on the real robinhood form (work-auth, sponsorship, location, all EEO selects) skipped and excluded from the gate on both legs — known limitation `docs/edge-cases.md` #1; sensitive EEO / how-did-you-hear fields code-filled from `profile.json` (V6), zero LLM calls. The first learn attempt stopped at the V8 domain check before any LLM call (0 tokens — `boards.greenhouse.io` redirects to `job-boards.greenhouse.io`; re-ran on the canonical URL). The transient resume-upload node (`docs/edge-cases.md` #3) was observed on **both** companies: on the learn leg it cost one V4-exhausted step (2 metered calls, `learn-p2` included above) and caused the key-drift recording noted in PR #19 — the recorded `Attach` value (resume.pdf) is correct and the replay-side anchor now fills the matched entry on Company B (verified in the final leg-2 run and by `tests/test_replay.py::test_replay_stale_sibling_strategy_fills_matched_entry_not_sibling`). Two pre-fix debugging attempts metered 2 V1-rejected answers (355 tokens · $0.000064 each, runs `488f013b6a4b`/`9ca63fcf0f0e`) and one diagnostic probe (361 tokens · $0.000066, run `debug-ask`) — all real rows, kept in `tokens.jsonl`; nothing unvalidated was ever persisted (V5). No application was ever submitted on a real form.
  - **Time gate: MISSED** — Phase 3 had to start by 2026-12-03 02:27 PKT; the exit check completed 2026-12-03 ~08:00 PKT after the three bug-fix cycles (session was interrupted mid-run). Phase 3 starts on the user's merge of this log; cut order if behind: Baseline B → mock extras; **never cut**: validation layer, real-form replay.

## Phase 3 — Transfer and heal

- **Start:** 2026-12-03 18:35 PKT (Phase 2 exit check merged in PRs #19/#20; time gate 02:27 PKT was missed — noted in the Phase 2 entry; re-planned at Checkpoint D in `plan-phase-3-tasks`)
- **Exit check:** measured and **approved by the user on 2026-12-06 (Checkpoint E passed)**, with one open issue noted below — `demo/scenario4_broken.py` (PR #27), one run, every self-asserted check passed. All numbers from `storage/runs/tokens.jsonl`:
  - **Learn** (fill-only, intact Greenhouse copy): 7 rows, 11,867 tokens, $0.001857.
  - **Soft break** (ids and names renamed): 0 rows; a rung-(b) heal is logged; `ok` on both attempts.
  - **Hard break** (labels suffixed): exactly 1 `repair` row, 2,801 tokens, $0.008540; 0 `new-question` rows. The playbook is re-keyed `First Name` → `First Name (v2)` and `Attach` → `Attach (v2)`.
  - **Replays 4 and 5** on the healed playbook: 0 rows each, the resume is uploaded into `Attach (v2)`, and both action logs are IDENTICAL (12 actions).
  - **Total:** 8 rows, 14,668 tokens, $0.010397.
  - **Known limits carried into Phase 4:** the consent checkbox is answered by the AI; custom dropdowns are skipped; drifted optional sensitive fields are not refilled (`docs/edge-cases.md` #12–14).
  - **Open issue, accepted at approval:** a second full demo run spent 2 `repair` calls on replay 4, where 0 were expected. The cause is not yet explained, so the zero-token replay above rests on the one logged run. Task 22 (free part, `docs/edge-cases.md` #18): the mechanism is measured (an incomplete repair reply leaves a step unhealed, so each of the 2 attempts per replay asks again), the pre-fix rows 226-229 show it, and the paid repro (3 full runs on 2026-12-06, $0.028399 in total) shows no repeat: each run spent exactly 1 `repair` row (2,342 tokens, $0.006837) and 0 rows on replays 4 and 5.
  - Gap found while building the demo, fixed in PR #26: a duplicate-label resume upload that repair could not place reported `ok` and paid for a repair call on every replay. It now fails the run (`docs/edge-cases.md` #12).

## Phase 4 — Compare and package

- **Start:** 2026-12-06
- **Docker smoke run (Task 18, run by the user on their machine, 2026-12-06):**
  - Image: `docker build -t jobagent .` from `mcr.microsoft.com/playwright/python:v1.65.2-noble`; runs as `pwuser`; no `.env`, profile or storage content inside.
  - `docker run --rm jobagent` prints the `jobagent.apply` usage.
  - `docker run --rm --ipc=host --entrypoint bash jobagent docker/smoke.sh`: replay of the committed seed playbook (`127.0.0.1:7efcba018988`, saved as `127.0.0.1_7efcba018988.json`) against the mock ATS, 7 fields `ok`, `replay LLM calls: 0, tokens: 0, cost $0.000000`, `success gate: ok=True`, `new meter rows: 0`, then `SMOKE OK`.
  - The seed was written with no API call (`PYTHONPATH=. python docker/make_seed.py`, scripted stand-in model); `tests/test_docker_seed.py` fails if it goes stale.
  - **Re-run after the seed regeneration (user, on their machine, after PR #37 merged, commit `da2ac72`):** `docker run --rm jobagent` printed the usage; `docker run --rm --ipc=host --entrypoint bash jobagent docker/smoke.sh` replayed `127.0.0.1:7efcba018988` with 7 fields `ok`, `replay LLM calls: 0, tokens: 0, cost $0.000000`, `success gate: ok=True`, `new meter rows: 0`, then `SMOKE OK`.

- **Frozen job set (Task 24, public boards API, no model call, no cost):** `python demo/pick_jobs.py`, seed 20261206, 2026-12-06: affirm 8017286003, cloudflare 8336559, figma 6226427004, reddit 7980795, robinhood 8356383 (+ the mock form), recorded in `demo/jobs.json`. A second real run gave the identical list. The first pick included airbnb, okta and stripe, whose canonical URL redirects to the company's own careers site (V8's domain check would stop a run there), so the picker now follows redirects and skips such boards.

- **Snapshot vs full page tokens (Task 29, `python demo/measure_snapshot.py`, tiktoken `o200k_base` for gpt-4o-mini, no model call, 2026-12-06):** form-scoped snapshot vs full page HTML — affirm 945 vs 46,138 (48.82x), cloudflare 693 vs 26,830 (38.72x), figma 723 vs 23,653 (32.72x), reddit 767 vs 26,279 (34.26x), robinhood 1,113 vs 32,674 (29.36x), mock 349 vs 358 (1.03x). Total 4,590 vs 155,932 tokens (33.97x). The mock form is tiny, so its ratio says nothing about real forms. The count is of the snapshot JSON alone, not of the whole prompt (profile and instructions are extra).

- **Comparison run (Task 28, `JOBAGENT_RUNS_DIR=storage/runs-comparison python demo/scenario5_baselines.py`, 2026-12-06, user-authorized, $0.064806 and 318 calls in total; made-up test profile; real sites fill-only, Submit never clicked; only the mock form submitted).** The table is `docs/metrics.md` (generated by `jobagent/metrics/report.py` from the run files, not edited by hand). Per run = per job (5 real Greenhouse jobs + the mock form = 6 jobs):

  | | AI every step | AI once per page | Ours (learn once) |
  |---|---|---|---|
  | tokens / run | 32,434 | 2,660 | 33,191 |
  | $ / run | 0.005096 | 0.000490 | 0.005215 |
  | success | 3 of 6 | 4 of 6 | 3 of 6 |
  | time / run | 34.4 s | 15.3 s | 37.8 s |
  | LLM calls / run | 25.3 | 1.8 | 25.8 |

  - **Ours, by leg:** learn 33,191 tokens, $0.005215, 25.8 calls; **replay 0 tokens, $0, 0 calls, 3.2 s** (3 jobs: affirm, robinhood, mock; every replay passed the gate; the 3.2 s predates the replay settle wait of PR #39, which adds at least 0.5 s per replay, and was not re-measured: Checkpoint H kept these numbers, user's choice). A replay happens only after a passing learn leg, so the 3 jobs whose learn failed have no replay row.
  - **Ours is Baseline A on the first run of a job** (the learn leg records the playbook while running Baseline A), so its first-run cost matches A's by construction (e.g. affirm 12,466 vs 12,368 tokens); the claim is the replay column, not the first-run column.
  - **Failures, shown as failed:** cloudflare failed all three agents. figma and reddit failed Baseline A and ours' learn leg after 60 calls each (75,398 and 78,458 tokens for A) without finishing; Baseline B passed both in 2 calls. Baseline B also failed affirm in this run (`required_fields_correct`), which A and ours passed; a rerun of B on affirm passed. The one failure seen was the Greenhouse upload re-render race in the shared upload path (`Attach` read-back mismatch, then a `set_input_files` timeout), so B's score is run-to-run variance, not a fixed property.
  - **Determinism is "not measured" in the table:** `apply` does not run the two-attempt determinism check. It was measured by scenario 2 on the learned Affirm form: IDENTICAL, 12 actions, 0 meter rows, both attempts ok.
  - **What this does not show:** a cross-company transfer (cloudflare shares affirm's family fingerprint, so a replay there is a transfer and is not 0 calls); a repeat-run saving beyond one replay; any run on the user's own profile (done later: see Checkpoint F below).
  - **Other paid verification the same day (own logs, `storage/runs-verify`):** Baseline B on the mock form with the real model found three bugs the fake SDK could not (it clicked Submit with a field unfilled and crashed, a fenced JSON reply failed to parse, the retry dropped the Submit click), fixed test-first, then ok=True in 2 calls, $0.000398. Scenario 3: the new question cost exactly 1 call (426 tokens, $0.000075), the re-run 0. Scenario 1 (affirm): learn 9 calls, 12,368 tokens, $0.001939, then 0 rows. Scenario 4 x3: no repair-call repeat (docs/edge-cases.md #18).

- **Checkpoint F (own profile, real form, user present, after PR #39):** the user filled in their own `~/.jobagent/profile.json` and resume (not shown here). `python -m jobagent.apply https://job-boards.greenhouse.io/affirm/jobs/8017286003 --store-root storage/checkpoint-f-real`, fill-only (Submit not clicked). **Learn:** 9 LLM calls, 11,912 tokens, $0.001873 (Baseline A run `bc2f057479c1`), learn gate ok; the replay straight after it: 6 fields ok, 0 calls, success gate ok. **Second run:** a known family, 0 learn calls, 0 tokens, $0.000000, 6 fields ok, success gate ok. Before PR #39 the same replay lost the Attach upload and the name fields on this form while reporting success; with the settle wait it held on every run here. Cost of the whole checkpoint: $0.001873. The free two-replay check on the earlier test-data playbook (determinism IDENTICAL, 0 calls) was run before it.

- **Checkpoint G (Task 14 demo re-run, user present, after PR #39 changed the replay path):** `demo/scenario4_broken.py` on the mock ATS with the OpenAI key (user-approved, up to $0.01), run logs in a scratch `JOBAGENT_RUNS_DIR`. `ALL SCENARIO 4 CHECKS PASSED`. Learn: 6 `step-decision` rows, 9,841 tokens, $0.001533. Soft break: 0 rows, rung-(b) heal logged, IDENTICAL. Hard break: exactly 1 `repair` row, 2,357 tokens, $0.006987; playbook re-keyed ('First Name' → 'First Name (v2)', 'Attach' → 'Attach (v2)'). Replays 4 and 5: 0 rows, 0 tokens, IDENTICAL, 12 actions each. Total $0.008520 (12,198 tokens). The repair figure matches the 3 earlier runs (2,342 tokens, $0.006837), so the settle wait and hold did not change the repair flow, and the 2-call repeat did not appear in this 4th run either. Tasks 18–22 are all done and their known limits are in `docs/edge-cases.md` (#15–19); no open item remains.

- **Checkpoint I (Phase 4 exit check, user present, after PR #42, `main` at `705c501`):** `make lint` clean; `make test` **447 passed, 0 failed** (5 min 7 s). Docker smoke re-run by the user on the current code (after PR #39 changed the replay path): 7 fields ok, `replay LLM calls: 0, tokens: 0, cost $0.000000`, `success gate: ok=True`, `new meter rows: 0`, `SMOKE OK`. `docs/metrics.md` and `docs/metrics.csv` regenerate byte-for-byte from `storage/runs-comparison` with `python -m jobagent.metrics.report`. Research doc: 8 answers (Q1–Q8), 5 pages exported to PDF with Chromium. README: every entry point (`apply`, `replay`, `agent_a`, `agent_b`, `metrics.report`) starts with `--help`, `demo/run_all.sh` and `docker/smoke.sh` exist. One README fix: scenario 2 only replays what scenario 1 learned in the same run set, so run on its own it fails with `at least one learned form was replayed (measured: 0)`; the README line now says to run it after scenario 1. Not re-run for this check: scenarios 1, 3, 4 and 5 as a block (`run_all.sh`, paid). Scenario 4 was re-run at Checkpoint G, the real-form replay at Checkpoint F. Cost of this checkpoint: $0.

- **Research doc (Task 30):** all 8 questions answered, no unmeasured slot left; exported to PDF with Chromium (A4, 11 pt, 20 mm margins) it is **5 pages** (page 5 about a quarter full), counted from the PDF, not estimated. Numbers come from this file and `docs/metrics.md`.

- **Exit check:** pending — three-way metrics table, research doc measured numbers, README, Dockerfile smoke run, demo video, deliverable packaging.

## Phase 5 — Honest gate, custom dropdowns, transfer

- **Start:** 2026-12-07 (after Checkpoint I). Plan: `tasks/plan.md` Phase 5; tasks 32–39, checkpoints J–L in `tasks/todo.md`.
- **Why:** a user run of `python -m jobagent.apply https://job-boards.greenhouse.io/affirm/jobs/8017286003 --relearn` (own profile, fill-only) logged `skipping 6 custom-dropdown field(s)` — Country, Pronouns, sponsorship in Canada, U.S. state or Canadian province, how did you first learn about Affirm, previously employed at Affirm, all marked required — and still printed `learn gate: ok=True` and, on replay, `success gate: ok=True`. Learn: 9 calls, 12,218 tokens, $0.001919 (run `edd7e90efdd4`). Every reported success on a form with a required custom dropdown is therefore too high; the size of that effect on the Phase 4 job set is Task 33.
- **Task 33 — required dropdowns on the frozen job set (`python demo/count_required_dropdowns.py`, 2026-12-07, read only, no model call, $0):** affirm 6, cloudflare 4, figma 4, reddit 11, robinhood 13, mock 0. Every real form has required dropdowns: Country (5 of 5), "Location (City)" (an async search, 4 of 5), work authorization / sponsorship (4 of 5), relocation (cloudflare), "worked here before" (affirm, figma, robinhood), sensitive EEO questions (reddit, robinhood) and pronouns / source (affirm), a privacy-policy "I agree" (reddit), and questions no profile key covers (robinhood: law degree, state bar, employee relationships, government officials). No agent filled a dropdown in the Phase 4 run, so under the new gate **every real-job pass in that run is a fail** and only the mock form passes: Baseline A 3 of 6 → 1 of 6, Baseline B 4 of 6 → 1 of 6, ours learn 3 of 6 → 1 of 6, ours replay passes 3 → 1 (mock). Re-score printed per logged run by the script; `docs/metrics.md` is left as generated. The 0-token replay claim is unchanged (it is about tokens, not the gate), but its successes on real forms were not real successes.
- **Decision 0 (open):** hold the submission and redo the package with the new numbers, or ship Phase 5 as a dated addendum. The Phase 4 numbers above stay as they were measured either way.
- **Exit check:** pending.
