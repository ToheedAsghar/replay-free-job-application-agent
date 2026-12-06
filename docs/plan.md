# Learn-Once, Replay-Free Job-Application Agent — Implementation Plan

## Context

72-hour home assignment (due ~2026-12-04): build a browser agent that applies to jobs on company career sites, proving that **AI is paid for once per task family** and similar repeat runs cost ~0 tokens with equal-or-better success and deterministic paths. Deliverables: research doc (≤5pp), working demo with per-run token counter, metrics table, README, 5–10 min demo video, private GitHub repo. Greenfield repo at `/home/toheed/Documents/Projects/home-assignment` (currently empty; will `git init`).

**Decisions locked with user:**
- Real sites (Greenhouse/Lever/etc.): **fill every field, NEVER click final Submit**. Success = **all required fields correct ∧ Submit found ∧ Submit not clicked**. Optional fields: fill when the profile has a value; an optional-field failure is logged and reported but does **not** fail the run. No fake applications sent to real recruiters.
- Job sourcing: **public ATS boards APIs only** (boards-api.greenhouse.io, api.lever.co) — LinkedIn skipped by user decision; documented honestly as a deviation from the assignment text.
- LLM: **OpenAI official API** (user provides `OPENAI_API_KEY` at build start; stored in gitignored `.env`). `gpt-4o-mini` for step decisions/answers, `gpt-4o` (configurable) for rare repair calls. OpenAI usage + published prices feed the cost table. **Report measured numbers only — no estimates anywhere.**
- **Python 3.12** via the already-installed pyenv 3.12.9 (not system 3.14 — package-compat risk). venv at `.venv`.
- **Replay is per field, not per whole form** (see Core idea). **Fact questions come from the profile, not AI** (see below).
- Plan is **phased, not day-based**; a phase starts only after the previous exit check passes (see Phases).

## Core idea

First run: an AI agent explores and fills a form while a **recorder** captures every successful action as a step record (intent + ranked selector bundle + postcondition). From this we build a **per-field playbook** for the ATS family (standard fields + navigation steps). Later runs fill **field by field**:

| Field kind | Handling | Cost |
|---|---|---|
| Standard field (name, email, phone, resume, city, …) | Replay from the ATS-family playbook (selector bundle + profile value) | 0 tokens |
| Fact question (work authorization, sponsorship, relocation, …) | Matcher → **profile fact** — AI never supplies fact values | 0 tokens |
| Custom question the matcher knows (incl. paraphrases) | Question matcher → saved answer | 0 tokens |
| Common free-text ("why this role", "why this company", cover letter) | **Template filled by code** with company, role, profile facts | 0 tokens |
| Truly new question | **One** small AI call for that field only → saved after validation | ~1 call, then free |

A form only needs the ATS family to match (URL/DOM signature) to reuse the playbook — different custom questions at every company no longer block reuse. Broken flows climb a **self-healing ladder** (fallback selectors → fuzzy re-locate → one repair call → playbook patched → free again). Best path (research Q5): every playbook step keeps a **success count per selector type** and the winning selector is promoted to the top — a few lines of code, no planner. Same job → same action sequence (replay is pure code).

**Facts before AI.** `profile.json`'s `facts` section holds — work authorization, sponsorship needed, willing to relocate, and similar yes/no facts. Each fact has a **value and a list of accepted wordings**; the matcher uses the wordings to map a question to the fact key, and the value comes from the profile. Reason: a wrong first AI answer would be saved and repeated forever. Even for a brand-new fact-shaped question, at most one AI call may *classify* it to a fact key (validated against the profile's key list) — the value still comes from the profile. AI answers only truly new questions.

**Templates before AI.** Common free-text questions ("why this role", "why this company", cover letter) are answered from `profile.json`'s `templates` section — templates with slots (company, role, profile facts) filled in code, zero tokens. AI is only for truly new questions. The README states plainly that these are **templates, not AI answers**.

**Never trust AI output.** Every AI answer — baselines included — is untrusted input: a validation layer checks it with code *before* use, verifies the action's effect *after* execution, gates what may be persisted, and keeps AI away from sensitive questions. Single source of truth for the rules: `specs/validation.md` (see Validation layer).

## Architecture / repo structure

