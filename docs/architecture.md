# Architecture

How the Learn-Once, Replay-Free job-application agent is built. For setup and commands see the [README](../README.md); for the rules the code enforces see [`specs/validation.md`](../specs/validation.md).

## 1. Idea in one paragraph

An AI agent fills a form **once** per ATS family (Greenhouse, Lever, or an unknown host) while a recorder captures every action that passed verification. That recording is a **playbook**. Every later run is **pure code**: it replays the playbook field by field, answers questions from the user's profile, saved answers or templates, and spends an AI call only for a question it has truly never seen. If the page changed, a three-rung healing ladder repairs the playbook (two rungs free, one a single metered call). The agent **never clicks Submit on a real domain**.

## 2. High-level architecture

Where everything goes, from the command to the job site. Modules, validation rules and loops are covered in later sections.

```mermaid
flowchart LR
    User([User]) -->|"jobagent.apply url"| Apply["<b>apply.py</b><br/>orchestrator<br/>picks learn or replay"]
    Profile[("Profile<br/>~/.jobagent")] --> Apply

    Apply -->|"new ATS family<br/>or --relearn"| Learn["<b>Learn</b><br/>AI fills the form<br/>paid, once per family"]
    Apply -->|"known family"| Replay["<b>Replay</b><br/>code fills the form<br/>free, deterministic"]

    Learn -->|"saves"| Playbook[("Playbook<br/>store")]
    Playbook -->|"loads"| Replay

    Learn <--> Browser["<b>Browser</b><br/>Playwright<br/>Submit blocked"]
    Replay <--> Browser
    Browser <--> Site{{"Job site"}}

    Learn --> LLM["<b>LLM client</b><br/>OpenAI, every call metered"]
    Replay -.->|"only a new question<br/>or a hard page break"| LLM

    Learn --> Validation["<b>Validation</b><br/>checks AI output<br/>and every fill"]
    Replay --> Validation
```

How to read it:
- **Solid arrows** are the normal path. **The dotted arrow** is the rare paid branch in replay.
- Learn runs once per ATS family. Every later run goes through Replay and costs nothing unless it meets a question it has never seen.
- Nothing is ever submitted on a real site: the Browser box blocks it.

## 3. Components

