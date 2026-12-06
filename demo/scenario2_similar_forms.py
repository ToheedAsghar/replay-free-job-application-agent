"""Scenario 2 — a learned form replays at 0 calls with identical action logs.

docs/plan.md demo 2. Every frozen job that already has a playbook in the store (scenario 1 learns one;
`apply` learns the others) is replayed with `python -m jobagent.replay`, which runs the executor twice:

  - 0 new meter rows,
  - `ok` on both attempts,
  - REPLAY DETERMINISM: IDENTICAL.

A job with no playbook yet is reported as skipped, not as a pass. If nothing could be replayed the driver
fails. Free: replay makes no model call (that is what is being asserted).

    python demo/scenario2_similar_forms.py [--store-root DIR]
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
    parse_replay,
    run_cli,
    show,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--store-root", type=Path, default=REPO / "storage" / "demo-store")
    args = parser.parse_args(argv)
    replayed = 0
    for job in load_jobs()["jobs"]:
        print(f"\n== {job['board']}: {job['url']}")
        before = len(meter_rows())
        proc = run_cli(
            ["-m", "jobagent.replay", job["url"], "--store-root", str(args.store_root), "--no-ask", *PROFILE_ARGS],
            echo=True,
        )
        parsed, meter = parse_replay(proc.stdout), leg_meter(before)
        if parsed["no_playbook"]:
            print("  SKIP no playbook yet (run scenario 1 or `apply` for this job first)")
            continue
        replayed += 1
        show(job["board"], meter)
        check(meter["rows"] == 0, "replay adds 0 new meter rows")
        check(parsed["oks"] == ["True", "True"], f"result.ok on both attempts (measured: {parsed['oks']})")
        check(parsed["determinism"] == "IDENTICAL", "REPLAY DETERMINISM: IDENTICAL")
        check(bool(parsed["actions"]), f"the action log is not empty ({len(parsed['actions'])} actions)")
    check(replayed > 0, f"at least one learned form was replayed (measured: {replayed})")
    print("ALL SCENARIO 2 CHECKS PASSED")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except DemoFailure as exc:
        print(f"SCENARIO 2 FAILED: {exc}")
        raise SystemExit(1) from exc
