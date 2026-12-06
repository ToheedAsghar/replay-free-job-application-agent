# Learn-Once, Replay-Free Job-Application Agent

A browser automation agent that learns to fill job application forms once, then replays that knowledge on similar forms with ~zero tokens and identical deterministic action sequences.

**Core claim:** AI is paid for once per task family (ATS type), and repeat runs cost ~0 tokens with equal-or-better success. First run learns; later runs replay from a playbook, with self-healing recovery from page changes.

## Quick Start

### Prerequisites

- Python 3.12 (via `pyenv 3.12.9`)
- OpenAI API key (placed in `.env`)
- Chromium (installed via `playwright install chromium`)

### Setup

```bash
# Clone and prepare
git clone <repo-url>
cd home-assignment
python -m venv .venv
source .venv/bin/activate

# Install dependencies
pip install -e .
playwright install chromium

# Set up environment
cp .env.example .env
# Edit .env and add your OPENAI_API_KEY
```

### Run a Demo

```bash
# Scenario 4: broken-flow demo (learn intact form, heal when broken; uses the test profile)
python demo/scenario4_broken.py

# Or manually replay a learned form (needs ~/.jobagent/, see Profile data, or --profile PATH)
python -m jobagent.replay <form-url> --store-root storage/
```

## How It Works

### The Learning-Once Model

| Field kind | Handling | Cost |
|---|---|---|
| Standard field (name, email, phone, resume, city, …) | Replay from playbook (selector bundle + profile value) | 0 tokens |
| Fact question (work auth, sponsorship, relocation, …) | Profile fact value via matcher | 0 tokens |
| Known custom question | Saved answer via matcher | 0 tokens |
| Common free-text ("why this role", etc.) | Code template filled with company/role | 0 tokens |
| Truly new question | One small AI call → saved after validation | ~1 call, then free |

**Facts before AI.** Profile facts (work authorization, sponsorship needed, willingness to relocate) are answered from fixed profile values, never AI guesses that could be repeated forever.

**Templates before AI.** Common free-text ("why this role", "why this company") are filled from code templates with company and role slots, labeled clearly as templates, not AI.

**Always validated.** Every AI answer is validated by code before use — it never reaches the page or storage unverified.

### Self-Healing Ladder (Phase 3)

When a page changes (IDs renamed, labels rewired), the agent climbs a healing ladder:

1. **Rung (a):** Fallback selectors kept on each field
2. **Rung (b):** Deterministic fuzzy re-locate by label/aria text (rapidfuzz ≥0.82)
3. **Rung (c):** One metered repair call per attempt (gpt-4o) → playbook patched → next run free

Soft page breaks heal free (rung b). Hard breaks cost one repair call and patch the playbook forever.

### Determinism

Replay paths are pure code — given the same form and playbook, two runs produce identical action sequences (asserted in tests, logged in demo outputs).

## Project Structure

