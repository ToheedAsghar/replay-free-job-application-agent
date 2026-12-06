# Edge cases

Starting list from `docs/plan.md` (Phases intro). **Keep this file current as we go** — every
entry marked **handled** / **tested** / **known limitation**, with a one-line pointer to the test
or mechanism. Nothing is marked handled or tested without a real pointer; gaps stay honest.

**Status legend**

- **handled** — mechanism implemented in `jobagent/` (may not yet have a dedicated test)
- **tested** — covered by a passing test in `tests/` (test named below)
- **known limitation** — not covered yet; an honest gap, not an aspiration

Table qualifier **(unit guard)** — covered by unit tests of the V2/V4 validation primitives; the
end-to-end procedure belongs to a later task (entries 3 and 10 say which).

Last updated: 2026-12-06 (after Task 21 — re-key keeps both names; earlier: Task 20 — current employer fact; earlier: Task 19 — consent setting; earlier: Task 16 — free text owned by a template; earlier: Task 13, the broken-page break surface; Phase 1 exit check was 2026-12-02).

## Status at a glance

| # | Edge case | Status |
|---|-----------|--------|
| 1 | Custom dropdowns | filled, replayed and asked once when unknown, tested (Tasks 32–37); real-model run: Checkpoint J |
| 2 | Searchable dropdowns | tested (Tasks 34–35) |
| 3 | Resume upload + auto-fill overwrite | tested |
| 4 | Iframes | known limitation |
| 5 | Shadow DOM | known limitation |
| 6 | Conditional fields | known limitation |
| 7 | Captcha | known limitation |
| 8 | Apply opening a new tab | known limitation |
| 9 | Selector matching two elements | known limitation |
| 10 | Healed target being the wrong field | tested (unit guard) |
| 11 | Broken-page surface + external-script drift | tested |
| 12 | Duplicate-label uploads (resume vs cover letter) | tested |
| 13 | Consent checkbox answered by the AI | tested |
| 14 | Drifted optional sensitive fields not refilled | known limitation |
| 15 | Company-specific free text learned on another company | tested |
| 16 | "Current company" question with no profile value | tested |
| 17 | A repair re-keys a field and breaks the other forms of the family | tested |
| 18 | A repair reply that misses a step makes later replays pay again | mechanism measured, no repeat in 3 runs |

## Entries

### 1. Custom dropdowns — known limitation

Greenhouse-style non-native listboxes are not driven yet. Pointer: Phase 2 delivers value →
option mapping **by meaning** with guard words (`docs/plan.md`, "Value → option mapping";
rules land in `specs/validation.md` V5–V7); snapshot records native `<select>` options only
(`jobagent/browser/snapshot.py`). Live evidence from the Phase 1 exit check: **11** custom-dropdown
fields on a real Reddit Greenhouse form (work-auth, sponsorship, location, all EEO questions)
were skipped and logged, never offered to the LLM, and never failed the gate —
the old skip test was replaced in Task 32 (below); native `<select role="combobox">` stays drivable
(`::test_native_select_with_combobox_role_is_drivable`).

