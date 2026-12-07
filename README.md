# Learn-Once, Replay-Free Job-Application Agent

A browser automation agent that learns to fill job application forms once, then replays that knowledge on similar forms with ~zero tokens and identical deterministic action sequences.

**Core claim:** AI is paid for once per task family (ATS type), and repeat runs cost ~0 tokens with equal-or-better success. First run learns; later runs replay from a playbook, with self-healing recovery from page changes.

## Quick Start

### Prerequisites

- Python 3.12 or newer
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

### Your profile

Your answers and resume live outside the repo, side by side, in `~/.jobagent/`:

```bash
mkdir -p -m 700 ~/.jobagent
cp test_data/profile.json ~/.jobagent/profile.json   # then replace the example values with yours
cp /path/to/your-resume.pdf ~/.jobagent/resume.pdf
```

The shipped `profile.json` is made-up test data ("Jordan Example"). See [Profile data](#profile-data) for the keys.

### Fill one job application

```bash
python -m jobagent.apply <job-url>
```

One command per job URL. It identifies the ATS family, then:

| Situation | What happens | Cost |
|---|---|---|
| A playbook for this family exists | Replays it (fields, templates, saved answers) | 0 tokens |
| First time on this family | Prints the expected learn cost, learns the form once (fill-only), saves a playbook, then replays it | one paid learn run (measured on one Greenhouse form: 9 calls, 13,741 tokens, $0.002157) |
| The replay fails | Prints the failed fields and stops. It never learns again by itself | 0 |
| `--relearn` | Learns this form again, replacing its playbook | one paid learn run |

Role and company are read from the page title and the URL; `--role` and `--company` override them. If either is missing, the free-text answer that needs it is left empty and the run says which flag to pass.

**It never submits on a real site.** On a real domain every field is filled and the run stops at Submit, which is found but not clicked. `--mock` clicks Submit and is allowed on `localhost` only; against the mock ATS it also needs `--company`:

```bash
uvicorn mock_ats.app:app --port 8000 &
python -m jobagent.apply http://127.0.0.1:8000/ --mock --company Globex   # first run learns (paid); the second replays for free
```

A playbook replays only with the profile it was learned with. After you change any answer, learn again with `--relearn`.

### Run a demo

The demos use the made-up test profile, never `~/.jobagent`. Each one asserts its own criteria and exits non-zero on a miss.

```bash
python demo/scenario1_new_site.py --job 0   # a new site is learned once, tokens printed live (paid, about $0.002)
python demo/scenario2_similar_forms.py      # replays what scenario 1 learned, at 0 calls, identical logs (free; run it after scenario 1: it fails when nothing was learned)
python demo/scenario3_something_new.py      # a paraphrased fact is free, a template is labeled, one new question costs 1 call (about $0.0001)
python demo/scenario4_broken.py             # learn, break the page, heal it with one call, replay free (paid, about $0.008)
JOBAGENT_RUNS_DIR=storage/runs-comparison python demo/scenario5_baselines.py   # three agents on the frozen jobs (paid, about $0.065)
bash demo/run_all.sh                        # all five, then docs/metrics.md
JOBAGENT_RUNS_DIR=storage/runs-transfer python demo/scenario6_transfer.py   # transfer: learn one company's form, replay it on the other four (paid; not in run_all.sh)
```

The results of one full run are in [`docs/metrics.md`](docs/metrics.md) (generated from the run files, never edited by hand). The 5 real jobs are frozen in `demo/jobs.json` (`python demo/pick_jobs.py` regenerates them with the same seed). A script for recording the video is in [`docs/demo-script.md`](docs/demo-script.md).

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
├── Dockerfile                          # Container image (see Docker)
├── docker/                             # Smoke script + seed playbook for the container
├── specs/validation.md                 # V1–V8 validation rules (single source of truth)
├── docs/
│   ├── plan.md                         # Full implementation plan
│   ├── architecture.md                 # How the agent is built (diagrams, learn/replay/heal)
│   ├── research.md                     # Research doc (all 8 questions, measured numbers)
│   ├── metrics.md / metrics.csv        # Three-way table, generated by jobagent/metrics/report.py
│   ├── demo-script.md                  # Shot list for the demo video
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
│   │   ├── combobox.py                 # Custom-dropdown driver: options, pick, read back
│   │   └── dom.py                      # Field identification + V2 read-back helpers
│   ├── apply.py                        # `python -m jobagent.apply <url>`: the one command
│   ├── baseline/
│   │   ├── agent_a.py                  # AI on every step (learning baseline)
│   │   └── agent_b.py                  # AI once per page (comparison baseline)
│   ├── metrics/
│   │   ├── manifest.py                 # One row per agent run → storage/runs/manifests.jsonl
│   │   └── report.py                   # Joins manifests + tokens → the three-way table (md + csv)
│   ├── replay/
│   │   ├── executor.py                 # Per-field replay loop + routing + healing
│   │   ├── runner.py                   # One replay pass, shared by `replay` and `apply`
│   │   ├── templates.py                # Free-text template filling (templates own these answers)
│   │   └── __main__.py                 # CLI runner (run a replay twice, check determinism)
│   ├── recorder/
│   │   ├── builder.py                  # Per-field playbook builder + selector success counters
│   │   ├── fingerprint.py              # Page fingerprint → ats_family
│   │   └── store.py                    # Playbook and saved-answer store (V5)
│   ├── matcher/
│   │   ├── matcher.py                  # Question matcher (V7)
│   │   ├── mapping.py                  # Value → dropdown option mapping
│   │   ├── profile_answers.py          # Dropdown answers from the profile, by code
│   │   ├── ask_option.py               # One bounded call for an unknown dropdown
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
│   ├── jobs.json / pick_jobs.py        # The frozen job set (5 real Greenhouse jobs + the mock) and its seeded picker
│   ├── scenario1_new_site.py … scenario3_something_new.py   # Learn once · free identical replay · something new
│   ├── scenario4_broken.py             # Broken-flow demo: learn → soft break → hard break → heal → replay
│   ├── scenario5_baselines.py          # The three agents on the frozen jobs → docs/metrics.md
│   ├── scenario6_transfer.py           # Transfer: one learned playbook on the other companies' forms → docs/transfer.md
│   ├── run_all.sh                      # Scenarios 1–5 in order
│   ├── measure_snapshot.py             # Snapshot vs full page, in tokens (no model call)
│   └── driver_common.py                # Shared checks and parsers for the drivers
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
│   ├── profile.json                    # Test fixture profile (made-up data)
│   └── resume.pdf                      # Test resume
├── tests/
│   ├── test_replay.py                  # Replay executor + determinism
│   ├── test_healing.py                 # Healing ladder + repair calls
│   ├── test_apply.py                   # The apply command (learn/replay/relearn, mock path)
│   ├── test_profile*.py                # Profile loading, fingerprint, privacy of local paths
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

### Learn Once (Baseline A, lower-level)

`python -m jobagent.apply` does this for you. Use the pieces below to run one step alone.

```bash
python -m jobagent.baseline.agent_a <url> \
  --record \
  --run-id my-run \
  --store-root storage/ \
  --model gpt-4o-mini
```

Fills the form, records every action, and saves a playbook under the detected `ats_family`. This is a paid run. Free-text answers that a profile template owns are never recorded.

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

### Baseline B (AI once per page)

```bash
python -m jobagent.baseline.agent_b <url> [--mock]
```

One metered call returns every action for the page as a JSON array. Each action goes through the same checks as Baseline A (V1, execution, V2 read-back, the shared success gate); a failed field gets one retry of the page call (V4). It exists to be compared with, not to be used.

### Metrics table

```bash
python -m jobagent.metrics.report --md docs/metrics.md --csv docs/metrics.csv
```

Each agent run appends a row to `storage/runs/manifests.jsonl`; the report joins it with `tokens.jsonl`. An agent with no rows is shown as "not run", never as zero. Set `JOBAGENT_RUNS_DIR` to keep a run's logs in their own folder.

### Demo Scenarios

See [Run a demo](#run-a-demo). `python demo/measure_snapshot.py` counts the form-scoped snapshot against the full page in tokens (no model call).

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
- `test_validation_ai_output.py`, `test_validation_verify.py`, `test_validation_retry.py` — V1–V8 rules
- `test_apply.py` — the one command: learn, replay, `--relearn`, mock path
- `test_matcher.py` — Question matching (rapidfuzz, profile facts)
- `test_replay.py` — Determinism, field routing, healing
- `test_healing.py` — Self-healing ladder

### Profile data

The profile is `~/.jobagent/profile.json` plus `resume.pdf` beside it (setup above). `apply`, `replay` and `agent_a` all accept `--profile PATH` to use another one. A relative `resume_path` is resolved against the profile's folder. A playbook replays only with the profile it was learned with: after changing any answer, or switching profiles, learn the form again (`apply --relearn`, a paid run). `test_data/` is the test fixture. Non-sensitive sections go to the model during a learn run; the `sensitive` section never does, and the full resume path is kept out of prompts.

```json
{
  "standard": {
    "full_name": "...",
    "email": "...",
    "phone": "...",
    "city": "Springfield",
    "region": "Illinois",
    "country": "United States",
    "resume_path": "..."
  },
  "facts": {
    "work_authorization": {
      "value": "Yes",
      "by_country": {"Canada": "No"},
      "accepted_wordings": ["are you authorized to work in the united states", "work authorization"]
    },
    "current_employer": {
      "value": "Your Company",
      "accepted_wordings": ["current company", "current employer", "most recent employer"]
    }
  },
  "history": {
    "previous_employers": []
  },
  "sensitive": {
    "gender": "...",
    "race": "...",
    "veteran_status": ["I am not a protected veteran", "No military service"],
    "consent_demographic_data": "...",
    "consent_privacy_policy": "..."
  },
  "templates": {
    "why_this_role": "I want to join {company} because ...",
    "why_this_company": "I admire {company} for ..."
  }
}
```

`sensitive.consent_demographic_data` is your own answer to the demographic-data consent box (`"Yes"` checks it; anything else leaves it unchecked). It has no default: set it yourself. If it is missing, the box stays empty and the run reports `ok: False`. The AI never answers it. `sensitive.consent_privacy_policy` works the same way for a candidate privacy-policy agreement (`"Yes"` picks the one "I agree" option). Other consent boxes (data retention, marketing) are not covered.

**Custom dropdowns** (Greenhouse's searchable lists) are filled by code from the profile whenever the profile answers them:
- `standard.country`, `standard.region` and `standard.city` answer "Country", "Which state or province do you reside in?" and the "Location (City)" search (it types the city and picks the one option that also names your region).
- A fact's `value` is for `standard.country` (United States if unset). A question naming another country uses `by_country`; without an entry for that country the field fails rather than reusing your US answer.
- `history.previous_employers` answers "Have you ever worked for <company>?": Yes only for a listed company. Without `history` that question fails.
- Any `sensitive` value may be a list of fallbacks: forms word the same answer differently ("No military service", "I have never served in the military"), and the first one that matches a live option is used. A decline ("Prefer not to say") also matches the form's own decline wording ("I don't wish to answer").
- A required, non-sensitive dropdown the profile does not answer (a preferred office, say) gets one AI call that sees only the question, the live options and your `standard`, `facts` and `history`. The reply must be one of the options, or the AI declines and the field fails by name. The pick is saved, so the next run is free. `python -m jobagent.replay --no-ask` turns this off. A sensitive question is never asked, and neither is one your profile should answer but has no value for: those fail by name.

`facts.current_employer` answers the "Current company / employer" question. If you leave it out, that field stays empty and the run reports `ok: False`; the model is never asked for it.

## Project Phases

See [`PHASES.md`](PHASES.md) for detailed timeline and exit-check results.

- **Phase 0** (done): Repo, tooling, PR workflow
- **Phase 1** (done): Foundation — meter, validation V1–V4+V8, browser + hard Submit block, Baseline A
- **Phase 2** (done): Learn and replay — recorder, playbook, question matcher, V5–V7, determinism proven
- **Phase 3** (done): Transfer and healing — self-healing ladder, broken-flow demo, profile in `~/.jobagent/`, the `apply` command, Dockerfile
- **Phase 3c** (done): consent setting, current-employer fact, both field names kept on a re-key, repair-call variance explained
- **Phase 4** (done except the demo video and your own-profile run): Baseline B, frozen job set, metrics table, scenario drivers, research doc

## Real Site Behavior

- **Fill only:** Every field except Submit is filled
- **Never submit:** Submit is never clicked on real domains (hard block in `browser/session.py`); `--mock` clicks it on localhost only
- **Success = required fields correct ∧ Submit found ∧ Submit not clicked**
- **No fake applications:** No real recruiter pipeline is polluted

For public job discovery, the agent uses public ATS boards APIs only:
- Greenhouse: `boards-api.greenhouse.io`
- Lever: `api.lever.co`

## Known Limitations

See [`docs/edge-cases.md`](docs/edge-cases.md) for detailed handling:

- **Custom react-select dropdowns** — filled from the profile, or by one bounded AI call for a non-sensitive question the profile does not hold; a required one left empty fails the run by name.
- **External scripts** (reCAPTCHA, etc.) — transient, may change field keys live
- **Resume upload** — transient DOM node on some forms; handled with bounded wait
- **Shadow DOM / iframes** — not currently supported

## Token Metering

Every LLM call is logged to `storage/runs/tokens.jsonl`:

```json
{
  "run_id": "...",
  "purpose": "step-decision|new-question|repair",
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
- **Architecture:** [`docs/architecture.md`](docs/architecture.md)
- **Research doc (measured numbers):** [`docs/research.md`](docs/research.md)
- **Metrics table (generated):** [`docs/metrics.md`](docs/metrics.md)
- **Demo script:** [`docs/demo-script.md`](docs/demo-script.md)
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

**Last updated:** December 6, 2026 | **Phase:** 4 (compare and package; video and own-profile run left to the owner)
