# Research doc — Learn-Once, Replay-Free Job-Application Agent

**Status:** complete for review (2026-12-06). Every figure is measured and cites its source:
`PHASES.md` (the per-phase logs) or `docs/metrics.md` (generated from the run files by
`jobagent/metrics/report.py`). Anything derived is labeled as arithmetic on those figures.
The rules V1–V8 are defined only in [`specs/validation.md`](../specs/validation.md). The measured runs
used a made-up profile on 5 real Greenhouse forms plus a local mock form, one run each: small samples,
so differences are shown, not tested.

## Q1 — Where do the tokens go in a typical run of a browser agent today?

In an AI-every-step browser agent, tokens go to four sinks:

1. **Page context per decision.** Every step re-sends a page representation; sending the
   full page DOM/text dwarfs sending a form-scoped snapshot (our snapshot keeps controls,
   labels, options and buttons — never nav/footer/marketing copy).
2. **Repeated decisions over the same form.** One LLM call per field per page, per attempt
   (V4 retries are additional calls), per repair.
3. **History re-sent across turns** in chat-style agents.
4. **Re-discovering the same form next time.** Without memory, run N+1 pays run N's whole
   cost again.

Measured so far (Baseline A = AI every step, `gpt-4o-mini`, Phase 1 exit check):

| Run | LLM calls | Tokens (prompt + completion) | Cost |
|---|---|---|---|
| Mock full-submit | 10 | 8,590 (8,364 + 226) | $0.001390 |
| Real Greenhouse fill-only | 11 | 15,514 (15,236 + 278) | $0.002452 |

The breakdown study (Phase 4, `PHASES.md`):

- **Form-scoped snapshot vs full page** (`demo/measure_snapshot.py`, tiktoken `o200k_base`, no model
  call): on the five real forms the snapshot is 693–1,113 tokens against 23,653–46,138 for the page
  HTML, **29.4× to 48.8× smaller (34.0× over all five: 4,590 vs 155,932 tokens)**. On the tiny mock form
  the two are the same size (349 vs 358, 1.03×), so the saving comes from real pages' navigation and
  marketing markup, not from forms themselves.
- **Prompt vs completion share:** the meter records the purpose of a call, not the kind of action, so a
  fill / answer / click split is not available and is not claimed. By purpose, over the comparison run:
  AI-every-step decisions are **98.4% prompt** (191,525 prompt vs 3,077 completion tokens in 152 calls),
  the once-per-page decisions **92.4% prompt** (14,749 vs 1,213 in 11 calls). The cost is the page and
  profile re-sent on every call, not the answers.
- **Retry/repair overhead:** in the broken-page demo one `repair` call is 2,342 of the run's 12,183
  tokens (**19.2%**) but $0.006837 of its $0.008370 (**81.7%**), because repair uses a larger model
  than the step decisions. V4 retries are metered as ordinary calls, so their share is not separable
  and is not claimed.
- **Three agents, same jobs** (`docs/metrics.md`, 6 jobs): AI every step 32,434 tokens/run; AI once per
  page 2,660; ours 33,191 averaged over learn and replay, **0 on a replay**. See Q7.

## Q2 — Learn once, replay free: how does the agent learn a task once and repeat it without AI?

**Learning (once).** A recorder turns every *verified* action (V1 validated, V2 read-back
confirmed) into a **per-field playbook step**: the field, the action, the intended value,
and a ranked list of **selector strategies** (role+label → name → css → xpath → text) with
per-strategy success counters — one count per (selector type, selector) pair, bumped at
record/build time (replay only reads the ranking). Playbooks are stored per **ATS family** in the gitignored
`storage/` directory, managed by `jobagent/recorder/store.py`.

