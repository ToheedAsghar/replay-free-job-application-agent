"""One replay pass over an open browser session — shared by the replay runner and `jobagent.apply`."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any

from jobagent.browser.session import BrowserSession
from jobagent.config import hide_local_paths, llm_profile
from jobagent.llm.client import LLMClient
from jobagent.llm.meter import Meter
from jobagent.matcher import QuestionMatcher, QuestionResolver
from jobagent.recorder import PlaybookStore
from jobagent.replay.executor import ReplayExecutor, ReplayResult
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


def make_ask(run_id: str, meter: Meter, profile: dict) -> Callable[[str, str | None], str]:
    """One metered call per truly new question (V1-validated, V5-persisted by the resolver)."""
    client = LLMClient(meter=meter, run_id=run_id)

    def ask(question: str, feedback: str | None = None) -> str:
        return client.complete(
            purpose="new-question",
            model="gpt-4o-mini",
            messages=_ask_messages(question, profile, feedback),
        )

    return ask


def replay_once(
    session: BrowserSession,
    *,
    url: str,
    store: PlaybookStore,
    profile: dict[str, Any],
    context: Mapping[str, str],
    run_id: str,
    meter: Meter,
    ask: Callable[[str, str | None], str] | None,
    repair: Callable[[dict[str, Any]], list[dict[str, str]]],
    family: str | None = None,
    ask_option: Callable[[str, list[str], str | None], str | None] | None = None,
) -> ReplayResult:
    """Replay the stored playbook once, with the V8 limits of a replay run."""
    templates = FreeTextTemplates(profile["templates"])
    matcher = QuestionMatcher(profile=profile)
    # Ordering rule (rung c): the deterministic pass runs with ask DISABLED so
    # rung (c) can repair/re-key broken learned fields first; only fields still
    # unfilled with no compatible playbook candidate reach the ask-enabled
    # resolver — a renamed learned field is repaired, never re-asked as new.
    resolver = QuestionResolver(
        matcher=matcher, store=store, profile=profile, ask=None, templates=templates, context=context
    )
    ask_resolver = (
        QuestionResolver(matcher=matcher, store=store, profile=profile, ask=ask, templates=templates, context=context)
        if ask is not None
        else None
    )
    domain = session.expected_domain
    executor = ReplayExecutor(
        session=session,
        store=store,
        templates=templates,
        profile=profile,
        context=context,
        matcher=resolver.answer,
        ask_matcher=ask_resolver.answer if ask_resolver else None,
        repair=repair,
        ask_option=ask_option,  # Task 37: one bounded call per unknown non-sensitive dropdown, saved after V2
        guard=RunGuard(
            run_id=run_id,
            meter=meter,
            limits=RunLimits(
                max_tokens_per_run=1_000_000, max_usd_per_run=10.0, max_actions_per_page=100, expected_domain=domain
            ),
        ),
    )
    return executor.run(url, family=family)


def print_result(result: ReplayResult) -> None:
    """The action log and verdict of one replay pass."""
    for action in result.actions:
        print(f"  {action.field}: {action.action}={action.value!r} [{action.source}]")
    for entry in result.failed:
        print(f"  FAILED: {entry}")
    for entry in result.unfilled:
        print(f"  UNFILLED: {entry}")
    print(f"  ok: {result.ok}")
