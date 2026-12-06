"""Scenario 5 — the three agents on the same frozen jobs, one table.

docs/plan.md demo 5. For every job in demo/jobs.json plus the mock form, in this order:

  Baseline A  — python -m jobagent.baseline.agent_a   (AI on every step)
  Baseline B  — python -m jobagent.baseline.agent_b   (AI once per page)
  Ours        — python -m jobagent.apply              (learn once, then replay; a fresh store per job)

All three use the same made-up profile and the same shared success gate; real domains are fill-only
(Submit is never clicked), the mock form is localhost-only. Each run's own token counter is echoed live.
The table is NOT edited by hand: jobagent.metrics.report builds it from manifests.jsonl + tokens.jsonl
(kept in their own folder, JOBAGENT_RUNS_DIR) and writes docs/metrics.md and docs/metrics.csv.

PAID: every agent calls the model on every job. A failed job stays in the table as failed.

    JOBAGENT_RUNS_DIR=storage/runs-comparison python demo/scenario5_baselines.py [--limit N] [--no-mock]
"""

from __future__ import annotations

import argparse
import os
import shutil
from contextlib import nullcontext
from pathlib import Path

from driver_common import (
    PROFILE_ARGS,
    REPO,
    DemoFailure,
    check,
    leg_meter,
    load_jobs,
    meter_rows,
    mock_ats,
    parse_apply,
    parse_baseline,
    run_cli,
    show,
)

from jobagent.llm.meter import RUNS_DIR
from jobagent.metrics import report

RUNS_ENV = "JOBAGENT_RUNS_DIR"


def targets(limit: int | None, with_mock: bool, mock_url: str | None) -> list[tuple[str, str, bool]]:
    """(name, url, is_mock) for the frozen jobs and the mock form."""
    jobs = [(job["board"], job["url"], False) for job in load_jobs()["jobs"][:limit]]
    return jobs + ([("mock", mock_url, True)] if with_mock and mock_url else [])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--limit", type=int, default=None, help="only the first N frozen jobs")
    parser.add_argument("--no-mock", action="store_true", help="skip the mock form")
    parser.add_argument("--md", type=Path, default=REPO / "docs" / "metrics.md")
    parser.add_argument("--csv", type=Path, default=REPO / "docs" / "metrics.csv")
    args = parser.parse_args(argv)
    if not os.environ.get(RUNS_ENV):
        print(f"set {RUNS_ENV} so this comparison keeps its own clean logs, e.g. {RUNS_ENV}=storage/runs-comparison")
        return 2
    print(f"run logs: {RUNS_DIR}")

    store_root = REPO / "storage" / "comparison-store"
    shutil.rmtree(store_root, ignore_errors=True)  # a fresh store per run: ours learns every job once
    with mock_ats() if not args.no_mock else nullcontext(None) as mock_url:
        for name, url, is_mock in targets(args.limit, not args.no_mock, mock_url):
            print(f"\n== {name}: {url}")
            extra = ["--mock"] if is_mock else []
            for label, module in (
                ("Baseline A", "jobagent.baseline.agent_a"),
                ("Baseline B", "jobagent.baseline.agent_b"),
            ):
                before = len(meter_rows())
                proc = run_cli(["-m", module, url, *extra, *PROFILE_ARGS], echo=True)
                parsed = parse_baseline(proc.stdout)
                show(label, leg_meter(before))
                print(f"  {label}: success gate ok={parsed['gate_ok']}")
            before = len(meter_rows())
            company = ["--company", "Globex"] if is_mock else []
            proc = run_cli(
                ["-m", "jobagent.apply", url, "--store-root", str(store_root / name), *extra, *company, *PROFILE_ARGS],
                echo=True,
            )
            show("Ours (learn + replay)", leg_meter(before))
            print(f"  Ours: success gate ok={parse_apply(proc.stdout)['gate_ok']}")

    data = report.build()
    markdown = report.to_markdown(data)
    args.md.write_text(markdown, encoding="utf-8")
    args.csv.write_text(report.to_csv(data), encoding="utf-8")
    print(f"\n{markdown}\nwrote {args.md} and {args.csv}")
    check(all(col["jobs"] > 0 for col in data["columns"]), "every agent has rows (nothing is shown as zero)")
    print("SCENARIO 5 DONE (failed jobs, if any, are shown in the table as failed)")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except DemoFailure as exc:
        print(f"SCENARIO 5 FAILED: {exc}")
        raise SystemExit(1) from exc