```
/home/toheed/Documents/Projects/home-assignment/
├── README.md                  # quickstart, demo instructions, 3–4 lines on validation + link to specs/validation.md, notes free-text templates are templates not AI answers, honest limitations
├── PHASES.md                  # phase start times + exit-check results + Phase 1 PR-per-spec plan (committed log)
├── Makefile                   # make lint / make format / make test
├── .gitignore                 # .venv/ .env storage/ __pycache__/ .pytest_cache/ .ruff_cache/ node_modules/
├── .env.example               # OPENAI_API_KEY= (empty) — the real .env is never committed
├── .pre-commit-config.yaml    # isort, ruff lint --fix, ruff-format, trailing-whitespace, end-of-file-fixer
├── .github/
│   └── pull_request_template.md   # what changed, how tested, token impact; checklist: make lint passes locally, make test passes locally, no secrets, validation rules respected
├── docs/
│   ├── research.md            # Part 1 (≤5pp, answers all 8 questions)
│   └── edge-cases.md          # each edge case marked handled / tested / known limitation (kept current as we go)
├── specs/validation.md        # V1–V8 SINGLE source of truth (V1–V4 + V8 written in Phase 1; V5–V7 added in Phase 2; no copies elsewhere)
├── Dockerfile                 # small, Phase 4 (graded: agent must run in a container/on a server)
├── pyproject.toml             # deps pinned: openai, playwright, fastapi, uvicorn, pydantic, rapidfuzz, jinja2, httpx;
│                              #   ruff + isort config (line length 120; ruff I-rules OFF — isort owns imports; isort profile="black")
├── test_data/
│   ├── profile.json           # ALL answers, 4 sections: standard (name/email/phone/city/resume path),
│   │                          #   facts (value + accepted wordings), sensitive (fixed, never AI),
│   │                          #   templates (free-text, slots: company, role, profile facts)
│   └── resume.pdf             # test resume, referenced by profile.standard.resume_path
├── jobagent/
│   ├── config.py              # env, .env key, pricing.json, loads test_data/profile.json
│   ├── llm/
│   │   ├── client.py          # OpenAI SDK wrapper — shared by ALL agents (apples-to-apples)
│   │   ├── meter.py           # every call → storage/runs/tokens.jsonl (tokens, $, latency, purpose)
│   │   └── prompts.py         # frozen prompt templates
│   ├── browser/
│   │   ├── session.py         # Playwright headless chromium, screenshots, waits; HARD Submit block on real domains; domain check (V8); break-injection hook
│   │   └── snapshot.py        # form-scoped a11y snapshot → compact JSON (NOT full page: this is where the tokens go)
│   ├── baseline/
│   │   ├── agent_a.py         # AI on every step (Phase 1)
│   │   └── agent_b.py         # AI once per page, no memory (Phase 4)
│   ├── recorder/recorder.py   # wraps each successful action into a trace step
│   ├── playbooks/
│   │   ├── builder.py         # trace → per-field playbook (standard fields + nav steps, selector bundles)
│   │   ├── fingerprint.py     # ats_family detection + field classification (standard / fact / custom)
│   │   └── store.py           # playbook persistence + lookup by ats_family
│   ├── replay/
│   │   ├── executor.py        # per-field loop: classify → route (playbook / fact / matcher / template / 1 AI call) → fill
│   │   ├── selectors.py       # bundle resolution + fuzzy re-locate (healing rungs a/b) + per-selector-type success counts (winner floats to top)
│   │   └── answers.py         # slot → test-profile value
│   ├── memory/questions.py    # matcher (rapidfuzz + token-set overlap + synonym table) + fact-key mapping + learning
│   ├── healing/repair.py      # rung c: one LLM call → patch playbook → free again
│   ├── validation/
│   │   ├── ai_output.py       # V1: JSON parse, action vocab, field existence, real-option checks
│   │   ├── verify.py          # V2 read-back + V3 page-end gate + the ONE shared success gate (all agents; logs which check failed)
│   │   ├── retry.py           # V4: one-retry ladder with error feedback (the ONLY retry system for AI) + V8 run limits (token/$ caps per run, max actions per page)
│   │   └── sensitive.py       # V6: fixed answers from profile; AI never sees these categories
│   ├── jobs/
│   │   ├── discovery.py       # Greenhouse/Lever boards APIs (random seeded picks; ?questions=true)
│   │   └── models.py          # Job/Run/Playbook pydantic models
│   └── metrics/report.py      # tokens.jsonl + run manifests → metrics table (md + csv)
├── mock_ats/                  # local FastAPI "Greenhouse-like" forms + variant B (broken) — LAST backup for breakage demo, full-submit path demo
├── broken_page/               # saved local copy of a real Greenhouse form (IDs/labels changed), served locally — primary break surface
├── demo/                      # scenario1..5 drivers + run_all.sh + make_report.py
├── storage/                   # gitignored: traces/, playbooks/, runs/, memory/
└── tests/                     # matcher (real Greenhouse question texts), selectors, fingerprint, playbook round-trip, per-field routing, meter, validation V1–V8
```