**Repeating (free).** Replay is pure code (`jobagent/replay/`): route each field, resolve
the first unique recorded selector, execute, verify — **0 LLM calls**. Field kinds route
differently (costs from `docs/plan.md`'s Core-idea table):

| Field kind | Handling | Cost |
|---|---|---|
| Standard fields | Playbook replay + profile values | 0 tokens |
| Fact questions (work auth, sponsorship, …) | Matcher → profile fact (**Facts before AI**, `docs/plan.md`; safety V7) | 0 tokens |
| Sensitive categories (gender, race, veteran, …) | Fixed profile values only — **V6**, never asked of AI | 0 tokens |
| Known / paraphrased questions | Matcher → saved answer (fuzzy + synonyms) | 0 tokens |
| Common free-text | Code templates (company/role slots) — **templates, not AI answers** | 0 tokens |
| Truly new question | **One** metered call → V1-validated → V5-persisted → free forever after | ~1 call, then 0 |

Determinism: two replays of the same job produce **identical intent/value action logs**
(asserted in tests — `ReplayResult` equality is the assertion). Measured replay figures
(`PHASES.md`): the learned Affirm form replays with **0 meter rows, `ok` on both attempts, IDENTICAL
logs of 12 actions** (scenario 2); in the comparison run every replay (3 jobs) cost **0 tokens, 0 calls
and 3.2 s on average** (measured before the replay settle wait, which adds at least 0.5 s to a replay; tokens, calls and dollars are unaffected), against 36.2 s and 33,191 tokens for the learn leg. A new question costs exactly
one call: 426 tokens, $0.000075, then 0 on the re-run (scenario 3).

## Q3 — Similar enough: how does it decide a new task is close enough to reuse what it learned?

Two reuse gates, both conservative (a false "no" costs one AI call; a false "yes" submits
wrong answers):

1. **Form level — `ats_family` fingerprint** (`jobagent/recorder/fingerprint.py`): known ATS
   hosts map to their family (`*.greenhouse.io` → `greenhouse`); unknown hosts get host + a
   short DOM-signature hash. Same family → the same playbook is routed in; **per-field**
   matching means custom questions at company B never block reuse of standard fields.
2. **Question level — the matcher** (`jobagent/matcher/`): normalization (casefold,
   punctuation, synonym table: US ↔ United States, "right to work" ↔ "authorized to work",
   contractions) + rapidfuzz token-set + ratio + Jaccard, threshold **0.82** (tuned by tests;
   no embeddings — the suite passes without them). Below threshold = **no match** = new
   question, never a forced match.

Safety on top of similarity (specs/validation.md V7): **guard keywords** pin a question's
meaning (a question carrying sponsorship guards never resolves to work-authorization, even
when scores collide), **opposite pairs** (negation sides never match each other), and
**value → option mapping by meaning** — a "yes" can never select a sponsorship-required
option. Detection gaps fail honestly (return `None`) rather than guessing.

## Q4 — Self-healing: how does a saved flow fix itself without starting over?

A ladder of four rungs, the cheapest first, and only the last one spends a model call:

1. **Fallback selectors.** Each step keeps ranked strategies; if the first does not resolve to exactly
   one element, the next is tried.
2. **Fuzzy re-locate (free).** A step whose ids and names changed but whose label text did not is found
   again by its label and re-recorded.
3. **One repair call.** Learned steps still unmatched are sent, with the page snapshot, their old
   selectors and nothing else, to a single metered call that maps each step to a page field. Every
   answer is checked by code before use: the target must be on the page, unique and compatible with the
   action, and must not be a sensitive field (V6); the step's value always comes from the playbook, never
   from the model.
4. **Patch and move on.** A verified repair re-keys the step (the old name is kept as an alias, so a
   form that still uses it replays from the same playbook) and the playbook is saved (V5: only after
   the locator check and the read-back passed). The next runs are free.

Measured (`demo/scenario4_broken.py`, a saved copy of a real form that **we broke ourselves** on
purpose, as the demo's disclosure says: a soft break renames ids and names, a hard break also suffixes the
labels). Soft break: **0 meter rows**, healed by rung 2. Hard break: **exactly 1 `repair` row**
(2,342 tokens, $0.006837), 0 new-question rows, the playbook re-keyed (`First Name` → `First Name (v2)`,
`Attach` → `Attach (v2)`). The two replays after it: **0 rows each, IDENTICAL action logs of 12
actions**. Three consecutive paid runs gave the same result, and a 2-call repeat seen once earlier did not
recur; its mechanism (an incomplete repair reply leaves a step unhealed, so every later attempt asks again)
is documented in `docs/edge-cases.md` #18.

Honest limits: the repair reply is sampled, so a repeat cannot be ruled out by three runs; a learned
upload that repair cannot place fails the run instead of passing silently (`docs/edge-cases.md` #12);
custom dropdowns are not healed because they are not driven at all (#1).

## Q5 — Best path every time: how does the agent pick the best strategy every run?

No planner. Every playbook step keeps **success counts per selector strategy** — (type, selector)
pairs like `name`/`[name="email"]`, grouped by type — bumped when a recorded action
succeeds (record/build time; replay does not touch them). At build time strategies are
ranked by successes (stable ties → deterministic), so the **winning selector is promoted
to rank 1**. Replay walks that ranked list and takes the first strategy with
exactly one DOM match (ambiguous selectors fall through instead of erroring). The counters
themselves are the research answer: per-field, per-type evidence of what keeps working
across runs — a few lines of bookkeeping replaces path search. Status: implemented
(`jobagent/recorder/builder.py`). Measured on the playbooks the comparison run saved (Affirm,
Robinhood, the mock form: 20 steps): every step carries a role+label candidate (20 of 20), most carry
css (19) and xpath (19), and fewer a name (7). The rank-1 strategy is css for 19 steps and name for 1.
That is the evidence of one learn run each; the counters only separate strategies after repeated
successes, so the distribution is a baseline, not a finding about which type is best.

## Q6 — What exists today: what tools and research already exist? What should we reuse, and what should we build?

Survey by role (full citations in Phase 4):

| Work | Role in our design |
|---|---|
| **Playwright** | **Reuse — substrate.** Browser control, locators, headless runs; we add nothing at this layer. |
| **Stagehand, Agent-E** | **Borrow — snapshot ideas.** Compact structured page representations for LLM decisions; our form-scoped a11y snapshot is this idea, cost-optimized. |
| **browser-use, Skyvern, computer-use** | **Cite — the AI-every-time paradigm.** Every run pays for every decision; fine for exploration, wrong shape for repeat applications. We beat it on repeat cost and determinism. |
| **UiPath record-replay; OPAL / form-taxonomy work; WebLists / TESSARA** | **Closest prior work — cite.** Record-replay and form/element taxonomies are the right instincts. |

**The gap we fill:** per-field playbooks + **zero-LLM replay** + transfer across a family +
a self-healing ladder + **honest token accounting** (every call metered, baselines included).
Prior record-replay is brittle to change and silent about LLM cost; AI-every-time tools
never amortize. We combine: record once, replay free, measure everything, fail honestly.

## Q7 — Tokens and dollars per application: today versus our design

One full run (`demo/scenario5_baselines.py`, 2026-12-06, $0.064806 in total): the same 5 real Greenhouse
jobs plus the mock form, the same made-up profile, the same shared success gate, real sites fill-only.
The table is generated by `jobagent/metrics/report.py` from the run files (`docs/metrics.md`); a "run" is
one job, with learn and replay summed.

| | AI every step | AI once per page | Ours (learn once) |
|---|---|---|---|
| tokens / run | 32,434 | 2,660 | 33,191 |
| $ / run | 0.005096 | 0.000490 | 0.005215 |
| jobs passing the gate | 3 of 6 | 4 of 6 | 3 of 6 |
| time / run | 34.4 s | 15.3 s | 37.8 s |
| LLM calls / run | 25.3 | 1.8 | 25.8 |
| **a replay of a learned job** | n/a | n/a | **0 tokens, $0, 0 calls, 3.2 s** |

What it shows, and what it does not:

- **The replay time (3.2 s) predates the replay settle wait** (PR #39: a quiet-network wait, capped at 5 s, plus a 500 ms
  hold), so a replay now takes at least 0.5 s longer; it was not re-measured.
- **Ours is not cheaper on a job's first run, by construction:** the learn leg is Baseline A recording a
  playbook (affirm: 12,466 vs 12,368 tokens). The claim is the last row: a replay costs nothing.
- **Baseline B was the cheapest per run in this sample** (about 12× fewer tokens than A) and passed
  more jobs (4 of 6), including two where A and our learn leg looped for 60 calls (figma and reddit, 75,398
  and 78,458 tokens for A) without finishing. Cloudflare failed all three. B's affirm failure did not
  repeat on a rerun; it hit the known Greenhouse upload re-render race, so its score is run-to-run noise.
- **Break-even, as arithmetic on the measured means (not a measurement):** ours' learn leg is 33,191
  tokens and a replay is 0, against 32,434 for A on every run and 2,660 for B. So ours is cheaper than A
  from the second run of the same form, and cheaper than B after about 33,191 / 2,660 ≈ 12.5 runs of the
  same form. That only holds for forms whose learn leg passes (3 of 6 here), and for the same questions:
  another company's form with the same family fingerprint is a transfer (new questions, paid), not a
  replay.
- **Not measured:** runs on a real user profile (Checkpoint F is still open), more than one replay per
  form on the real sites beyond scenario 2, and determinism inside the table (measured separately by
  scenario 2: IDENTICAL).

## Q8 — Roadmap: week 1, month 1, month 3

- **Week 1 (this project's Phase 2–3):** learn-once replay proven on real Greenhouse;
  question matcher with V7 safety; self-healing ladder (fallback selectors → fuzzy
  re-locate → one repair call → playbook patched → free); metrics table vs Baseline A/B.
- **Month 1:** more ATS families (Lever next — fingerprint already routes it); transfer
  validation at scale (playbook reuse rate, matcher precision/recall measured); repair
  quality loop; compliance guardrails (fill-only on real forms, sensitive-field policy V6)
  hardened; token/cost dashboard from the meter JSONL.
- **Month 3:** productize — job-discovery from boards APIs, batch runs with per-run token
  caps (V8), human-in-the-loop checkpoints for submissions, structured storage for review,
  and a maintained question bank; extend the research with the Phase-4 measured tables.