**Phase 5 (2026-12-07):** the skip hid failures — a user run on Affirm 8017286003 skipped 6 *required*
dropdowns and still passed both gates (`PHASES.md`, Phase 5). Tasks 32–37 make a required dropdown that
is not filled fail the gate by name, then fill dropdowns by code from the profile and record/replay them
(`tasks/plan.md`, Phase 5). This entry's status changes as those tasks land.
**Task 32 (done):** a visible custom dropdown now stays in the field index (`kind="combobox"`); a required
one left empty fails the shared gate in Baseline A, Baseline B and replay, named as `field:<label>` after
`required_fields_correct`. It is still never offered to the model. A combobox the user cannot see (the
phone widget's country search on Greenhouse) is marked `hidden` by the snapshot and ignored. Tests:
`tests/test_baseline_a.py::test_baseline_a_required_custom_dropdown_left_empty_fails_the_gate_by_name`,
`::test_baseline_a_optional_and_hidden_comboboxes_do_not_fail_the_gate`,
`tests/test_baseline_b.py::test_b_required_custom_dropdown_left_empty_fails_the_gate_by_name`,
`tests/test_replay.py::test_replay_required_custom_dropdown_left_empty_is_reported_unfilled`.
Consequence: the broken-page copy (`broken_page/`, the real Robinhood form behind `demo/scenario4_broken.py`)
has 12 required custom dropdowns, so its learn leg now fails the gate until Tasks 34–37 fill them. Three
of them (preferred office, relationships with employees, government officials) are questions the profile
does not hold: they need Task 37's one bounded call or they fail by name. Its parity test keeps the
2026-12-05 capture's scope (no dropdowns) and checks that the required dropdowns now reach the index.
**Task 34 (done):** `jobagent/browser/combobox.py` drives a react-select dropdown: it opens the box, reads
the options from that dropdown's own listbox (the phone widget's `role=option` list is never mixed in),
clicks the option with the exact text (an option not in the live list is refused before any click, V1),
and reads back the option the reopened list marks `aria-selected` (Country shows only `+1`). `read_field`
uses it, so V2 and the final read-back cover dropdowns in every agent. Fixture: mock `/dropdowns`
(`mock_ats/dropdowns.py`, the six Affirm questions renamed to Acme), tests `tests/test_combobox.py`.
**Checked on the real Affirm form (2026-12-07, free, fill-only, no model call):** all 6 dropdowns picked and
read back correctly in 4.5 s.
**Task 35 (done):** dropdowns are filled from the profile by code in Baseline A and B (0 model calls, never
shown to the model, not even in "already filled"): `jobagent/matcher/profile_answers.py` answers the
question (V6 sensitive values, "worked here before" from `history.previous_employers`, country / state /
city when the question is about where the applicant lives, facts through the V7 matcher with a per-country
`by_country`), `choose_option` maps the answer to one live option by meaning (no ties). A required dropdown
the profile cannot answer is left empty and named by the gate. On the five real forms: 32 of 38 required
dropdowns filled, 0 calls (`PHASES.md`, Task 35). Tests: `tests/test_profile_answers.py`,
`tests/test_dropdown_fill.py`, `tests/test_matcher.py` (mapping rules).
**Task 36 (done):** a learn run records each verified dropdown pick as a `select_option` step; replay drives
it with the same driver at 0 calls, and a dropdown with no recorded step is answered from the profile in the
deterministic pass (source `profile`). The final hold re-reads dropdowns like any field and re-picks one the
page cleared through the same path; no test makes a page clear a dropdown, so that branch is untested. On
the real Affirm form: 6 of 6 replayed, IDENTICAL twice, 0 calls (`PHASES.md`). Tests:
`tests/test_dropdown_fill.py::test_replay_fills_learned_dropdowns_with_zero_calls_and_the_same_actions`,
`::test_replay_fills_a_dropdown_with_no_recorded_step_from_the_profile`.
**Lazy lists (Checkpoint J, 2026-12-07):** the real Affirm Country list is loaded by its first open, and
the open menu never shows it (0 options however long it stays open; 244 on the next open). The driver now
closes an empty first open and opens it once more before typing a query or giving up. Test:
`tests/test_combobox.py::test_a_list_loaded_by_its_first_open_is_read_on_that_first_call` (fixture Country
behaves the same way). Cost: an async search list now waits up to 2 s longer before its query is typed.
**Task 37 (done, not yet run against a real model):** a required, non-sensitive dropdown the profile does
not answer (or answers with no single matching option, like Cloudflare's sentence-style relocation options)
gets one bounded call (`jobagent/matcher/ask_option.py`). The call sees the question, the live options and
the profile's `standard` (no resume path), `facts` and `history`; never `sensitive`. The reply must be one
exact live option or `null` (abstain), checked by V1, with one V4 retry. More than 40 options: no call,
failed by name. An abstention leaves the field empty and the gate names it. Learn records the pick as a
playbook step after its read-back; replay saves it in the answer store after its read-back (V5), so the next
replay uses it at 0 calls (source `saved`). A sensitive question, or one the profile should answer but holds
no value for (a country `by_country` does not cover), is never asked. `replay --no-ask` turns the call off.
Risk: Robinhood's legal attestations (law degree, state bar, government officials) are now asked, and the
model may abstain or pick an option the applicant would not; the pick is shown in the run output. Tests:
`tests/test_ask_option.py`, `tests/test_dropdown_fill.py::test_replay_asks_once_for_an_unknown_dropdown_then_reuses_the_saved_answer`,
`::test_replay_reports_an_unknown_dropdown_unfilled_when_the_model_abstains`,
`::test_replay_never_asks_about_a_sensitive_dropdown`.

### 2. Searchable dropdowns — known limitation

Type-to-filter comboboxes need input + wait-for-filter + option pick — not implemented.
Pointer: same Phase 2 matcher/mapping work as entry 1; no test yet.

**Task 34 (done):** the driver types a query when a list is empty until searched, and when the wanted
option is not listed yet. Checked on the real Figma form (2026-12-07, free): "Location (City)" lists nothing
until typed; "Springfield" lists 8 towns, and a pick reads back. Choosing *which* town is Task 35.

### 3. Resume upload + auto-fill overwrite — tested

Uploads can trigger page auto-fill that overwrites earlier values; V2 read-back after every
action detects the overwrite and feeds V4's one-retry ladder. Pointer:
`tests/test_validation_verify.py::test_v2_upload_readback_filename_present`,
`::test_v2_upload_readback_handles_fakepath_and_widget_labels` (fakepath + widget-label forms);
overwrite failure mode stated in `specs/validation.md` V2. End-to-end:
`tests/test_baseline_a.py::test_baseline_a_recovers_from_autofill_overwrite_before_submit`
(clobber injected mid-run → caught → re-filled → submit only after a clean verify).
**Live evidence (Phase 1 exit check):** on the real Reddit form a re-render wiped two filled
fields; the pre-submit full read-back caught both, re-filled them (one by code, one by the
LLM), and the run ended fill-only with the gate passing — log in `PHASES.md`. Observed quirk:
the file input unmounts after selection (read-back falls back to the filename chip) and its
node was transient on early attempts — V4's re-ask recovered it in the passing run (bounded
10s timeout; cause not isolated, revisit in Phase 2).