| Layer | Module | Responsibility |
|---|---|---|
| Orchestration | [`apply.py`](../jobagent/apply.py) | The single entry point. Fingerprints the page, derives role and company for templates, picks learn or replay, runs the final success gate, writes manifest rows. A failed replay stops the run; it never relearns on its own. |
| Browser | [`browser/session.py`](../jobagent/browser/session.py) | Playwright wrapper. Blocks any Submit-like click unless `allow_submit` is set (localhost `--mock` only). Rejects navigation off the expected domain. |
| | [`browser/snapshot.py`](../jobagent/browser/snapshot.py), [`dom.py`](../jobagent/browser/dom.py) | A compact, form-scoped accessibility snapshot (far fewer tokens than the page), field identification, and the read-back helpers used by V2. |
| Learn | [`baseline/agent_a.py`](../jobagent/baseline/agent_a.py) | "AI on every step" agent. Sensitive fields are filled by code; the model sees only the non-sensitive snapshot and returns one JSON action at a time. Doubles as the learning phase and as comparison baseline A. |
| Record | [`recorder/builder.py`](../jobagent/recorder/builder.py) | Turns each verified action into a playbook step with a ranked selector bundle and per-selector success counters. |
| | [`recorder/fingerprint.py`](../jobagent/recorder/fingerprint.py) | Page to `ats_family`: known hosts map to `greenhouse` / `lever`; other hosts become `host:<hash of DOM signature>`. |
| | [`recorder/store.py`](../jobagent/recorder/store.py) | Reads and writes playbooks and saved answers. Refuses anything not validated (V5). |
| Replay | [`replay/runner.py`](../jobagent/replay/runner.py) | Builds the executor with a matcher, templates, a repair callable and a `RunGuard`. |
| | [`replay/executor.py`](../jobagent/replay/executor.py) | The core loop (section 5). Per-field routing, healing, final read-back. Constructs no API client itself, so a run is zero-token unless a caller injects `ask` or `repair`. |
| | [`replay/templates.py`](../jobagent/replay/templates.py) | "Why this role / company" answers from profile templates with `{company}` and `{role}` slots. Labeled as templates, never as AI. |
| Matching | [`matcher/matcher.py`](../jobagent/matcher/matcher.py), [`normalize.py`](../jobagent/matcher/normalize.py) | Maps a page question to a profile fact, saved answer, sensitive key or template. Threshold 0.82, guard keywords, opposite-pair rejection (V7). No embeddings. |
| | [`matcher/resolver.py`](../jobagent/matcher/resolver.py) | Ordering rule: sensitive, then matcher, then at most one metered AI call. |
| | [`matcher/mapping.py`](../jobagent/matcher/mapping.py) | Maps a value onto a real dropdown or radio option. |
| Healing | [`healing/repair.py`](../jobagent/healing/repair.py) | Rung (c): one metered call that proposes replacement locators, validated before use. |
| Validation | [`validation/`](../jobagent/validation) | V1 AI-output check, V2 read-back, V3 page-end gate, V4 one-retry ladder, V8 run limits and domain check. V5 to V7 live in the store, resolver and matcher. |
| LLM | [`llm/client.py`](../jobagent/llm/client.py), [`meter.py`](../jobagent/llm/meter.py) | Every call goes through one client and is metered to `tokens.jsonl` with its purpose, model, tokens, cost and latency. |
| Evaluation | [`baseline/agent_b.py`](../jobagent/baseline/agent_b.py), [`metrics/`](../jobagent/metrics) | Baseline B (one AI call per page) and the report that joins manifests with token rows into the three-way comparison table. |
| Test fixtures | [`mock_ats/`](../mock_ats), [`broken_page/`](../broken_page), [`demo/`](../demo) | A local Greenhouse-like form that accepts Submit, soft and hard page breaks, and the five scenario drivers. |

## 4. End-to-end flow of `apply`

```mermaid
flowchart TD
    A([apply url]) --> B["Open page, fingerprint it<br/>to get ats_family<br/>read role and company"]
    B --> C{"Playbook for this<br/>family, and no --relearn?"}
    C -->|no| D["Print expected learn cost"]
    D --> E["LEARN: Baseline A fills the form<br/>with AI, recorder captures steps<br/>(fill-only, Submit blocked)"]
    E --> F{"Learn gate ok?"}
    F -->|no| X1(["Exit 1: playbook not saved,<br/>a working playbook is never overwritten"])
    F -->|yes| G["V5: save playbook"]
    G --> H
    C -->|yes| H["REPLAY: ReplayExecutor<br/>fills the form from the playbook"]
    H --> I{"Replay ok?"}
    I -->|no| X2(["Exit 1: report failed fields,<br/>never relearn automatically"])
    I -->|yes| J{"--mock on localhost?"}
    J -->|no| K["Find Submit, do NOT click it"]
    J -->|yes| L["Click Submit, require<br/>the mock's received signal"]
    K --> M["Success gate:<br/>required fields correct<br/>AND Submit found<br/>AND Submit not clicked (real site)"]
    L --> M
    M --> N(["Exit 0, print LLM calls, tokens, cost"])
```

## 5. Replay: how each field is routed

The executor makes up to four passes. Cheap and deterministic paths always run before paid ones.