```
├── README.md                           # This file
├── PHASES.md                           # Phase timeline + exit-check results
├── Makefile                            # make lint / make format / make test
├── pyproject.toml                      # Dependencies (pinned) + ruff/isort config
├── .env.example                        # Template for OPENAI_API_KEY
├── specs/validation.md                 # V1–V8 validation rules (single source of truth)
├── docs/
│   ├── plan.md                         # Full implementation plan
│   ├── research.md                     # Research doc (measured numbers)
│   └── edge-cases.md                   # Known limitations, handled / tested
├── jobagent/
│   ├── config.py                       # .env API-key loading, canonical paths, profile loader
│   ├── llm/
│   │   ├── client.py                   # OpenAI API wrapper
│   │   ├── meter.py                    # Token/cost tracking → storage/runs/tokens.jsonl
│   │   └── pricing.json                # OpenAI pricing table
│   ├── browser/
│   │   ├── session.py                  # Playwright + hard Submit block + domain check
│   │   ├── snapshot.py                 # Form-scoped a11y snapshot (compact JSON)
│   │   └── dom.py                      # Field identification + V2 read-back helpers
│   ├── baseline/
│   │   └── agent_a.py                  # AI on every step (learning baseline)
│   ├── replay/
│   │   ├── executor.py                 # Per-field replay loop + routing + healing
│   │   ├── templates.py                # Free-text template filling
│   │   └── __main__.py                 # CLI runner (run a replay twice, check determinism)
│   ├── recorder/
│   │   ├── builder.py                  # Per-field playbook builder + selector success counters
│   │   ├── fingerprint.py              # Page fingerprint → ats_family
│   │   └── store.py                    # Playbook and saved-answer store (V5)
│   ├── matcher/
│   │   ├── matcher.py                  # Question matcher (V7)
│   │   ├── mapping.py                  # Value → dropdown option mapping
│   │   ├── normalize.py                # Question normalization + similarity
│   │   ├── resolver.py                 # Sensitive → matcher → one metered AI call
│   │   └── canonical.json              # Canonical questions
│   ├── healing/
│   │   └── repair.py                   # Rung (c): one metered locator-repair call
│   └── validation/
│       ├── ai_output.py                # V1: AI output validation
│       ├── verify.py                   # V2: read-back; V3: page-end gate; shared success gate
│       └── retry.py                    # V4: one-retry ladder; V8: run limits + domain check
├── demo/
│   └── scenario4_broken.py             # Broken-flow demo: learn → soft break → hard break → heal → replay
├── broken_page/
│   ├── original.html                   # Saved real Greenhouse form
│   ├── soft.html                       # IDs/names renamed (soft break)
│   ├── hard.html                       # IDs/names + labels suffixed (hard break)
│   ├── break.py                        # Deterministic break generation
│   ├── serve.py                        # Local ephemeral server for broken pages
│   └── expected_index.json             # Reference field index
├── mock_ats/
│   └── app.py                          # Minimal Greenhouse-like form (full-submit path)
├── test_data/
│   ├── profile.json                    # Test profile (standard, facts, sensitive, templates)
│   └── resume.pdf                      # Test resume
├── tests/
│   ├── test_replay.py                  # Replay executor + determinism
│   ├── test_healing.py                 # Healing ladder + repair calls
│   ├── test_validation_*.py            # Validation rules
│   ├── test_matcher.py                 # Question matcher (rapidfuzz + profile facts)
│   └── ...                             # Other component tests
├── storage/                            # Gitignored: playbooks/, runs/, memory/
└── .github/
    └── pull_request_template.md        # PR guidelines
```

## Validation Rules (V1–V8)

**Single source of truth:** [`specs/validation.md`](specs/validation.md)

The agent never trusts AI output. Every answer is validated by code before use:

- **V1:** JSON parse + action vocabulary + field existence + real-option check
- **V2:** Post-action read-back verification
- **V3:** Page-end gate (continue / page advanced / page complete / unknown)
- **V4:** One-retry ladder with error feedback (the only AI retry system)
- **V5:** Save-only-validated (persistence gate)
- **V6:** Sensitive categories (gender, race, disability, salary, etc.) — fixed answers only, never AI
- **V7:** Matcher safety (threshold 0.82, guard keywords, opposite pairs)
- **V8:** Run limits + domain check (token cap, dollar cap, max actions per page, expected domain)

For details, rationale, and test cases, see [`specs/validation.md`](specs/validation.md).

## Usage

### Learn Once (Baseline A)

```bash
python -m jobagent.baseline.agent_a <url> \
  --record \
  --run-id my-run \
  --store-root storage/ \
  --model gpt-4o-mini
```

Fills the form, records every action, and saves a playbook under the detected `ats_family`.

### Replay (Deterministic Reruns)

```bash
python -m jobagent.replay <url> \
  --store-root storage/ \
  --family greenhouse  # optional: pin playbook by name instead of fingerprinting
```

Replays the same form twice using the learned playbook. Outputs:
- Action log (field: action=value [source])
- LLM calls spent (0 for clean forms)
- `REPLAY DETERMINISM: IDENTICAL | DIFFERENT`

Exit code 0 iff all ok and determinism is IDENTICAL.

### Demo Scenarios

```bash
# Scenario 4: broken-flow demo
python demo/scenario4_broken.py

# Output: measured tokens/cost per leg (learn, soft replay, hard replay, etc.)
# Self-asserts all criteria; exits non-zero on failure
```

### Docker

```bash
docker build -t jobagent .
docker run --rm jobagent                                   # prints usage
docker run --rm --ipc=host --entrypoint bash jobagent docker/smoke.sh   # smoke run: mock ATS, no API key, no cost

# a real job: mount your profile read-only and pass the key
docker run --rm --ipc=host -v ~/.jobagent:/home/pwuser/.jobagent:ro -e OPENAI_API_KEY jobagent <job-url>
```

The image holds no `.env`, profile or `storage/`. The smoke run replays a seeded playbook (`docker/seed/`, made without any model call by `PYTHONPATH=. python docker/make_seed.py`) against the mock ATS. A playbook learned inside a container is lost when it exits; mount a folder at `/app/storage` to keep it. The folder must be writable by `pwuser` (UID 1001 in this image), so a host-owned bind mount often needs `chmod`/`chown` first; a named volume (`-v jobagent-storage:/app/storage`) avoids that.