**Key mechanics:**
- **Selector bundles**: each target gets ranked strategies (role+label → name → css → xpath → text). Replay resolves the first that matches; deterministic order.
- **Question matcher** (0 tokens, 0 API): normalization (casefold) + **rapidfuzz + token-set overlap + a synonym table** against a **~15-entry canonical question list** (synonym table seeded with simple rules: US↔United States, "right to work"↔"authorized to work", …). Fact questions map to profile fact keys via each fact's **accepted wordings**; other known questions map to saved answers; common free-text maps to code templates. Truly new questions → one AI call → validated entry saved. **Test cases are built from real question texts pulled from the Greenhouse API (`?questions=true`)**. No embeddings — add them only if tests fail. Safety rules (threshold, guard keywords, opposite pairs) live in `specs/validation.md` (V7).
- **One shared success gate**: a single function checks all required fields correct ∧ Submit found ∧ Submit not clicked. **Baseline A, Baseline B and our agent all call it**, so the metrics table measures success the same way for all three. On failure it logs **which check** failed.
- **Hard Submit block**: `browser/session.py` fails any click on a Submit-like button on real domains — the only path allowed to click Submit is the mock ATS full-submit path. Tested.
- **Run limits + domain check (V8)**: the run **stops and reports** when it hits the token cap per run, the dollar cap per run, or the max actions per page, or when the browser leaves the expected ATS domain.
- **Value → option mapping**: profile fact values and sensitive fixed answers map to the real dropdown option **by meaning** (via accepted wordings), never raw string equality. Guard words still apply — a "yes" can never select a sponsorship-required option. Opposite-pair tests included.
- **Routing gate**: same `ats_family` (URL/DOM signature) → per-field routing as in Core idea. Custom questions never block reuse of standard fields.
- **Self-healing ladder**: (a) fallback selectors → (b) deterministic fuzzy re-locate by label/aria text → (c) ONE LLM call (snapshot + failed step → replacement selector) → playbook patched → next run 0 calls. Replay failures use this ladder only — no generic retry system.
- **Break surface for the broken-flow demo** (in order): (1) **primary** — a saved local copy of a real Greenhouse form with changed IDs and labels, served locally, used only after checking the copy still behaves like the real page (custom dropdowns need their scripts); (2) if the copy misbehaves — Playwright route interception rewriting the real page's HTML; (3) **last backup** — mock variant B. The video says clearly which surface was used and that *we broke the page ourselves*.
- **Determinism claim** (honest scope): replay path is pure code — same job → same action sequence, asserted in tests (identical intent/value log across two replays). First-run LLM variance accepted and reported.
- **Token metering**: shared client; JSONL row per call (run_id, purpose, model, prompt/completion tokens, $ from pricing.json, latency). Baseline A, Baseline B and learn-once use the same meter → honest comparison. Retries and repair calls are metered like any other call.

## Validation layer

Never trust AI output — checked by code, not vibes. The **single source of truth** for the V1–V8 rules (validate before use, verify after action, page-end gate, one-retry ladder, run limits + domain check, save-only-validated, sensitive fixed answers, matcher safety) is **`specs/validation.md`** — staged: **V1–V4 + V8 written first thing in Phase 1**, **V5–V7 added in Phase 2** when the matcher and memory exist — and changed only there so the copies cannot drift. **V8 covers exactly: token cap per run, dollar cap per run, max actions per page, and the domain check.** The implementation is `jobagent/validation/` (V1–V4 + V8 in Phase 1; V5–V7 in Phase 2); the README gets 3–4 lines about validation and links to the file.

**Review amendments to apply when writing `specs/validation.md`:** sensitive categories are gender, race, disability, veteran status, salary, how-did-you-hear, **LGBTQ, pronouns, criminal record/conviction** — answers come from fixed test-profile values and never from AI; the matcher's minimum score (0.82) is a **starting guess — tune it using the tests**.

## Demo scenarios (drivers in `demo/`)

