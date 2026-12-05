"""Exit-check runner: replay a form twice and report tokens + determinism.

Usage: python -m jobagent.replay <url> [--profile PATH] [--store-root PATH] [--family NAME] [--no-ask]
                                 [--role R] [--company C]

Runs the replay executor twice against the same playbook and prints:
- each run's action log and result (filled / unfilled / failed)
- LLM calls spent during replay (near-zero is the point: 0 without breaks; at
  most ONE rung-(c) repair call PER ATTEMPT plus `ask` for genuinely new
  questions — a rejected first repair leaves the playbook unpatched, so the
  second attempt may legitimately spend its own repair row)
- REPLAY DETERMINISM: IDENTICAL | DIFFERENT

Replay is fill-only — the hard Submit block keeps real domains untouched.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

from jobagent.browser.session import BrowserSession
from jobagent.config import ProfileNotFoundError, hide_local_paths, llm_profile, load_profile, profile_resume
from jobagent.healing import make_repair
from jobagent.llm.client import LLMClient
from jobagent.llm.meter import Meter
from jobagent.matcher import QuestionMatcher, QuestionResolver
from jobagent.recorder import PlaybookStore
from jobagent.replay.executor import ReplayExecutor
from jobagent.replay.templates import FreeTextTemplates
from jobagent.validation.retry import RunGuard, RunLimits


def _ask_messages(question: str, profile: dict, feedback: str | None = None) -> list[dict]:
    """Prompt for a new question — public profile only (V6: `sensitive` never reaches the LLM).

    Demands bare JSON with no prose/fences (V1 rejects anything else); `feedback`
    carries V4's concrete error on the single retry.
    """
    content = (
        "Answer this job-application question. Reply with exactly one JSON object and nothing else "
        "(no code fences, no prose): "
        '{"action": "fill_text", "field": "<question>", "value": "<answer>"}. '
        f"Profile (facts and standard fields — answer only from these): {json.dumps(llm_profile(profile))}\n"
        f"Question: {question}"
    )
    if feedback:
        content += f"\nPrevious attempt failed: {feedback}\nFix it and reply again with exactly one JSON object."
    return [{"role": "user", "content": hide_local_paths(content, profile)}]


def _make_ask(run_id: str, meter: Meter, profile: dict) -> Callable[[str, str | None], str]:
    """One metered call per truly new question (V1-validated, V5-persisted by the resolver)."""
    client = LLMClient(meter=meter, run_id=run_id)

    def ask(question: str, feedback: str | None = None) -> str:
        return client.complete(
            purpose="new-question",
            model="gpt-4o-mini",
            messages=_ask_messages(question, profile, feedback),
        )

    return ask


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Replay a form twice — tokens + determinism")
    parser.add_argument("url", help="form URL to replay against")
    parser.add_argument("--profile", default=None, help="profile JSON (default: ~/.jobagent/profile.json)")
    parser.add_argument("--store-root", default=None, help="playbook/answer store root (default: storage/)")
    parser.add_argument(
        "--family",
        default=None,
        help="pin the ats_family playbook key instead of fingerprinting the page; the playbook stored under that key "
        "is applied as-is, without checking that it matches this page",
    )
    parser.add_argument("--no-ask", action="store_true", help="never spend AI calls on new questions")
    parser.add_argument("--role", default="", help="context for free-text templates")
    parser.add_argument("--company", default="", help="context for free-text templates")
    args = parser.parse_args(argv)

    try:
        profile = load_profile(args.profile)
    except ProfileNotFoundError as exc:
        parser.error(str(exc))
    resume = profile_resume(profile)
    store = PlaybookStore(root=Path(args.store_root) if args.store_root else None)
    templates = FreeTextTemplates(profile["templates"])
    context = {"role": args.role, "company": args.company}
    domain = urlparse(args.url).hostname or ""
    run_id = uuid4().hex[:12]
    meter = Meter()
    ask = None if args.no_ask else _make_ask(run_id, meter, profile)

    results = []
    for attempt in (1, 2):
        matcher = QuestionMatcher(profile=profile)
        # Ordering rule (rung c): the deterministic pass runs with ask DISABLED so
        # rung (c) can repair/re-key broken learned fields first; only fields still
        # unfilled with no compatible playbook candidate reach the ask-enabled
        # resolver — a renamed learned field is repaired, never re-asked as new.
        resolver = QuestionResolver(
            matcher=matcher, store=store, profile=profile, ask=None, templates=templates, context=context
        )
        ask_resolver = (
            QuestionResolver(
                matcher=matcher, store=store, profile=profile, ask=ask, templates=templates, context=context
            )
            if ask is not None
            else None
        )
        with BrowserSession(expected_domain=domain, allow_submit=False) as session:
            executor = ReplayExecutor(
                session=session,
                store=store,
                templates=templates,
                context=context,
                allowed_uploads=[resume] if resume is not None else [],
                matcher=resolver.answer,
                ask_matcher=ask_resolver.answer if ask_resolver else None,
                repair=make_repair(run_id=run_id, meter=meter),
                guard=RunGuard(
                    run_id=run_id,
                    meter=meter,
                    limits=RunLimits(
                        max_tokens_per_run=1_000_000,
                        max_usd_per_run=10.0,
                        max_actions_per_page=100,
                        expected_domain=domain,
                    ),
                ),
            )
            result = executor.run(args.url, family=args.family)
        results.append(result)
        print(f"--- replay run {attempt} (ats_family: {result.ats_family}) ---")
        for action in result.actions:
            print(f"  {action.field}: {action.action}={action.value!r} [{action.source}]")
        for entry in result.failed:
            print(f"  FAILED: {entry}")
        for entry in result.unfilled:
            print(f"  UNFILLED: {entry}")
        print(f"  ok: {result.ok}")

    totals = meter.totals(run_id)
    # 0 clean; ≤1 repair PER ATTEMPT (two attempts share the run_id's meter) + `ask` rows otherwise
    print(f"LLM calls during replay: {totals['calls']}")
    identical = results[0] == results[1]
    print(f"REPLAY DETERMINISM: {'IDENTICAL' if identical else 'DIFFERENT'}")
    return 0 if identical and all(r.ok for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
