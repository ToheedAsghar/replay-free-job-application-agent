"""Scenario 6 — transfer: a playbook learned on one company's form, replayed on the others' (Phase 5, Task 38).

Every frozen job is a Greenhouse form, so they share one ats_family and one shared store means one playbook.

  Job 1      — the first job in demo/jobs.json order whose learn passes (`python -m jobagent.apply`, which
               learns, then replays once). A job whose learn fails is skipped with its failed checks.
  Jobs 2–5   — every other job: ONE first attempt through `apply` on the shared store. It replays Job 1's
               playbook; questions the playbook does not hold cost new-question calls, a broken locator a
               repair call. There is no learn fallback (apply never learns a known family again).
               Then a second attempt on the store as the first left it ("same-state replay"), compared
               with the first by field, action and value.
  Baseline A — `python -m jobagent.baseline.agent_a` on the same 4 jobs, under the same gate.

The test profile, fill-only (Submit is never clicked on a real domain). The table is built only from this
scenario's own run files (JOBAGENT_RUNS_DIR) by jobagent.metrics.report and written to docs/transfer.md;
every job is in it, failures included, and a missed target is flagged there, never hidden.

PAID: Job 1's learn, every transfer's new questions, and Baseline A on four jobs.

    JOBAGENT_RUNS_DIR=storage/runs-transfer python demo/scenario6_transfer.py
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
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
    parse_baseline,
    run_cli,
    show,
)

from jobagent.llm.meter import RUNS_DIR
from jobagent.metrics import report

RUNS_ENV = "JOBAGENT_RUNS_DIR"
_STEP = re.compile(r"^  (.+): (\w+)=(.*) \[\w+\]$")


def same_actions(first: list[str], second: list[str]) -> bool:
    """Two attempts did the same thing: field, action and value match, in order; the source may differ
    (a dropdown asked on the first attempt is answered from the saved pick on the second)."""

    def steps(lines: list[str]) -> list[tuple[str, ...]]:
        return [match.groups() for line in lines if (match := _STEP.match(line))]

    return steps(first) == steps(second)


def _apply(url: str, store: Path) -> tuple[dict, dict]:
    before = len(meter_rows())
    proc = run_cli(["-m", "jobagent.apply", url, "--store-root", str(store), *PROFILE_ARGS], echo=True)
    return parse_apply(proc.stdout), leg_meter(before)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--md", type=Path, default=REPO / "docs" / "transfer.md")
    args = parser.parse_args(argv)
    if not os.environ.get(RUNS_ENV):
        print(f"set {RUNS_ENV} so this scenario keeps its own clean logs, e.g. {RUNS_ENV}=storage/runs-transfer")
        return 2
    print(f"run logs: {RUNS_DIR}")
    store = REPO / "storage" / "transfer-store"
    shutil.rmtree(store, ignore_errors=True)  # one shared store, empty at the start

    jobs = load_jobs()["jobs"]
    job1 = None
    for job in jobs:
        print(f"\n== Job 1 candidate, {job['board']}: {job['url']}")
        parsed, meter = _apply(job["url"], store)
        show("learn + replay", meter)
        check(parsed["learned"], "a fresh store makes apply learn this form")
        if parsed["learn_ok"]:
            job1 = job
            break
        print(f"  SKIP learn failed the gate on {job['board']}; trying the next job")
    if job1 is None:
        raise DemoFailure("no job's learn passed: there is nothing to transfer")
    print(f"\nJob 1 = {job1['board']}")

    others = [job for job in jobs if job is not job1]
    for job in others:
        print(f"\n== transfer to {job['board']}: {job['url']}")
        first, meter = _apply(job["url"], store)
        show("transfer, first attempt", meter)
        check(not first["learned"], "no learn fallback: the first attempt is a replay of Job 1's playbook")
        second, meter = _apply(job["url"], store)
        show("same-state replay", meter)
        check(not second["learned"], "the same-state replay does not learn either")
        same = same_actions(first["actions"], second["actions"])
        print(f"  same-state replay: {'SAME' if same else 'DIFFERENT'} actions (field, action, value)")
        before = len(meter_rows())
        proc = run_cli(["-m", "jobagent.baseline.agent_a", job["url"], *PROFILE_ARGS], echo=True)
        show("Baseline A", leg_meter(before))
        print(f"  Baseline A: success gate ok={parse_baseline(proc.stdout)['gate_ok']}")

    data = report.build_transfer()
    markdown = report.transfer_markdown(data)
    args.md.write_text(markdown, encoding="utf-8")
    print(f"\n{markdown}\nwrote {args.md}")
    check(data["job1"] is not None and data["job1"]["job"] == job1["url"], "Job 1 in the table is the learned job")
    reported = {row["job"] for row in data["rows"]}
    check(reported == {job["url"] for job in others}, f"every transfer is in the table ({len(reported)} jobs)")
    print("SCENARIO 6 DONE (missed targets, if any, are flagged in the table)")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except DemoFailure as exc:
        print(f"SCENARIO 6 FAILED: {exc}")
        raise SystemExit(1) from exc