### 4. Iframes — known limitation

Snapshot JS runs in the top document only — fields inside an iframe are invisible to it.
Pointer: no frame handling in `jobagent/browser/session.py` or `snapshot.py`. Scoped honest:
Greenhouse/Lever application forms are top-level documents (`docs/plan.md`, risk table); if an
iframe field is ever required, V3's required-count will not see it and the run reports the gap.

### 5. Shadow DOM — known limitation

Snapshot JS does not pierce shadow roots; fields inside shadow DOM are invisible to it.
Pointer: `jobagent/browser/snapshot.py` uses plain `document.querySelectorAll` — no test.

### 6. Conditional fields — known limitation

Fields that appear only after answering a question are not specially handled yet. Mitigation
planned: take a fresh snapshot every step (the agent loop — Task 6 / Phase 2 replay), so newly
revealed fields enter the next snapshot; V3 then recounts remaining required fields from it
(`tests/test_validation_verify.py::test_v3_continue_while_required_fields_remain`). No
dedicated conditional-reveal test yet.

### 7. Captcha — known limitation

Never solved, never attempted — out of scope and a hard non-goal. If one blocks a real form,
the run stops for a human (exit check is user-present, `tasks/plan.md` Checkpoint C). No
automated detection test yet.

### 8. Apply opening a new tab — known limitation

`BrowserSession` tracks a single page; popups/new tabs are not adopted or checked.
Pointer: `jobagent/browser/session.py` (`self._page` only — no `expect_page`/popup handler);
the V8 domain check runs against that one page, so an off-domain tab would go unnoticed. No
test.

### 9. Selector matching two elements — known limitation

