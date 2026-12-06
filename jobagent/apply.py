"""One command per job URL: replay a known ATS family, learn an unknown one first.

Usage: python -m jobagent.apply <url> [--relearn] [--mock] [--role R] [--company C]
                                      [--profile PATH] [--store-root PATH]

1. The page's ATS family is identified (the recorder's fingerprint).
2. A stored playbook is replayed. With none, the expected cost is printed, the form
   is learned once (fill-only), and the new playbook is replayed.
3. A failed replay is reported and the run stops. Only `--relearn` learns again.

Submit is never clicked on a real domain. `--mock` (localhost only) clicks it after
a successful replay and requires the mock's received signal.
"""

from __future__ import annotations

import argparse
import logging
import re
import time
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

from jobagent.baseline.agent_a import BaselineA, build_field_index, mock_post_received, save_playbook
from jobagent.browser.session import SUBMIT_LIKE, BrowserSession, is_local_host
from jobagent.config import ProfileError, load_profile
from jobagent.healing import make_repair
from jobagent.llm.client import LLMClient
from jobagent.llm.meter import Meter
from jobagent.matcher.ask_option import make_ask_option
from jobagent.metrics.manifest import append_manifest, manifest_path_for
from jobagent.recorder import PlaybookBuilder, PlaybookStore, ats_family
from jobagent.replay.executor import ReplayResult
from jobagent.replay.runner import make_ask, print_result, replay_once
from jobagent.validation.retry import RunLimitExceeded
from jobagent.validation.verify import GateResult, success_gate

# one measured run (PHASES.md, Phase 2 exit check, leg 1) — not a prediction for this form
LEARN_COST_NOTE = (
    "Expected learn cost, as measured on the Phase 2 learn leg (one Greenhouse form): "
    "9 LLM calls, 13,741 tokens, $0.002157. This form may differ."
)

# hosts that belong to the ATS, not to the hiring company: the company is the first path segment
_ATS_HOSTS = ("greenhouse.io", "lever.co")
_NOT_A_ROLE = {"apply", "career", "careers", "job", "jobs", "join us", "work", "working"}
_SECOND_LEVEL = {"ac", "co", "com", "gov", "net", "org"}


def _is_ats_host(url: str, *domains: str) -> bool:
    """The URL's host is one of the domains or a subdomain of one (`notlever.co` is not `lever.co`)."""
    host = (urlparse(url).hostname or "").lower()
    return any(host == domain or host.endswith("." + domain) for domain in domains)


def _company_from_url(url: str) -> str:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if _is_ats_host(url, *_ATS_HOSTS):
        name = next((part for part in parsed.path.split("/") if part and part != "embed"), "")
    else:
        labels = host.split(".")
        if len(labels) < 2 or labels[-1].isdigit():
            return ""  # localhost or an IP address names nobody
        name = labels[-3] if len(labels) > 2 and labels[-2] in _SECOND_LEVEL else labels[-2]
    return name.replace("-", " ").replace("_", " ").title()


def derive_context(url: str, title: str, *, role: str = "", company: str = "") -> dict[str, str]:
    """Role and company for the free-text templates; explicit values win.

    Only recognized title shapes are used. An unknown role stays empty, so a template
    declines the field instead of writing a wrong sentence.
    """
    title = " ".join(title.split())
    found = re.match(r"^Job Application for (?P<role>.+) at (?P<company>.+)$", title)
    if found is None and _is_ats_host(url, "lever.co"):
        found = re.match(r"^(?P<company>.+?) - (?P<role>.+)$", title)
    if found is None:
        found = re.match(r"^(?P<role>[^|]+) at (?P<company>[^|]+?)(?: \|.*)?$", title)
    parts = found.groupdict() if found else {}
    if parts.get("role", "").casefold() in _NOT_A_ROLE:
        parts = {}
    return {
        "role": role or parts.get("role", ""),
        "company": company or parts.get("company", "") or _company_from_url(url),
    }


def _learn(url: str, *, domain: str, profile: dict, store: PlaybookStore, meter: Meter, replace: bool) -> str | None:
    """One fill-only AI run; return the saved playbook's family, or None when nothing was saved."""
    print(LEARN_COST_NOTE)
    run_id = uuid4().hex[:12]
    builder = PlaybookBuilder(ats_family(url))
    started = time.perf_counter()
    with BrowserSession(expected_domain=domain, allow_submit=False) as session:
        agent = BaselineA(
            client=LLMClient(meter=meter, run_id=run_id),
            session=session,
            profile=profile,
            run_id=run_id,
            builder=builder,
        )
        gate = agent.run(url)
    append_manifest(
        agent="ours",
        leg="learn",
        job=url,
        run_id=run_id,
        ok=gate.ok,
        failed_checks=gate.failed_checks,
        wall_seconds=time.perf_counter() - started,
        path=manifest_path_for(meter.path),
    )
    print(f"learn gate: ok={gate.ok} failed_checks={list(gate.failed_checks)}")
    if not gate.ok:
        print("playbook not saved (learn gate failed) — a working playbook is never overwritten")
        return None
    return builder.ats_family if save_playbook(builder, store, replace=replace) else None