## Development

### Linting and formatting

```bash
make lint      # isort --check + ruff check + ruff format --check
make format    # isort + ruff format --fix
make test      # pytest
```

All must pass before opening a pull request.

### Running tests

```bash
.venv/bin/pytest tests/ -v
```

Key test files:
- `test_validation.py` — V1–V8 rules
- `test_matcher.py` — Question matching (rapidfuzz, profile facts)
- `test_replay.py` — Determinism, field routing, healing
- `test_healing.py` — Self-healing ladder

### Profile data

Your answers and resume live outside the repo, side by side in `~/.jobagent/` (`profile.json` and `resume.pdf`). To start, copy `test_data/profile.json` there and replace its values with yours:

```bash
mkdir -p -m 700 ~/.jobagent
cp test_data/profile.json ~/.jobagent/profile.json
cp /path/to/your-resume.pdf ~/.jobagent/resume.pdf
```

Both `agent_a` and `replay` accept `--profile PATH` to use another profile. A relative `resume_path` is resolved against the profile's folder. A playbook replays only with the profile it was learned with: after changing any answer, or switching profiles, learn the form again with `--record` (a paid run). `test_data/` is the test fixture.

```json
{
  "standard": {
    "first_name": "...",
    "email": "...",
    "phone": "...",
    "resume_path": "..."
  },
  "facts": {
    "work_authorized": {
      "value": true,
      "wordings": ["work authorized", "right to work", "us work authorization"]
    }
  },
  "sensitive": {
    "gender": "...",
    "race": "..."
  },
  "templates": {
    "why_this_role": "I am excited about {role} because...",
    "why_this_company": "I admire {company} for..."
  }
}
```

## Project Phases

See [`PHASES.md`](PHASES.md) for detailed timeline and exit-check results.

- **Phase 0** (done): Repo, tooling, PR workflow
- **Phase 1** (done): Foundation — meter, validation V1–V4+V8, browser + hard Submit block, Baseline A
- **Phase 2** (done): Learn and replay — recorder, playbook, question matcher, V5–V7, determinism proven
- **Phase 3** (in progress): Transfer and healing — self-healing ladder, broken-flow demo
- **Phase 4** (pending): Metrics table, research doc, README, Dockerfile, demo video

## Real Site Behavior

- **Fill only:** Every field except Submit is filled
- **Never submit:** Submit is never clicked on real domains (hard block in `browser/session.py`)
- **Success = required fields correct ∧ Submit found ∧ Submit not clicked**
- **No fake applications:** No real recruiter pipeline is polluted

For public job discovery, the agent uses public ATS boards APIs only:
- Greenhouse: `boards-api.greenhouse.io`
- Lever: `api.lever.co`

## Known Limitations

See [`docs/edge-cases.md`](docs/edge-cases.md) for detailed handling:

- **Custom react-select dropdowns** — skipped (requires script execution). Common on Greenhouse (work-auth, sponsorship, EEO).
- **External scripts** (reCAPTCHA, etc.) — transient, may change field keys live
- **Resume upload** — transient DOM node on some forms; handled with bounded wait
- **Shadow DOM / iframes** — not currently supported

## Token Metering

Every LLM call is logged to `storage/runs/tokens.jsonl`:

```json
{
  "run_id": "...",
  "purpose": "step_decision|new_question|repair|...",
  "model": "gpt-4o-mini|gpt-4o|...",
  "prompt_tokens": 1234,
  "completion_tokens": 56,
  "cost_usd": 0.000189,
  "latency_ms": 450,
  "timestamp": "2026-12-05T...",
  "error": null
}
```

Pricing is sourced from `jobagent/llm/pricing.json` (OpenAI official rates).

## Documentation

- **Full plan:** [`docs/plan.md`](docs/plan.md)
- **Research doc (measured numbers):** [`docs/research.md`](docs/research.md)
- **Validation rules (V1–V8):** [`specs/validation.md`](specs/validation.md)
- **Edge cases & known limitations:** [`docs/edge-cases.md`](docs/edge-cases.md)
- **Phase timeline & exit checks:** [`PHASES.md`](PHASES.md)

## Deliverables

The project produces:

1. Working agent that learns once and replays for free
2. Research doc (`docs/research.md`) with measured token breakdown and baseline comparisons
3. Broken-flow demo proving self-healing
4. Metrics table comparing AI-every-step vs AI-once-per-page vs learn-once
5. Dockerfile for containerized runs
6. Demo video (5–10 min)

## License

This is a home assignment for educational purposes.

---

**Last updated:** December 5, 2026 | **Phase:** 3 (Transfer and healing, in progress)