Current behavior is deterministic but not correct-by-construction: `click()` takes
`.first` (`jobagent/browser/session.py`), so a selector matching two elements clicks the first.
Mitigation: wrong-target **fills** are caught by V2 read-back
(`tests/test_validation_verify.py::test_v2_text_readback_mismatch_fails`); Phase 2's ranked
selector bundles (role+label → name → css → xpath → text, `docs/plan.md`) are the real fix. No
dedicated two-match test yet.

### 10. Healed target being the wrong field — tested

If a (Phase 2) healed selector points at the wrong field, the value lands in the wrong place —
the guard that catches it is **V2 read-back** (`verify_readback`): it fails on any
intended-vs-actual mismatch, whichever mechanism chose the selector, so a wrong heal can never
silently pass. Pointer: `tests/test_validation_verify.py::test_v2_text_readback_mismatch_fails`.
Related but **separate**: **V4** is the one-retry ladder for *AI-driven* failures (Phase 1) — a
read-back mismatch attributable to an AI response/action gets exactly one retry with error
feedback, then field-fail
(`tests/test_validation_retry.py::test_v4_exactly_one_retry_carries_the_error_feedback`,
`::test_v4_field_fail_after_the_single_retry`). The Phase 2 self-healing ladder is its own
single-call mechanism for replay failures — no generic retry, not V4
(`docs/plan.md` "Self-healing ladder"; `specs/validation.md` V4 failure-mode note). The ladder
itself lands Phase 2; read-back is the guard that exists and is tested now.

### 11. Broken-page surface + external-script drift — tested

**Primary surface** (docs/plan.md Task 13): `broken_page/original.html` is a saved local copy
of a real Greenhouse form (`job-boards.greenhouse.io/robinhood/jobs/8008723`, captured
2026-12-05 through the browser session: `page.content()` + the live field snapshot →
`expected_index.json`). `broken_page/break.py` derives `soft.html` (ids/names renamed, every
`for`/`aria-labelledby` reference rewired in the same pass so labels never unbind) and
`hard.html` (+ label/legend/`aria-label` text suffixed, so every index key changes and learned
steps become rung-(c) repair work; radio option labels and `<option>` texts are never touched —
playbook values store them as portable labels). Determinism and parity are tested:
`tests/test_break_surface.py::test_break_is_deterministic_and_reproduces_committed_outputs`,
`::test_original_field_index_matches_live_capture`, `::test_soft_break_keeps_label_keyed_fields_locatable`,
`::test_hard_break_changes_every_field_key`.

**External-script dependency (honest):** the copy still references greenhouse CDN stylesheets
and third-party scripts (recaptcha, Dropbox, Google, LinkedIn). Tests abort every
non-localhost request, so parity is asserted **offline by construction**. With externals
enabled the served copy drifts from the static capture — observed: recaptcha injects a
duplicate `g-recaptcha-response#2` textarea, and external CSS hides the intl-tel-input
"Clear search" button (its `innerText` fallback changes a **button** key). Field parity
therefore excludes buttons: button snapshot text is innerText/render-state dependent, field
keys are label/`aria-label`/`name`/`id` attributes. Two labels (`for="resume_text"`,
`for="cover_letter_text"`) already dangle on the live page itself (JS-created ids) and are
preserved as-is, asserted by the structural test.

**Fallback order (documented, NOT built — the primary copy behaves):** (1) Playwright route
interception rewriting the real page's HTML in flight; (2) mock variant B — both cut-able per
the plan's cut order if the copy ever misbehaves. `broken_page/serve.py` serves the surface on
an OS-assigned port (never hardcoded) and stops cleanly —
`tests/test_break_surface.py::test_serve_helper_ephemeral_port_and_clean_shutdown`.

### 12. Duplicate-label uploads (resume vs cover letter) — tested

