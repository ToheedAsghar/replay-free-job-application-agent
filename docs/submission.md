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

What I did not do: a real application is never submitted (fill-only, a hard block), custom dropdowns on real
forms are skipped, so some required fields stay empty there, and the sample is small.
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

## Reminder

Book the follow-up call: **cal.com/buildg.com/30min**.
