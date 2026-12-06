"""jobagent/metrics — run manifests and the three-way table. Built only from files, on synthetic rows."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

from jobagent.metrics import manifest, report

JOB_1 = "https://job-boards.greenhouse.io/affirm/jobs/1"
JOB_2 = "https://job-boards.greenhouse.io/reddit/jobs/2"


def _tokens(path: Path, rows: list[tuple[str, int, int, float]]) -> None:
    path.write_text(
        "".join(
            json.dumps(
                {
                    "run_id": run_id,
                    "purpose": "step-decision",
                    "model": "gpt-4o-mini",
                    "prompt_tokens": prompt,
                    "completion_tokens": completion,
                    "cost_usd": cost,
                    "latency_ms": 1.0,
                    "timestamp": 0.0,
                    "error": None,
                }
            )
            + "\n"
            for run_id, prompt, completion, cost in rows
        ),
        encoding="utf-8",
    )


def _manifest(path: Path, **row) -> None:
    manifest.append_manifest(path=path, **{"failed_checks": [], "wall_seconds": 1.0, **row})


def test_append_manifest_writes_one_json_row_per_run(tmp_path: Path) -> None:
    path = tmp_path / "manifests.jsonl"
    row = manifest.append_manifest(
        path=path,
        agent="baseline_a",
        job=JOB_1,
        run_id="r1",
        ok=True,
        failed_checks=["x"],
        wall_seconds=2.5,
        determinism="IDENTICAL",
    )
    assert json.loads(path.read_text().strip()) == row
    assert row["agent"] == "baseline_a" and row["failed_checks"] == ["x"] and row["determinism"] == "IDENTICAL"
    assert manifest.read_manifests(path) == [row]
    assert manifest.read_manifests(tmp_path / "missing.jsonl") == []


def test_unknown_agent_is_refused(tmp_path: Path) -> None:
    try:
        manifest.append_manifest(
            path=tmp_path / "m.jsonl", agent="mystery", job=JOB_1, run_id="r", ok=True, failed_checks=[], wall_seconds=1
        )
    except ValueError as exc:
        assert "mystery" in str(exc)
    else:
        raise AssertionError("an unknown agent name must be refused")


def test_table_has_one_column_per_agent_built_from_the_files(tmp_path: Path) -> None:
    tokens, mans = tmp_path / "tokens.jsonl", tmp_path / "manifests.jsonl"
    _tokens(tokens, [("a1", 1000, 100, 0.0002), ("a2", 3000, 300, 0.0006), ("b1", 500, 50, 0.0001)])
    _manifest(mans, agent="baseline_a", job=JOB_1, run_id="a1", ok=True, wall_seconds=10.0)
    _manifest(mans, agent="baseline_a", job=JOB_2, run_id="a2", ok=False, wall_seconds=30.0)
    _manifest(mans, agent="baseline_b", job=JOB_1, run_id="b1", ok=True, wall_seconds=4.0)
    data = report.build(tokens_path=tokens, manifest_path=mans)

    assert [col["agent"] for col in data["columns"]] == ["baseline_a", "baseline_b", "ours"]
    a, b, ours = data["columns"]
    assert a["jobs"] == 2 and a["tokens_per_run"] == (1100 + 3300) / 2
    assert a["usd_per_run"] == (0.0002 + 0.0006) / 2
    assert a["success_pct"] == 50.0 and a["seconds_per_run"] == 20.0 and a["calls_per_run"] == 1.0
    assert b["jobs"] == 1 and b["success_pct"] == 100.0 and b["tokens_per_run"] == 550
    assert ours["jobs"] == 0  # no rows


def test_an_agent_with_no_rows_is_not_run_never_zero(tmp_path: Path) -> None:
    tokens, mans = tmp_path / "tokens.jsonl", tmp_path / "manifests.jsonl"
    _tokens(tokens, [("a1", 1000, 100, 0.0002)])
    _manifest(mans, agent="baseline_a", job=JOB_1, run_id="a1", ok=True)
    markdown = report.to_markdown(report.build(tokens_path=tokens, manifest_path=mans))
    body = [
        [cell.strip() for cell in line.strip().strip("|").split("|")]
        for line in markdown.splitlines()
        if line.startswith("| ") and not line.startswith("| Metric")
    ]
    assert body, markdown
    for cells in body:  # AI once per page and ours have no rows: every metric says so
        assert cells[2] == cells[3] == "not run", cells
    assert body[0][1] != "not run"


def test_learn_and_replay_rows_of_one_job_are_summed(tmp_path: Path) -> None:
    tokens, mans = tmp_path / "tokens.jsonl", tmp_path / "manifests.jsonl"
    _tokens(tokens, [("learn1", 2000, 200, 0.0004), ("rep1", 0, 0, 0.0), ("rep2", 100, 10, 0.00002)])
    _manifest(mans, agent="ours", job=JOB_1, run_id="learn1", ok=True, leg="learn", wall_seconds=20.0)
    _manifest(mans, agent="ours", job=JOB_1, run_id="rep1", ok=True, leg="replay", wall_seconds=5.0)
    _manifest(mans, agent="ours", job=JOB_2, run_id="rep2", ok=True, leg="replay", wall_seconds=6.0)
    ours = report.build(tokens_path=tokens, manifest_path=mans)["columns"][2]
    assert ours["jobs"] == 2  # two jobs, not three runs
    assert ours["tokens_per_run"] == (2200 + 110) / 2
    assert ours["seconds_per_run"] == (25.0 + 6.0) / 2
    data = report.build(tokens_path=tokens, manifest_path=mans)
    assert data["ours_by_leg"]["learn"]["tokens_per_run"] == 2200
    assert data["ours_by_leg"]["replay"]["tokens_per_run"] == 55  # (0 + 110) / 2: a measured zero IS a number


def test_a_job_counts_as_failed_when_its_last_row_failed(tmp_path: Path) -> None:
    tokens, mans = tmp_path / "tokens.jsonl", tmp_path / "manifests.jsonl"
    _tokens(tokens, [])
    _manifest(mans, agent="ours", job=JOB_1, run_id="l", ok=True, leg="learn")
    _manifest(mans, agent="ours", job=JOB_1, run_id="r", ok=False, leg="replay")
    assert report.build(tokens_path=tokens, manifest_path=mans)["columns"][2]["success_pct"] == 0.0


def test_determinism_is_reported_only_where_measured(tmp_path: Path) -> None:
    tokens, mans = tmp_path / "tokens.jsonl", tmp_path / "manifests.jsonl"
    _tokens(tokens, [])
    _manifest(mans, agent="ours", job=JOB_1, run_id="r1", ok=True, determinism="IDENTICAL")
    _manifest(mans, agent="ours", job=JOB_2, run_id="r2", ok=True, determinism="DIFFERENT")
    _manifest(mans, agent="baseline_a", job=JOB_1, run_id="a", ok=True)
    columns = report.build(tokens_path=tokens, manifest_path=mans)["columns"]
    assert columns[2]["determinism"] == "1 of 2 identical"
    assert columns[0]["determinism"] == "not measured"


def test_markdown_and_csv_come_from_the_same_data(tmp_path: Path) -> None:
    tokens, mans = tmp_path / "tokens.jsonl", tmp_path / "manifests.jsonl"
    _tokens(tokens, [("a1", 1000, 100, 0.0002)])
    _manifest(mans, agent="baseline_a", job=JOB_1, run_id="a1", ok=True, wall_seconds=10.0)
    data = report.build(tokens_path=tokens, manifest_path=mans)
    markdown, csv_text = report.to_markdown(data), report.to_csv(data)
    assert "AI every step" in markdown and "AI once per page" in markdown and "Ours (learn once)" in markdown
    rows = list(csv.reader(io.StringIO(csv_text)))
    assert rows[0] == ["metric", "AI every step", "AI once per page", "Ours (learn once)"]
    metrics = {row[0]: row for row in rows[1:]}
    assert metrics["tokens / run"][1] == "1100" and metrics["tokens / run"][2] == "not run"
    assert metrics["success %"][1] == "100.0"


def test_report_is_deterministic(tmp_path: Path) -> None:
    tokens, mans = tmp_path / "tokens.jsonl", tmp_path / "manifests.jsonl"
    _tokens(tokens, [("a1", 1000, 100, 0.0002)])
    _manifest(mans, agent="baseline_a", job=JOB_1, run_id="a1", ok=True)
    first = report.to_markdown(report.build(tokens_path=tokens, manifest_path=mans))
    assert first == report.to_markdown(report.build(tokens_path=tokens, manifest_path=mans))


def test_runs_dir_env_moves_both_logs_together(tmp_path: Path) -> None:
    """The comparison run keeps its own clean logs: one env var moves tokens.jsonl and manifests.jsonl."""
    import os
    import subprocess
    import sys

    code = (
        "from jobagent.llm.meter import DEFAULT_METER_PATH;"
        "from jobagent.metrics.manifest import DEFAULT_MANIFEST_PATH;"
        "print(DEFAULT_METER_PATH);print(DEFAULT_MANIFEST_PATH)"
    )
    env = {**os.environ, "JOBAGENT_RUNS_DIR": str(tmp_path / "cmp")}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, check=True)
    assert out.stdout.split() == [str(tmp_path / "cmp" / "tokens.jsonl"), str(tmp_path / "cmp" / "manifests.jsonl")]
    default = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env={k: v for k, v in os.environ.items() if k != "JOBAGENT_RUNS_DIR"},
        check=True,
    )
    assert default.stdout.split()[0].endswith("storage/runs/tokens.jsonl")


# ── Task 38: the transfer table ──

JOB_3 = "https://job-boards.greenhouse.io/figma/jobs/3"


def _metered(path: Path, rows: list[tuple[str, str, int]]) -> None:
    """(run_id, purpose, tokens) rows; cost is tokens / 1e6."""
    with path.open("a", encoding="utf-8") as fh:
        for run_id, purpose, tokens in rows:
            fh.write(
                json.dumps(
                    {
                        "run_id": run_id,
                        "purpose": purpose,
                        "model": "gpt-4o-mini",
                        "prompt_tokens": tokens,
                        "completion_tokens": 0,
                        "cost_usd": tokens / 1e6,
                        "latency_ms": 1.0,
                        "timestamp": 0.0,
                        "error": None,
                    }
                )
                + "\n"
            )


def _transfer_files(tmp_path: Path) -> tuple[Path, Path]:
    tokens, manifests = tmp_path / "tokens.jsonl", tmp_path / "manifests.jsonl"
    _metered(tokens, [("learn1", "step-decision", 10_000), ("t2", "new-question", 300), ("t3", "repair", 900)])
    _metered(tokens, [("t3", "new-question", 200), ("a2", "step-decision", 5_000), ("a3", "step-decision", 6_000)])
    _manifest(manifests, agent="ours", leg="learn", job=JOB_1, run_id="learn1", ok=True)
    _manifest(manifests, agent="ours", leg="replay", job=JOB_1, run_id="r1", ok=True, required=(5, 5))
    _manifest(manifests, agent="ours", leg="replay", job=JOB_2, run_id="t2", ok=True, required=(6, 6))
    _manifest(manifests, agent="ours", leg="replay", job=JOB_2, run_id="s2", ok=True, required=(6, 6))
    _manifest(
        manifests,
        agent="ours",
        leg="replay",
        job=JOB_3,
        run_id="t3",
        ok=False,
        failed_checks=["required_fields_correct", "field:Office*"],
        required=(3, 4),
    )
    _manifest(manifests, agent="baseline_a", job=JOB_2, run_id="a2", ok=True)
    _manifest(manifests, agent="baseline_a", job=JOB_3, run_id="a3", ok=False)
    return tokens, manifests


def test_transfer_rows_come_from_the_run_files_with_job_1_as_the_reference(tmp_path: Path) -> None:
    tokens, manifests = _transfer_files(tmp_path)
    data = report.build_transfer(tokens_path=tokens, manifest_path=manifests)
    assert data["job1"] == {"job": JOB_1, "tokens": 10_000}
    first, second = data["rows"]
    assert (first["job"], first["tokens"], first["new_question_calls"], first["repair_calls"]) == (JOB_2, 300, 1, 0)
    assert first["savings_pct"] == 97.0 and first["meets_95"] is True
    assert first["same_state"] == {"ok": True, "tokens": 0, "calls": 0}
    assert first["baseline_a"] == {"ok": True, "tokens": 5_000}
    assert (second["tokens"], second["new_question_calls"], second["repair_calls"]) == (1_100, 1, 1)
    assert second["required"] == (3, 4) and second["ok"] is False
    assert second["meets_95"] is None  # a failed transfer is not scored against the token target
    assert second["same_state"] is None  # not run: shown as such, never as zero
    assert data["success"] == {"transfer": 1, "baseline_a": 1, "jobs": 2}


def test_transfer_savings_is_undefined_when_job_1_used_no_tokens(tmp_path: Path) -> None:
    tokens, manifests = tmp_path / "tokens.jsonl", tmp_path / "manifests.jsonl"
    tokens.write_text("")
    _manifest(manifests, agent="ours", leg="learn", job=JOB_1, run_id="learn1", ok=True)
    _manifest(manifests, agent="ours", leg="replay", job=JOB_2, run_id="t2", ok=True, required=(2, 2))
    row = report.build_transfer(tokens_path=tokens, manifest_path=manifests)["rows"][0]
    assert row["savings_pct"] is None and row["meets_95"] is None


def test_transfer_markdown_flags_every_missed_target(tmp_path: Path) -> None:
    tokens, manifests = _transfer_files(tmp_path)
    md = report.transfer_markdown(report.build_transfer(tokens_path=tokens, manifest_path=manifests))
    assert JOB_2 in md and JOB_3 in md  # failures included
    assert "field:Office*" in md and "3 of 4" in md
    assert "97.0%" in md and "not run" in md
    assert "MISSED" not in md.split("Targets")[1].split("\n")[1]  # ≥95%: the one passing transfer met it
    assert "transfer success 1 of 2, Baseline A 1 of 2: MET" in md
    assert report.build_transfer(tokens_path=tmp_path / "none", manifest_path=tmp_path / "none")["rows"] == []


def test_transfer_markdown_flags_a_token_miss_and_a_success_miss(tmp_path: Path) -> None:
    tokens, manifests = tmp_path / "tokens.jsonl", tmp_path / "manifests.jsonl"
    _metered(tokens, [("learn1", "step-decision", 1_000), ("t2", "new-question", 500)])
    _manifest(manifests, agent="ours", leg="learn", job=JOB_1, run_id="learn1", ok=True)
    _manifest(manifests, agent="ours", leg="replay", job=JOB_2, run_id="t2", ok=True, required=(2, 2))
    _manifest(manifests, agent="ours", leg="replay", job=JOB_3, run_id="t3", ok=False, required=(1, 2))
    _manifest(manifests, agent="baseline_a", job=JOB_2, run_id="a2", ok=True)
    _manifest(manifests, agent="baseline_a", job=JOB_3, run_id="a3", ok=True)
    md = report.transfer_markdown(report.build_transfer(tokens_path=tokens, manifest_path=manifests))
    assert "MISSED: ≥95% fewer tokens than Job 1" in md and "50.0%" in md
    assert "transfer success 1 of 2, Baseline A 2 of 2: MISSED" in md
