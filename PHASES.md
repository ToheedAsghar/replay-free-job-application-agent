# PHASES.md

Committed log: each phase's start time and exit-check result. Source of truth for the plan: `docs/plan.md`.

Phase discipline: a phase starts only after the previous exit check passes. Phase 3 must start by hour 36 at the latest (counting from 2026-12-01 14:27 PKT ⇒ deadline 2026-12-03 02:27 PKT).

## Phase 0 — Repo, tooling, PR workflow

- **Start:** 2026-12-01 14:31 PKT
- **Exit check:** **PASSED (2026-12-01)** — first commit `10ec1ef` on `main` (scaffold, configs, templates); `pre-commit run --all-files` passed; test PR #1 opened with local `make lint` + `make test` results in its description and merged by the user on 2026-12-01 as merge commit `212e39b`.

## Phase 1 — Foundation

- **Start:** 2026-12-01 15:19 PKT (Phase 0 exit check passed)
- **Exit check:** pending — Baseline A fills the mock form AND one real Greenhouse form (no submit), tokens and cost printed from the meter; on the real form the other fields are filled after the resume upload finishes and every field is verified by read-back.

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

- **Start:** pending
- **Exit check:** pending — second Greenhouse company filled with near-zero tokens; two replays give identical action logs.

## Phase 3 — Transfer and heal

- **Start:** pending (must start by 2026-12-03 02:27 PKT)
- **Exit check:** pending — broken page heals; next run costs zero tokens.

## Phase 4 — Compare and package

- **Start:** pending
- **Exit check:** pending — three-way metrics table, research doc measured numbers, README, Dockerfile smoke run, demo video, deliverable packaging.
