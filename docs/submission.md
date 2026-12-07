# Submission drafts

Nothing here has been sent. You record the video and send the email. Replace `[Your name]` and the links.

## Email

**To:** shohzotnurullayev@gmail.com
**Subject:** Learn-once job-application agent: code, research, metrics, demo

Hello,

Here is my submission for the learn-once, replay-free job-application agent.

- **Repository (private):** [link]. Start with `README.md`.
- **Research doc (all 8 questions, 5 pages):** `docs/research.md`
- **Metrics table (generated from the run files):** `docs/metrics.md` (and `docs/metrics.csv`)
- **Demo video (8 to 9 minutes):** [link]
- **Dockerfile and a no-key smoke run:** `Dockerfile`, `docker/smoke.sh` (`docker build -t jobagent .`, then
  `docker run --rm --ipc=host --entrypoint bash jobagent docker/smoke.sh`)
- **Validation rules V1 to V8:** `specs/validation.md`
- **Known limits, stated plainly:** `docs/edge-cases.md`

What it does: it learns a form once with an AI agent, saves a per-field playbook, and replays it with code and
no model call. New questions cost one call and are then saved. When a page changes, one repair call
re-maps the playbook and later runs are free again.

What I measured (5 real Greenhouse forms and a local mock form, one run each, a made-up profile, fill-only on
real sites, $0.064806 in total):

- A replay of a learned form costs 0 tokens and 3.2 seconds on average, against 33,191 tokens for the
  learn run.
- On a job's first run the agent costs the same as AI-on-every-step (it is that agent, recording). The saving
  is on every later run.
- The AI-once-per-page baseline was the cheapest per run in this sample (2,660 tokens) and passed 4 of 6
  jobs; AI-every-step and ours passed 3 of 6.
- The form snapshot is 34 times smaller than the full page (4,590 against 155,932 tokens over the five forms).

Addendum, 2026-12-07 (Phase 5, after the table above was measured):

- Custom dropdowns are now driven. They are filled from the profile by code and never by the model, and a
  required dropdown left empty fails the success gate by name instead of being skipped.
- One real Affirm form (made-up profile, fill-only), Checkpoint J, second attempt: the learn run took 11 LLM
  calls, 14,595 tokens, $0.002291 and 31.6 s, and passed the gate with all 6 dropdowns filled by code (0 calls
  for them). Two replays then did 12 of 12 actions from the playbook, the same action list both times, 0 LLM
  calls, 9.8 s and 9.7 s. Replays are slower than the 3.2 s above because they now wait for the page to settle
  and open six dropdowns.
- The first attempt failed on the Country dropdown, whose list only loads on its first open. It was found with
  free probes and fixed. The two attempts cost $0.005703 in total.
- Not re-measured: the three-way table and its 3-of-6 learn pass rate above are from before this change. The
  transfer scenario (one playbook replayed on the other companies' forms) is built but has not been run, so
  no transfer numbers are claimed. The one-call fallback for a dropdown the profile cannot answer is tested
  with a scripted model only, not yet with a real one.

What I did not do: a real application is never submitted (fill-only, a hard block), and the sample is small.
[If this is late, say so here in one plain sentence.]

I will book the follow-up call: cal.com/buildg.com/30min.

Thank you,
[Your name]

## Daily updates (one per day, from `PHASES.md`; edit to what you actually did that day)

**2026-12-02:** Foundation done. Token meter on every call, validation rules V1 to V4 and V8, a browser layer
that blocks Submit on real domains, and the AI-every-step baseline. First real Greenhouse form filled
fill-only: 11 calls, 15,514 tokens, $0.002452. Next: record and replay.

**2026-12-03:** Learn-once replay works on real forms. Playbooks per form family, a question matcher with the
safety rule V7, V5 and V6. A form learned on one company replays at 0 calls; a new question costs one call.
Found and fixed three real-form bugs. Next: self-healing.

**2026-12-06:** Healing, one command, and the comparison. A saved page that we broke ourselves heals with one
repair call (2,342 tokens) and then replays at 0, three runs in a row. `python -m jobagent.apply <url>` does
learn and replay in one step. Added the AI-once-per-page baseline, the run manifests and the metrics table,
and the research doc. Known gaps: custom dropdowns, and 3 of 6 learn runs failed on real forms.

**2026-12-07:** Custom dropdowns. A required dropdown the profile cannot answer now fails the gate by name,
and the agent fills dropdowns from the profile by code (no model call). On the real Affirm form all 6
dropdowns were filled by code, and two replays ran at 0 LLM calls with identical action lists (the first
paid attempt failed on the Country list and was fixed; $0.005703 for both). Also in: a one-call fallback for
an unknown dropdown (tested with a scripted model only) and a transfer scenario (built, not yet run). Next:
run the transfer scenario and decide whether to re-measure the comparison table.

## Reminder

Book the follow-up call: **cal.com/buildg.com/30min**.