```mermaid
flowchart TD
    S([Replay start]) --> P1["Pass 1: playbook steps<br/>match each step to a page field<br/>fill + V2 read-back"]
    P1 --> Q{"Strategy resolves<br/>to the matched element?"}
    Q -->|yes| FILL["Fill with profile value"]
    Q -->|"no: rung a failed"| RB["Rung b: re-locate by label / aria<br/>rapidfuzz &gt;= 0.82 (free)"]
    RB -->|found| FILL
    RB -->|not found| LF["Mark for rung c"]

    FILL --> P2
    LF --> P2

    P2["Pass 2: remaining required fields<br/>(no AI allowed)"] --> T{"Free-text that<br/>a template owns?"}
    T -->|yes| TF["Fill from template<br/>(declines if role/company unknown)"]
    T -->|no| R["Resolver"]
    R --> R1{"Sensitive question?<br/>V6"}
    R1 -->|yes| R1a["Fixed profile value, or leave unfilled.<br/>Never AI"]
    R1 -->|no| R2{"Matcher hit?<br/>fact / saved / canonical"}
    R2 -->|yes| R2a["Profile fact or saved answer<br/>mapped to a real option (V7)"]
    R2 -->|no| PEND["Pending for ask pass"]

    TF --> P3
    R1a --> P3
    R2a --> P3
    PEND --> P3

    P3["Pass 3: rung c<br/>ONE repair call if a step broke<br/>or a field drifted"] --> P4
    P4["Pass 4: ask pass<br/>only fields with no playbook candidate<br/>one new-question call, V1 + V4 + V5"] --> FIN
    FIN["Final read-back after a short hold<br/>re-fill once if the page wiped a field"] --> RES([ReplayResult: actions, failed, unfilled])
```

The ordering is deliberate: a renamed field is **repaired and re-keyed** (pass 3) before the ask pass, so it is never re-asked as a new question.

### Where answers come from

| Field kind | Source | Tokens |
|---|---|---|
| Standard field (name, email, phone, resume, city) | Playbook selector plus profile value | 0 |
| Fact question (work authorization, sponsorship, relocation, current employer) | Profile fact via the matcher. A fact-only question with no profile value fails honestly and spends nothing | 0 |
| Sensitive question (gender, race, disability, salary, demographic consent) | Fixed `sensitive` profile value (V6) | 0 |
| Known custom question or paraphrase | Saved answer, matched at 0.82 or above | 0 |
| "Why this role / company" | Code template with company and role slots | 0 |
| Truly new question | One `gpt-4o-mini` call, then saved after validation | one call, then 0 |

## 6. Self-healing ladder

```mermaid
flowchart LR
    A["Recorded selector bundle<br/>(ranked, with success counts)"] -->|miss| B["Rung a<br/>fallback selectors<br/>already on the step"]
    B -->|miss| C["Rung b<br/>deterministic re-locate:<br/>entry selector, label / aria text,<br/>rapidfuzz &gt;= 0.82"]
    C -->|miss| D["Rung c<br/>one metered repair call<br/>(gpt-4o)"]
    D --> E{"Replacement locates a<br/>unique element, passes V6,<br/>sibling guard, then V2?"}
    E -->|yes| F["Patch playbook (V5)<br/>next run is free again"]
    E -->|no| G["Field reported as failed<br/>never skipped silently"]
```

A soft break (IDs renamed) heals free at rung b. A hard break (IDs and labels changed) costs one repair call and patches the playbook permanently.

## 7. Validation as a cross-cutting layer

The agent treats every AI output as untrusted input. Rules are defined once in [`specs/validation.md`](../specs/validation.md).

```mermaid
flowchart LR
    AI["AI output"] --> V1["V1<br/>JSON parse, action vocabulary,<br/>field exists, real option,<br/>upload path allow-list"]
    V1 -->|invalid| V4["V4<br/>one retry with the<br/>concrete error as feedback"]
    V4 -->|still invalid| FF["Fail that field only"]
    V1 -->|valid| ACT["Execute action"]
    V4 -->|valid| ACT
    ACT --> V2["V2<br/>read back the field,<br/>compare with intent"]
    V2 -->|mismatch| FF
    V2 -->|match| V5["V5<br/>persist only validated<br/>playbook steps and answers"]
    V2 --> V3["V3<br/>page-end gate:<br/>continue / advanced / complete / unknown"]

    V6["V6<br/>sensitive fields:<br/>code only, never sent to AI"] -.-> ACT
    V7["V7<br/>matcher threshold, guard words,<br/>opposite pairs"] -.-> ACT
    V8["V8<br/>token and dollar caps, actions per page,<br/>expected domain"] -.-> AI
```

