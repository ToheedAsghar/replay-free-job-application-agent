# Research doc — Learn-Once, Replay-Free Job-Application Agent

**Status:** skeleton written in Phase 2 (`docs/plan.md`). Structure and answers are in
place; every number that has not been measured yet is an explicit slot marked
**[measured in Phase 4]**. **No estimates anywhere.** Already-measured figures cite their
source (e.g. the Phase 1 exit check, `PHASES.md`). Q4 (self-healing) and Q7 (cost table)
are answered in Phase 4 — after Phase 3's heal work and the baseline runs.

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

Slots (the planned breakdown study):

- Form-scoped snapshot vs full-page context, same form, same decision: **[measured in Phase 4]**
- Prompt vs completion share per decision type (fill / answer / click): **[measured in Phase 4]**
- Retry/repair overhead as a fraction of a run: **[measured in Phase 4]**
- Baseline A vs Baseline B (AI once per page) vs learn-once replay, same job set: **[measured in Phase 4]**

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
(asserted in tests — `ReplayResult` equality is the assertion). Measured replay figures:
**[measured in Phase 4]** (the Phase 2 exit check supplies the first numbers).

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

## Q5 — Best path every time: how does the agent pick the best strategy every run?

No planner. Every playbook step keeps **success counts per selector strategy** — (type, selector)
pairs like `name`/`[name="email"]`, grouped by type — bumped when a recorded action
succeeds (record/build time; replay does not touch them). At build time strategies are
ranked by successes (stable ties → deterministic), so the **winning selector is promoted
to rank 1**. Replay walks that ranked list and takes the first strategy with
exactly one DOM match (ambiguous selectors fall through instead of erroring). The counters
themselves are the research answer: per-field, per-type evidence of what keeps working
across runs — a few lines of bookkeeping replaces path search. Status: implemented
(`jobagent/recorder/builder.py`); per-type counter distributions: **[measured in Phase 4]**.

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

---

*Q4 (self-healing: how a saved flow fixes itself without starting over) is answered in
Phase 4, after the Phase 3 heal work it describes. Q7 (tokens + dollars per application,
today vs our design) is the three-way cost table — **[measured in Phase 4]** from the
metered baseline and replay runs.*