Real-site runs: **fill only, never submit**; success = **all required fields correct ∧ Submit found ∧ Submit not clicked**, enforced by the **one shared success gate** that Baseline A, Baseline B and our agent all call (failure logs which check failed). Optional fields: fill when the profile has a value; an optional-field failure is logged and reported but does **not** fail the run. Jobs picked at random (seeded) from Greenhouse/Lever boards APIs. All numbers in outputs and docs are measured — no estimates.

1. **Job 1, new site** — real Greenhouse form, full AI run + recorder. Tokens and cost printed live from the meter. Build the `greenhouse` standard-field playbook.
2. **Jobs 2–5, similar forms** — other Greenhouse companies. Standard fields replay free; fact questions answered from profile facts; custom fields answered by matcher free; common free-text answered from code templates; only truly new questions cost one small call each (then saved). Near-zero vs baseline; **0 calls for any field already learned**; two consecutive replays produce identical action logs. Per-run numbers reported honestly.
3. **Something new** — (a) paraphrased work-auth question → answered **free** from a profile fact via the matcher (the spec's US-work-auth pair included), (b) common free-text ("why this role") → **template, 0 tokens** (shown labeled as template, not AI), (c) a truly new question → **one** AI call for that field only → saved after validation → immediate re-run at 0 calls. Real forms picked via `?questions=true` for differing question sets; mock variant C is a labeled fallback if needed.
4. **Broken flow** — **break a page ourselves** (primary: a locally served copy of a real Greenhouse form with renamed IDs + changed labels — verified to behave like the real page first; fallback: Playwright route interception rewriting the real page's HTML; last backup: mock variant B; shown on screen). Soft break heals at rung (b) with 0 calls; hard break costs **one** repair call → playbook patched → re-run free and deterministic. The video says clearly which surface was used.
5. **Baselines** — same job set with **Baseline A (AI every step)** and **Baseline B (AI once per page, no memory)**. `metrics/report.py` renders the required table — columns for AI-every-step, AI-once-per-page, and our agent: **tokens/run | $/run | success % | time/run** (+ LLM-calls/run, determinism), averaged across runs.

Mock ATS also provides a **full-submit** path — the only place Submit is ever clicked, enforced by the **hard Submit block** — to prove the fill pipeline end-to-end without polluting real hiring pipelines.

## Research doc (docs/research.md, ≤5pp)

Answers the 8 required questions using **measured numbers from our own runs** (Q1 token breakdown: form-scoped snapshot vs full-page context; Q7 cost table: both baselines vs ours). Q6 reuses the existing-tools survey: Playwright = substrate (reuse); Stagehand/Agent-E = snapshot ideas (borrow); browser-use/Skyvern/computer-use = the AI-every-time paradigm we beat (cite); UiPath record-replay + OPAL/form-taxonomy + WebLists/TESSARA = closest prior work (cite, state the gap we fill: per-field playbook + zero-LLM replay + transfer + self-heal + honest token accounting). Q8 roadmap: week 1 / month 1 / month 3. Q5 (best path) is answered by the per-selector-type success counters kept in playbook steps (winning selector promoted to top) — no planner. **Skeleton (Q1, 2, 3, 5, 6, 8) started during Phase 2; Phase 4 fills measured numbers (Q1, Q7) and finishes.**

## Phases

Sequential — **a phase starts only after the previous exit check passes**, however long each takes. **Log each phase's start time (and exit-check result) in `PHASES.md`.** **Phase 3 must start by hour 36 at the latest.** **Do not start Phase 1 until the Phase 0 exit check passes.** **Keep `docs/edge-cases.md` current as we go** — every edge case marked handled / tested / known limitation (starting list: custom dropdowns, searchable dropdowns, resume upload + auto-fill overwrite, iframes, shadow DOM, conditional fields, captcha, apply opening a new tab, selector matching two elements, healed target being the wrong field).

**Phase 0 — Repo, tooling, PR workflow.** *(No GitHub Actions — deadline. Local checks instead of CI.)*
1. **Repo**: `git init`, default branch `main`; `.gitignore` (`.venv/`, `.env`, `storage/`, `__pycache__/`, `.pytest_cache/`, `.ruff_cache/`, `node_modules/`); `.env.example` with empty `OPENAI_API_KEY=` (the real `.env` is never committed); empty `README.md` + `PHASES.md` (filled later); create the private GitHub repo with `gh` — **ask the user before the first push**.
2. **Linters and formatting**: ruff (lint + format) and isort (import sorting only). Line length 120. Ruff must **not** enable the I rules — isort owns import sorting; isort `profile = "black"`, same 120 line length, so the two never fight. All config in root `pyproject.toml`. pre-commit hooks: isort, ruff (lint `--fix`), ruff-format, trailing-whitespace, end-of-file-fixer — installed. pytest with one placeholder test (so `make test` has something to run).
3. **Local checks instead of CI**: Makefile with `make lint` (isort --check + ruff check + ruff format --check), `make format`, `make test` (pytest). **Before opening every PR: run `make lint` and `make test` locally and write the results in the PR description.**
4. **PR workflow** (applies to all phases): never commit directly to `main`; one branch + one PR per spec/feature (e.g. `phase-1/meter`, `phase-1/validation-v1-v4`, `phase-2/matcher`); small PRs, one concern per PR. Commit style: short and clear (`feat: add token meter`, `fix: …`, `test: …`, `docs: …`) — **no Claude co-authored trailer on any commit**. `.github/pull_request_template.md`: what changed, how it was tested, token impact (if any), checklist — **make lint passes locally, make test passes locally**, no secrets, validation rules respected. Squash merge. Open each PR with `gh pr create`, give the user the link, **wait for their approval before merging**. List the planned PRs for Phase 1 in `PHASES.md` (PR-per-spec plan).

*Exit check: `main` has the first commit (scaffold, configs, templates); `pre-commit run --all-files` passes locally; a test PR (e.g. the placeholder test) is open with local `make lint` + `make test` results in its description and approved by the user. Report the repo link and the PR link to the user.*

**Phase 1 — Foundation.** pyenv 3.12.9 venv; `.env` from user's `OPENAI_API_KEY`; **write `specs/validation.md` first** — V1–V4 + **V8 (token cap per run, dollar cap per run, max actions per page, domain check)**, plus the review amendments (V5–V7 land in Phase 2 when the matcher and memory exist); `llm/client.py` + `meter.py` (tests); validation **V1–V4 + V8** (tests); `browser/session.py` (incl. **hard Submit block** on real domains + **domain check**) + `snapshot.py`; minimal mock ATS (variant A); create `docs/edge-cases.md` (starting list, see Phases intro); **Baseline A**. On the real form: **fill the other fields after the resume upload finishes, then read every field back** (auto-fill can overwrite them).
*Exit check: Baseline A fills the mock form AND one real Greenhouse form (no submit), with tokens and cost printed; on the real form the other fields are filled after the resume upload finishes and every field is verified by read-back.*

**Phase 2 — Learn and replay.** recorder → per-field playbook builder (incl. per-selector-type success counters) + fingerprint + store; replay executor (per-field routing incl. free-text templates); question matcher (rapidfuzz + token-set overlap + synonym table; **test cases from real Greenhouse `?questions=true` question texts**) + **profile facts** (work authorization, sponsorship needed, willing to relocate, …); **value → dropdown-option mapping by meaning** (accepted wordings; guard words still apply); **add V5–V7 to `specs/validation.md`** (matcher and memory now exist); research doc skeleton (Q1, 2, 3, 5, 6, 8).
*Exit check: a second Greenhouse company is filled with near-zero tokens, and two replays give identical action logs.*

**Phase 3 — Transfer and heal.** new-field path (one AI call → saved → replay free), paraphrased questions, self-healing ladder, break-surface setup + demo (local copy of a real form → route interception → mock B last).
*Exit check: a broken page heals, and the next run costs zero tokens.*

**Phase 4 — Compare and package.** Baseline B; three-way metrics table; research doc measured numbers (Q1, Q7) + finish; README (incl. 3–4 lines on validation + link to `specs/validation.md`, and a note that free-text templates are templates, not AI answers); **small Dockerfile** (graded: the agent must run in a container or on a server) + one smoke run in it; demo video (screen-record terminal + browser — no ffmpeg); deliverable packaging (below).

**Phase 5 — Honest gate, custom dropdowns, transfer (added 2026-12-07, after Checkpoint I).** A real run on Affirm skipped 6 required custom dropdowns and still passed the gate. Phase 5 makes a required dropdown that was not filled fail the gate in every agent, fills dropdowns by code from the profile (a bounded AI call only for a non-sensitive question the profile cannot answer), records and replays them, then measures transfer across companies with one shared playbook (learn on Job 1, first attempt on Jobs 2–5). Portable playbook values (`Step.source`) come last and may be cut. Tasks and checkpoints: `tasks/plan.md` and `tasks/todo.md`, Phase 5. Out of scope: LinkedIn, Workday, a shared-engine refactor.

**If behind, cut in this order:** Baseline B → mock extras. **Never cut:** the validation layer, real-form replay. (Score weights: 40% demo, 25% transfer + healing.)

**Deliverable packaging** (user does the outward-facing steps; I prepare everything; the private GitHub repo already exists from Phase 0): draft email for shohzotnurullayev@gmail.com, daily-update drafts (end of each day, per the assignment), booking link reminder (cal.com/buildg.com/30min).

## Verification

- **Phase 0 exit**: `main` has the first commit (scaffold, configs, templates); `pre-commit run --all-files` passes locally; a test PR is open with local `make lint` + `make test` results in its description and approved by the user; every later PR uses the template, records its local check results in the description, squash-merges with user approval, and carries **no co-authored trailers**.
- `pytest` unit suite: selector bundle resolution, question matcher (**test cases built from real Greenhouse `?questions=true` question texts**, incl. the spec's US-work-auth pair; rapidfuzz + token-set overlap + synonym table; fact accepted-wordings mapping), fingerprint/field classification, playbook build/replay round-trip, per-field routing decisions (incl. fact → profile fact, free-text → template), meter cost math, shared success gate (each check fails independently and the log names the failed check), hard Submit block (a Submit-like click on a real domain fails; the mock full-submit path is allowed), value → option mapping by meaning (opposite pairs; "yes" never selects a sponsorship-required option).
- Scenario drivers self-assert: tokens.jsonl row counts (0 calls for already-learned fields; 1 call per truly-new question), determinism (identical action logs ×2), success via the shared gate (all three agents) = all required fields correct ∧ Submit found ∧ not clicked (real) / POST received (mock submit path), optional-field failures logged without failing the run, failed fields reported and storage contains only validated entries.
- `pytest` validation suite (against `specs/validation.md`): invalid JSON / illegal action / missing-or-ambiguous field / dropdown value not in DOM options / upload file missing → V1 rejects; read-back checks per action type incl. phone normalization → V2; page gate states → V3; exactly one retry then field-fail, and the healing path has no generic retry → V4; a failed V1 answer never reaches memory/playbooks (storage diff asserted) → V5; sensitive categories trigger zero LLM calls → V6; matcher threshold **tuned via these tests**, guard keywords, and opposite pairs (authorized-to-work vs require-sponsorship; relocate vs no-relocate; veteran vs not) → V7; run limits stop an over-budget run and report it (token cap per run, dollar cap per run, max actions per page), and the domain check stops a run that leaves the expected ATS domain → V8.
- `docs/edge-cases.md` covers the starting list (custom dropdowns, searchable dropdowns, resume upload + auto-fill overwrite, iframes, shadow DOM, conditional fields, captcha, apply opening a new tab, selector matching two elements, healed target being the wrong field) with each marked handled / tested / known limitation and kept current.
- Single-copy check: the V1–V8 rules exist only in `specs/validation.md`; plan and README link, no duplicate rule text.
- End-to-end: `demo/run_all.sh` → `docs/metrics.md` with the three-way table; token counter visible in every run's output.
- Research doc checked against the 8 questions and the 5pp cap; Dockerfile smoke run logged in `PHASES.md`.

## Risks & mitigations

| Risk | Mitigation |
|---|---|
| Anti-bot/Cloudflare on real career sites | Fill-only; polite delays; mock ATS guarantees demo completeness; failures reported, not hidden |
| Real-form quirks (dropdowns, resume upload, iframes) | Phase 1 exit check forces one real Greenhouse fill so problems surface early; Greenhouse/Lever are the scope (Workday real-site cut; extra-page generalization via mock) |
| Break surface misbehaves (local copy diverges from real page) | Verify the copy behaves like the real page first (custom dropdowns need scripts); fall back to route interception, then mock variant B; the video says which surface was used and that we broke the page ourselves |
| No `OPENAI_API_KEY` at build start | Phase 1 step 0: user provides key; everything else buildable/testable meanwhile |
| Package compat on new Python | pyenv **3.12.9** (already installed), pinned lockfile; no embeddings unless matcher tests fail |
| 72h budget | Phased gates + hour-36 deadline for Phase 3; agreed cut order: Baseline B, mock extras. Never cut: validation layer, real-form replay |