| Rule | Where enforced |
|---|---|
| V1 AI output | [`validation/ai_output.py`](../jobagent/validation/ai_output.py) |
| V2 read-back, V3 page gate, success gate | [`validation/verify.py`](../jobagent/validation/verify.py) |
| V4 one retry, V8 limits and domain | [`validation/retry.py`](../jobagent/validation/retry.py) |
| V5 save only validated | [`recorder/store.py`](../jobagent/recorder/store.py) |
| V6 sensitive | [`matcher/resolver.py`](../jobagent/matcher/resolver.py), `baseline/agent_a.py`, `replay/executor.py` |
| V7 matcher safety | [`matcher/matcher.py`](../jobagent/matcher/matcher.py) |

## 8. Data and storage

| Path | Contents | Notes |
|---|---|---|
| `~/.jobagent/profile.json`, `resume.pdf` | The user's answers in four sections: `standard`, `facts` (value plus accepted wordings), `sensitive`, `templates` | Outside the repo. The `sensitive` section and the local resume path never reach a prompt. |
| `storage/playbooks/<family>.json` | Steps: field, action, value, ranked selector strategies with success counts, aliases | Stamped with a profile fingerprint. A playbook replays only with the profile it was learned with. |
| `storage/memory/answers-<profile>.json` | Validated AI answers to new questions | One file per profile, so one person's answers are never another's. |
| `storage/runs/tokens.jsonl` | One row per LLM call: purpose (`step-decision`, `new-question`, `repair`), model, tokens, cost, latency | Source of the token counter and the metrics table. |
| `storage/runs/manifests.jsonl` | One row per agent run: agent, leg, job, ok, failed checks, wall time | Joined with tokens by `metrics/report.py`. |

`storage/` is gitignored; set `JOBAGENT_RUNS_DIR` to keep a run's logs in their own folder.

## 9. Safety boundaries

| Boundary | Mechanism |
|---|---|
| Never submit on a real site | `BrowserSession` raises `SubmitBlockedError` on any Submit-like click unless `allow_submit`, which only `--mock` on localhost can set. |
| Stay on the target domain | `expected_domain` checked on navigation (V8). |
| AI never sees sensitive data | The `sensitive` profile section is excluded from prompts (`llm_profile`); local file paths are scrubbed (`hide_local_paths`). |
| AI never invents facts | Facts come from profile values. The model may at most classify a question to a fact key, validated against the profile's keys. |
| Bounded spend | `RunGuard` caps tokens, dollars and actions per page on every AI entry point. |
| No silent relearning | A failed replay reports and stops; only `--relearn` pays for a new learn run. |

## 10. Key design decisions

1. **Per-field playbook, not per-form.** Only the ATS family has to match. Different custom questions at each company do not block reuse of standard fields.
2. **Deterministic first, AI last.** Order is: playbook, template, profile fact, saved answer, healing rungs a and b, then a single AI call. The paid paths are the narrowest.
3. **Facts and sensitive answers are never AI.** A wrong first AI answer would be saved and repeated forever, so those values come only from the profile.
4. **Repair before ask.** A renamed learned field is re-keyed by rung c rather than re-asked as a new question, which keeps the playbook patched and the meter honest.
5. **Learn and replay share one browser and validation stack.** The learn run is the same code as comparison baseline A, which keeps the three-way cost comparison fair.
6. **Measured numbers only.** Every call is metered; the metrics table is generated from run files, never edited by hand.

## 11. Known limits

Custom react-select dropdowns are skipped, shadow DOM and iframes are unsupported, and a transient resume-upload node needs a bounded wait. Details are in [`edge-cases.md`](edge-cases.md).