On the hard break two optional file inputs share the label `Attach (v2)`; page order decides
which is which (the resume comes first, the second is keyed `Attach (v2)#2`). A learned upload
that repair cannot place no longer reports `ok`: while any file field is still empty, the run
fails with the learned upload named (`jobagent/replay/executor.py`, the unplaced-upload rule).
The repair payload carries `previous_selectors`, and the prompt explains the `#N` numbering.
Known caveat: a learned upload with no counterpart on a form that has another empty file field
also fails the run. Pointers: `tests/test_healing.py::test_duplicate_label_upload_with_empty_repair_fails_run_and_keeps_store`,
`::test_duplicate_label_upload_repaired_once_then_next_run_is_free`,
`::test_unplaced_upload_without_spare_file_field_stays_ok`,
`::test_repair_prompt_carries_previous_selectors_and_page_order_rule`. Measured on the demo's
hard break: exactly one `repair` row (`demo/scenario4_broken.py`).

### 13. Consent checkbox answered by the AI — tested

On the Reddit run the AI answered "Yes" to the demographic-data consent checkbox, and that
answer was saved for reuse. A consent box is an acknowledgement the user should give, so that
was wrong. **Fixed (Task 19):** the profile carries `sensitive.consent_demographic_data`, set
by the user, with no default. It is one more V6 marker in `SENSITIVE_MARKERS`: "consent"
within 120 characters of "demographic", "self-identif…" or "voluntary", in either order. Code
fills the box from the setting (0 LLM calls); the AI is never shown or asked it; nothing is
written to `answers-*.json`. With the setting missing the box stays empty and the run is not
ok. Tests: `tests/test_baseline_a.py::test_consent_checkbox_filled_from_profile_with_no_llm_call`,
`::test_consent_missing_setting_leaves_box_empty_and_run_not_ok`,
`::test_sensitive_key_matches_only_demographic_consent`;
`tests/test_replay.py::test_replay_fills_consent_from_profile_without_ai_or_saving`,
`::test_replay_missing_consent_setting_leaves_box_empty_and_run_not_ok`.

Two V6 leaks found while writing these tests, both fixed: Baseline A put the label of an
unfilled sensitive field into its "fix them" hint, and the replay ask pass offered a
sensitive field with no profile value to `ask_matcher`. Any sensitive question with a missing
profile key was exposed, not only consent.

The made-up fixture profile says `"Yes"`: the saved Robinhood form in `broken_page/` and real Greenhouse EEO
forms require that box, so a fixture that declined it could not complete any of them (a real run of
the Task 14 demo found this: the learn gate failed on the unchecked required box). A real user sets
their own value.