def _submit(session: BrowserSession, result: ReplayResult, *, mock: bool) -> tuple[GateResult, tuple[int, int]]:
    """The shared success gate over a replayed form, and (filled, total) of its required fields.

    Only the mock path clicks Submit. A required field counts as filled unless the gate names it.
    """
    _, index = build_field_index(session.snapshot())
    button = next(
        (entry for key, entry in index.items() if entry["kind"] == "button" and SUBMIT_LIKE.search(key)), None
    )
    clicked, received = False, False if mock else None
    if mock and result.ok and button is not None:
        with session.page.expect_navigation(wait_until="load", timeout=10_000):
            session.click(button["selector"])
        clicked, received = True, mock_post_received(session.page)
    # the fields replay left empty or could not fill, named by the gate (a failure reads "<field> (via ...): why")
    named = (entry.split(" (via ", 1)[0].split(": ", 1)[0] for entry in result.failed)
    failed_fields = [*result.unfilled, *(name for name in named if name in index)]  # run-level failures are not fields
    required = [key for key, entry in index.items() if entry.get("required") and entry["kind"] != "button"]
    missed = set(failed_fields)
    counts = (sum(1 for key in required if key not in missed), len(required))
    gate = success_gate(
        required_fields_correct=result.ok,
        submit_found=button is not None,
        submit_clicked=clicked,
        post_received=received,
        failed_fields=tuple(dict.fromkeys(failed_fields)),
    )
    return gate, counts


def _manifest_replay(
    url: str,
    run_id: str,
    *,
    ok: bool,
    failed: list[str],
    started: float,
    meter: Meter,
    required: tuple[int, int] | None = None,
) -> None:
    append_manifest(
        agent="ours",
        leg="replay",
        job=url,
        run_id=run_id,
        ok=ok,
        failed_checks=failed,
        wall_seconds=time.perf_counter() - started,
        required=required,
        path=manifest_path_for(meter.path),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jobagent.apply", description="Fill one job application")
    parser.add_argument("url", help="job application URL")
    parser.add_argument("--relearn", action="store_true", help="learn this form again (paid), replacing its playbook")
    parser.add_argument("--mock", action="store_true", help="localhost only: click Submit after a successful replay")
    parser.add_argument("--role", default="", help="override the role read from the page title")
    parser.add_argument("--company", default="", help="override the company read from the title or URL")
    parser.add_argument("--profile", default=None, help="profile JSON (default: ~/.jobagent/profile.json)")
    parser.add_argument("--store-root", default=None, help="playbook/answer store root (default: storage/)")
    args = parser.parse_args(argv)
    domain = urlparse(args.url).hostname or ""
    if args.mock and not is_local_host(domain):
        parser.error("--mock clicks Submit, so it is allowed on localhost only")
    try:
        profile = load_profile(args.profile)
    except ProfileError as exc:
        parser.error(str(exc))

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    store = PlaybookStore(root=Path(args.store_root) if args.store_root else None)
    meter = Meter()
    run_id = None  # set once the replay leg starts
    replay_started = time.perf_counter()
    try:
        with BrowserSession(expected_domain=domain) as session:
            session.goto(args.url)
            family = ats_family(args.url, session.snapshot())
            context = derive_context(args.url, session.page.title(), role=args.role, company=args.company)
        print(f"ats_family: {family}")
        for name, value in context.items():
            print(f"{name}: {value or f'(not found — pass --{name})'}")

        if args.relearn or store.load(family) is None:
            family = _learn(args.url, domain=domain, profile=profile, store=store, meter=meter, replace=args.relearn)
            if family is None:
                return 1

        run_id = uuid4().hex[:12]
        replay_started = time.perf_counter()
        with BrowserSession(expected_domain=domain, allow_submit=args.mock) as session:
            result = replay_once(
                session,
                url=args.url,
                store=store,
                profile=profile,
                context=context,
                run_id=run_id,
                meter=meter,
                ask=make_ask(run_id, meter, profile),
                repair=make_repair(run_id=run_id, meter=meter),
                family=family,
                # the client is built only if a dropdown is actually asked: a replay that asks nothing makes none
                ask_option=lambda question, options, hint: make_ask_option(
                    LLMClient(meter=meter, run_id=run_id), profile
                )(question, options, hint),
            )
            print(f"--- replay (ats_family: {result.ats_family}) ---")
            print_result(result)
            gate, required = _submit(session, result, mock=args.mock)
    except RunLimitExceeded as exc:
        print(f"run stopped (V8): {exc}")
        if run_id is not None:  # a stopped replay is still a run: it counts as a failure in the metrics
            _manifest_replay(
                args.url, run_id, ok=False, failed=[f"run_limit:{exc.check}"], started=replay_started, meter=meter
            )
        return 1

    _manifest_replay(
        args.url,
        run_id,
        ok=gate.ok,
        failed=list(gate.failed_checks),
        started=replay_started,
        meter=meter,
        required=required,
    )
    print(f"required fields: {required[0]} of {required[1]} filled")
    totals = meter.totals(run_id)
    tokens = totals["prompt_tokens"] + totals["completion_tokens"]
    print(f"replay LLM calls: {totals['calls']}, tokens: {tokens}, cost ${totals['cost_usd']:.6f}")
    print(f"success gate: ok={gate.ok} failed_checks={list(gate.failed_checks)}")
    if not gate.ok:
        missing = [name for name, value in context.items() if not value]
        if missing:
            print(
                "role/company not found: a free-text answer is left empty without them — pass "
                + " and ".join(f"--{n}" for n in missing)
            )
        print("stopped — nothing is learned again automatically; run with --relearn to learn this form again (paid)")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
