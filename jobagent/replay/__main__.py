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
import time
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

from jobagent.browser.session import BrowserSession
from jobagent.config import ProfileError, load_profile
from jobagent.healing import make_repair
from jobagent.llm.client import LLMClient
from jobagent.llm.meter import Meter
from jobagent.matcher.ask_option import make_ask_option
from jobagent.metrics.manifest import append_manifest, manifest_path_for
from jobagent.recorder import PlaybookStore
from jobagent.replay.runner import make_ask, print_result, replay_once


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
    except ProfileError as exc:
        parser.error(str(exc))
    store = PlaybookStore(root=Path(args.store_root) if args.store_root else None)
    context = {"role": args.role, "company": args.company}
    domain = urlparse(args.url).hostname or ""
    run_id = uuid4().hex[:12]
    meter = Meter()
    ask = None if args.no_ask else make_ask(run_id, meter, profile)
    ask_option = None if args.no_ask else make_ask_option(LLMClient(meter=meter, run_id=run_id), profile)

    results = []
    started = time.perf_counter()
    for attempt in (1, 2):
        with BrowserSession(expected_domain=domain, allow_submit=False) as session:
            result = replay_once(
                session,
                url=args.url,
                store=store,
                profile=profile,
                context=context,
                run_id=run_id,
                meter=meter,
                ask=ask,
                repair=make_repair(run_id=run_id, meter=meter),
                family=args.family,
                ask_option=ask_option,
            )
        results.append(result)
        print(f"--- replay run {attempt} (ats_family: {result.ats_family}) ---")
        print_result(result)

    totals = meter.totals(run_id)
    # 0 clean; ≤1 repair PER ATTEMPT (two attempts share the run_id's meter) + `ask` rows otherwise
    print(f"LLM calls during replay: {totals['calls']}")
    identical = results[0] == results[1]
    print(f"REPLAY DETERMINISM: {'IDENTICAL' if identical else 'DIFFERENT'}")
    # one row for the whole determinism check: its time, tokens and calls cover BOTH attempts (they share run_id)
    append_manifest(
        agent="ours",
        leg="replay",
        job=args.url,
        run_id=run_id,
        ok=identical and all(r.ok for r in results),
        failed_checks=[entry for r in results for entry in (*r.failed, *r.unfilled)],
        wall_seconds=time.perf_counter() - started,
        determinism="IDENTICAL" if identical else "DIFFERENT",
        path=manifest_path_for(meter.path),
    )
    return 0 if identical and all(r.ok for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