**Phase 5:** a candidate privacy-policy agreement (Reddit's required "I agree" dropdown) is now its
own user-set value, `sensitive.consent_privacy_policy`, matched by "agree / consent / acknowledge /
understand / accept" within 240 characters of "privacy policy / notice". The fixture says `"Yes"`, which
maps to the one agreement option ("I agree").
**Still out of scope:** other consent boxes (data retention, marketing) do not match either pattern.
They are treated as ordinary questions, so the AI can still answer them.

### 14. Drifted optional sensitive fields not refilled — known limitation

Sensitive fields (V6: EEO, "how did you hear", consent) are filled from the profile and never
offered to repair. If such a field's label drifts on a later page and the field is optional,
replay neither refills it nor reports it: `unfilled` counts only required fields, so the run
still reports `ok`. Only learned file uploads have the honest-failure rule (entry 12). Needs a
rule that treats an unplaced sensitive field as a failure. The V6 repair guard is pinned by
`tests/test_healing.py::test_v6_repair_rejects_sensitive_target_and_filters_prompt`.

## Known limitations (explicit)

Entries **1, 2, 4, 5, 6, 7, 8, 9** are known limitations as of 2026-12-02: custom dropdowns,
searchable dropdowns, iframes, shadow DOM, conditional fields, captcha, new-tab applies, and
two-element selector matches are not covered yet. Entry **10** (healed wrong target) is
**tested (unit guard)** — V2 read-back is the guard; V4 is the separate Phase 1 AI-answer
retry (see entry). Entry **3** (resume upload + auto-fill overwrite) is **tested** — unit
guards plus an e2e recovery test and a passing live exit-check run (see entry). Entry **11**
(broken-page surface) is **tested** — offline parity, deterministic breaks, and the serve
helper (see entry). Entry **12** (duplicate-label uploads) is **tested**. Entry **13**
(consent checkbox) is **tested** (Task 19). Entry **14** (drifted optional sensitive fields
not refilled) is a known limitation. This section
must shrink — or each entry must gain a real pointer — as later tasks land; do not upgrade a
status without a test or mechanism to cite.

### 15. Company-specific free text learned on another company — tested

A learn run knows no company or role, so the AI filled the "why this company" template with the
literal words ("excited about the role at company"), and replay would have typed that into every
company's form in the family. Free text that a profile template owns is now never recorded in a
playbook, never asked of the AI, and never saved as an answer: replay renders the template with the
page's role and company (or `--role` / `--company`) and leaves the field empty, reported as
unfilled, when either is missing. Tests: `tests/test_baseline_a.py::test_baseline_a_does_not_record_free_text_the_templates_answer`,
`tests/test_replay.py::test_template_question_without_context_stays_unfilled_and_is_never_asked`,
`tests/test_apply.py::test_mock_path_learns_fill_only_replays_and_submits_once`.
Other free text the AI wrote for a question no template owns is still replayed as learned.

### 16. "Current company" question with no profile value — tested

On the Reddit run the profile had no company, so the replay ask pass sent "Current Company" to the
model, which invented a field name; V1 rejected it and the V4 retry spent a second call. Each
attempt cost 2 calls and still failed. **Fixed (Task 20):** the profile carries `facts.current_employer`
(wordings: current company / employer, most recent employer / company), matched like any fact, so a
set value resolves with 0 calls and is never saved as a learned answer. `FACT_ONLY_MARKERS` in
`jobagent/matcher/resolver.py` closes the fall-through: a "current / present / latest / most recent"
employer or company question never reaches the model. With no value the field stays empty, is
reported as unfilled, the run is not ok, and 0 calls are spent. Tests:
`tests/test_matcher.py::test_current_employer_resolves_from_profile_with_no_ai`,
`::test_current_employer_missing_fails_honestly_with_no_ai_call`,
`tests/test_replay.py::test_replay_fills_current_employer_from_profile_with_no_ai`,
`::test_replay_missing_current_employer_fails_honestly_with_no_ai_call`.

Attribute questions about the employer (company website, address, phone, size, years at the
company, start date) are neither answered with the employer's name (`_FACT_QUALIFIERS` in
`jobagent/matcher/matcher.py`) nor blocked from the model (the fact-only pattern is anchored to
the plain question). Tests: `tests/test_matcher.py::test_employer_attribute_questions_never_match_the_employer_fact`,
`::test_employer_attribute_questions_still_reach_the_ai`, `::test_fact_only_does_not_cover_other_questions`.

Limits: those attribute questions still reach the model, as any new question does.
The learn path (Baseline A) still lets the model see this field; only replay and the resolver
are closed.

### 17. A repair re-keys a field and breaks the other forms of the family — tested

On the Reddit run "Preferred Name" was re-keyed to "Preferred First Name" by a repair, which replaced
the old name in the playbook. A form that still said "Preferred Name" (Affirm) would then need a repair
of its own. **Fixed (Task 21):** a re-key keeps the old name in `Step.aliases` (saved in the playbook;
files saved before aliases existed still load). Replay matches a step by its field, then by each
alias, so both forms replay from one playbook with no repair call. The hard-break demo still spends
exactly 1 repair row: the re-key itself, then 0 on the re-runs. Tests:
`tests/test_healing.py::test_rekey_keeps_both_names_and_both_forms_replay_from_one_playbook`,
`::test_aliases_survive_save_load_and_builder_roundtrip`, and the unchanged
`::test_hard_break_one_repair_row_rekeys_playbook_and_reruns_free`.

An alias that another step uses as its own field today is skipped, so a re-keyed step can never fill a
field that another step owns (`::test_alias_never_shadows_another_steps_live_field`).

Limit: the alias list grows by one name per re-key and is never pruned. Two different learned
fields that drift to the same label are still ambiguous, as before.

