"""Scenario 1 — a new site is learned once, with the token counter printed live.

docs/plan.md demo 1. One frozen job (demo/jobs.json) is applied to with `python -m jobagent.apply`:

  1. FIRST RUN  — the family is unknown, so Baseline A learns it (fill-only, metered), the gate must pass,
                  the playbook is saved, then the form is replayed. The learn tokens are printed.
  2. SECOND RUN — the same URL: 0 learn calls, 0 meter rows, replay ok.

PAID on a real form (about $0.002 for the learn leg, measured in PHASES.md). Real domains are fill-only:
Submit is never clicked. Every criterion is self-asserted; a violation exits non-zero.

    python demo/scenario1_new_site.py [--job N] [--store-root DIR] [--url URL]
"""

from __future__ import annotations

import argparse
from pathlib import Path

from driver_common import (
    PROFILE_ARGS,
    REPO,
    DemoFailure,
    check,
    leg_meter,
    load_jobs,
    meter_rows,
    parse_apply,
    run_cli,
    show,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--job", type=int, default=0, help="index into demo/jobs.json")
    parser.add_argument("--url", default=None, help="override the job URL")
    parser.add_argument("--store-root", type=Path, default=REPO / "storage" / "demo-store")
    args = parser.parse_args(argv)
    url = args.url or load_jobs()["jobs"][args.job]["url"]
    apply_args = ["-m", "jobagent.apply", url, "--store-root", str(args.store_root), *PROFILE_ARGS]
    print(f"job: {url}\nstore: {args.store_root}")

    print("\n== 1. FIRST RUN (unknown family: learn once, then replay)")
    before = len(meter_rows())
    first = run_cli(apply_args, echo=True)
    learn_leg = leg_meter(before)
    show("first run", learn_leg)
    parsed = parse_apply(first.stdout)
    check(parsed["learned"], "the family was unknown, so the form was learned")
    check(parsed["learn_ok"] is True, "the learn gate passed (Submit found, not clicked, required fields correct)")
    check(learn_leg["rows"] > 0, f"the learn leg was metered ({learn_leg['rows']} rows, {learn_leg['tokens']} tokens)")
    check(parsed["gate_ok"] is True, "the replay after the learn passed the shared success gate")

    print("\n== 2. SECOND RUN (known family: nothing to learn)")
    before = len(meter_rows())
    second = run_cli(apply_args, echo=True)
    rerun = leg_meter(before)
    show("second run", rerun)
    again = parse_apply(second.stdout)
    check(not again["learned"], "the second run makes 0 learn calls (no learn leg ran)")
    check(rerun["rows"] == 0, "the second run adds 0 meter rows")
    check(again["gate_ok"] is True, "the second run passed the shared success gate")
    check(
        parsed["actions"] == again["actions"] and bool(parsed["actions"]),
        f"both runs replayed the same {len(again['actions'])} actions",
    )
    print(f"learn once: {learn_leg['tokens']} tokens · replay: {rerun['tokens']} tokens")
    print("ALL SCENARIO 1 CHECKS PASSED")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except DemoFailure as exc:
        print(f"SCENARIO 1 FAILED: {exc}")
        raise SystemExit(1) from exc