### 18. A repair reply that misses a step makes later replays pay again — mechanism measured, no repeat in 3 runs

Task 22 asked why a second full demo run spent 2 `repair` calls on replay 4 where 0 were expected.
Free evidence from `storage/runs/tokens.jsonl` (no new call made):

- **The mechanism.** `python -m jobagent.replay` makes 2 attempts per invocation. If the single repair
  reply leaves a learned step unplaced, the step stays unplaced in the playbook, and each later attempt
  asks for repair again: exactly 2 calls per replay until the step is healed. The test
  `tests/test_healing.py::test_duplicate_label_upload_with_empty_repair_fails_run_and_keeps_store`
  pins the per-attempt call and that nothing is patched.
- **Rows that show it.** The demo iterations on 2026-12-05 (rows 226-229): replay 4 and replay 5 each
  paid 2 `repair` rows, both with a 5-token completion (an empty array) and an unchanged 1,474-token
  prompt. Those runs predate `4c00b2e` (2026-12-06 00:19, "give repair the failed selectors"), which
  is the gap PR #26 closed.
- **The approved run.** After that fix (row 252): one `repair` row, 2,596 prompt + 205 completion
  tokens, mapping every drifted step, and 0 rows on replays 4 and 5.
- **What is NOT known.** The post-fix "second full demo run" is not in the log (rows 253-268 are
  learn-only runs of 808-864 prompt tokens), so the 2-call repeat on replay 4 cannot be tied to rows.
  `LLMClient` sets no temperature, so the repair reply is sampled and its completeness can vary
  between runs. That is a hypothesis, not a measured cause.

**Paid repro (2026-12-06, user-approved plan, own run logs):** 3 full runs of `demo/scenario4_broken.py` on the
current code (with Tasks 19-21). Every run: 1 `repair` row on the hard break (2,342 tokens, $0.006837 each time),
0 rows on the soft break and on replays 4 and 5, IDENTICAL action logs. Totals $0.008370, $0.008633 and $0.008370
(sum $0.028399 with the learn legs). The stop rule (first repeat) never fired.

**Conclusion:** the 2-call repeat did not reproduce in 3 runs. The measured mechanism (an incomplete repair
reply leaves a step unhealed, and each of the 2 attempts asks again) explains the rows 226-229 from before
`4c00b2e`, and the repair prompt now carries the failed selectors, which is what let every run map all
drifted steps in one call. Three clean runs lower the odds of a repeat; they do not rule one out, because the
repair reply is sampled. If a repeat shows up, the candidate fix is `temperature=0` on the repair call, with a
test written first. The "0 tokens on replay" figure now rests on 4 clean logged runs (the approved one plus
these 3).

### 19. A client-rendered form resets itself after load, wiping replay's instant fills — tested
Greenhouse's form is a client app. About 2.7–3.1 s after the load event it finishes starting up (translation
files, presigned upload fields, `users/self`, captcha), re-renders, and clears whatever was typed before then,
including the file input. Learn never sees this because it makes a model call (about 1 s or more) before its
first fill; replay fills at once and lost the Attach upload (run 1) or First/Last Name (run 2) on the real
Affirm form, with every action reporting success. Free diagnostics showed values clear even with no upload, and
hold once the page's network has been quiet.

**Fix:** replay calls `BrowserSession.settle()` right after `goto`: wait until the network is quiet for 500 ms,
capped at 5 s (a page that polls forever just hits the cap). Then the final read-back holds 500 ms, re-reads
every field, and re-fills a wiped field once (uploads first); the run is `ok` only if the page really keeps the
values. `goto` itself does not wait, so learn and apply's double navigation pay nothing.

**Limits:** Playwright's network-idle state is per navigation, so it cannot see a page that went quiet and
*then* reset; the 500 ms hold is a heuristic window, and a later reset is not caught. A field a page keeps
clearing fails honestly. **Checked on the real Affirm form (free, 0 model calls):** 2 replays, all 6 fields
held both times, determinism IDENTICAL. Tests: `tests/test_replay_settle.py`, `tests/test_browser_session.py`.
