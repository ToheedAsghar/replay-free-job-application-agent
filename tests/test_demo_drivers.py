"""Scenario drivers 1-3 and 5 and run_all.sh: the parsers, the assertions' inputs and the guard rails.

The drivers themselves spend money on real forms; what is tested here is everything around the spend.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
DEMO = REPO / "demo"
sys.path.insert(0, str(DEMO))  # the drivers import driver_common by name, as they do when run as scripts


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, DEMO / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


import driver_common as common  # noqa: E402

APPLY_OUT = """ats_family: job-boards.greenhouse.io:abc
learn gate: ok=True failed_checks=[]
--- replay (ats_family: job-boards.greenhouse.io:abc) ---
  First Name: fill_text='Jordan' [playbook]
  Why this role?: fill_text='Because' [template]
  ok: True
replay LLM calls: 2, tokens: 640, cost $0.000120
success gate: ok=True failed_checks=[]
"""


def test_parse_apply_reads_the_numbers_the_command_prints() -> None:
    parsed = common.parse_apply(APPLY_OUT)
    assert parsed["learned"] and parsed["learn_ok"] is True and parsed["gate_ok"] is True
    assert (parsed["replay_calls"], parsed["replay_tokens"]) == (2, 640)
    assert len(parsed["actions"]) == 2


def test_parse_apply_reads_required_fields_and_the_new_action_sources() -> None:
    out = (
        "--- replay (ats_family: greenhouse) ---\n"
        "  Country*: select_option='United States +1' [playbook]\n"
        "  Pronouns *: select_option='They/them/theirs' [profile]\n"
        "  Office*: select_option='Remote' [asked]\n"
        "  Office 2*: select_option='Remote' [saved]\n"
        "  ok: False\n"
        "required fields: 11 of 13 filled\n"
        "replay LLM calls: 1, tokens: 300, cost $0.000050\n"
        "success gate: ok=False failed_checks=['required_fields_correct', 'field:X']\n"
    )
    parsed = common.parse_apply(out)
    assert parsed["required"] == (11, 13)
    assert len(parsed["actions"]) == 4  # dropdown sources (Phase 5) are action lines too
    assert common.parse_apply(APPLY_OUT)["required"] is None


def test_parse_apply_on_a_known_family_has_no_learn_leg() -> None:
    parsed = common.parse_apply("ats_family: x\nreplay LLM calls: 0, tokens: 0, cost $0.000000\n")
    assert not parsed["learned"] and parsed["learn_ok"] is None and parsed["gate_ok"] is None


def test_parse_baseline_reads_calls_tokens_and_gate() -> None:
    out = "Baseline B run abc123: 1 LLM calls, 1573 tokens (1500 prompt + 73 completion), cost $0.000269\nsuccess gate: ok=False failed_checks=['x']\n"
    assert common.parse_baseline(out) == {"calls": 1, "tokens": 1573, "gate_ok": False}
    assert common.parse_baseline("nothing useful")["calls"] is None


def test_parse_replay_flags_a_missing_playbook() -> None:
    out = "--- replay run 1 (ats_family: f) ---\n  UNFILLED: no playbook for ats_family 'f'\n  ok: False\n"
    assert common.parse_replay(out)["no_playbook"] is True
    assert common.parse_replay("  ok: True\n  ok: True\nREPLAY DETERMINISM: IDENTICAL\n")["oks"] == ["True", "True"]


def test_leg_meter_counts_only_the_rows_a_leg_appended(tmp_path: Path) -> None:
    path = tmp_path / "tokens.jsonl"
    row = {"purpose": "repair", "prompt_tokens": 10, "completion_tokens": 5, "cost_usd": 0.5}
    path.write_text("".join(json.dumps(row) + "\n" for _ in range(3)), encoding="utf-8")
    assert common.leg_meter(2, path) == {"rows": 1, "purposes": {"repair": 1}, "tokens": 15, "cost": 0.5}
    assert common.leg_meter(3, path)["rows"] == 0  # a measured zero


def test_check_raises_a_demo_failure_and_the_driver_exits_non_zero() -> None:
    with pytest.raises(common.DemoFailure, match="boom"):
        common.check(False, "boom")
    common.check(True, "fine")


def test_scenario3_reads_the_source_label_of_the_right_action() -> None:
    driver = _load("scenario3_something_new")
    actions = [
        "  Do you have the right to work in the US?: select_option='Yes' [matcher]",
        "  Why do you want to work here?: fill_text='x' [template]",
    ]
    assert driver.source_of(actions, driver.WORK_AUTH) == "matcher"
    assert driver.source_of(actions, driver.WHY) == "template"
    assert driver.source_of(actions, driver.NEW) is None


def test_scenario3_page_has_every_question_the_driver_asserts_on() -> None:
    driver = _load("scenario3_something_new")
    for question in (driver.WORK_AUTH, driver.WHY, driver.NEW, "Full name"):
        assert f">{question}</label>" in driver.PAGE


def test_scenario3_questions_route_where_the_driver_says_they_do() -> None:
    """The matcher knows the paraphrase and the template; the third question is unknown (so it costs 1 call)."""
    from jobagent.config import TEST_PROFILE_PATH, load_profile
    from jobagent.matcher import QuestionMatcher
    from jobagent.replay.templates import FreeTextTemplates

    driver = _load("scenario3_something_new")
    profile = load_profile(TEST_PROFILE_PATH)
    matcher = QuestionMatcher(profile=profile)
    assert matcher.match(driver.WORK_AUTH).target == "fact:work_authorization"
    assert FreeTextTemplates(profile["templates"]).matches(driver.WHY)
    assert matcher.match(driver.NEW) is None


def test_scenario5_targets_are_the_frozen_jobs_plus_the_mock() -> None:
    driver = _load("scenario5_baselines")
    listed = driver.targets(None, True, "http://127.0.0.1:8000/")
    jobs = json.loads((DEMO / "jobs.json").read_text(encoding="utf-8"))["jobs"]
    assert [name for name, _, _ in listed] == [job["board"] for job in jobs] + ["mock"]
    assert [mock for _, _, mock in listed] == [False] * len(jobs) + [True]
    assert [name for name, _, _ in driver.targets(2, False, None)] == [job["board"] for job in jobs[:2]]


def test_scenario5_refuses_to_run_without_its_own_run_logs(monkeypatch, capsys) -> None:
    driver = _load("scenario5_baselines")
    monkeypatch.delenv("JOBAGENT_RUNS_DIR", raising=False)
    assert driver.main([]) == 2
    assert "JOBAGENT_RUNS_DIR" in capsys.readouterr().out


def test_run_all_is_valid_bash_and_runs_the_five_scenarios_in_order() -> None:
    script = (DEMO / "run_all.sh").read_text(encoding="utf-8")
    assert subprocess.run(["bash", "-n", str(DEMO / "run_all.sh")]).returncode == 0
    order = [script.rindex(name) for name in ("scenario1_", "scenario2_", "scenario3_", "scenario4_", "scenario5_")]
    assert order == sorted(order)
    assert "JOBAGENT_RUNS_DIR" in script and "set -euo pipefail" in script


def test_the_mock_ats_context_serves_and_stops() -> None:
    import urllib.request

    with common.mock_ats(port=0) as url:
        assert b"Full name" in urllib.request.urlopen(url, timeout=5).read()


def test_scenario2_replays_only_jobs_that_were_learned_and_passed() -> None:
    """Found by a real run: another company's form shares the family fingerprint, so its replay is a TRANSFER
    (new questions, paid), not a 0-call replay. Only a job whose learn leg passed belongs in scenario 2."""
    driver = _load("scenario2_similar_forms")
    manifests = [
        {"agent": "ours", "leg": "learn", "job": "https://x/affirm", "ok": True},
        {"agent": "ours", "leg": "learn", "job": "https://x/figma", "ok": False},  # the playbook was never saved
        {"agent": "ours", "leg": "replay", "job": "https://x/cloudflare", "ok": True},  # replayed, never learned
        {"agent": "baseline_a", "leg": "single", "job": "https://x/reddit", "ok": True},
    ]
    assert driver.learned_jobs(manifests) == ["https://x/affirm"]
    assert driver.learned_jobs([]) == []


def test_scenario6_compares_attempts_by_field_action_and_value_not_by_source() -> None:
    scenario6 = _load("scenario6_transfer")
    first = ["  Office*: select_option='Remote' [asked]", "  Email: fill_text='a@b.c' [playbook]"]
    second = ["  Office*: select_option='Remote' [saved]", "  Email: fill_text='a@b.c' [playbook]"]
    assert scenario6.same_actions(first, second)
    assert not scenario6.same_actions(first, ["  Office*: select_option='New York' [saved]", second[1]])


def test_scenario6_refuses_to_run_without_its_own_run_logs(monkeypatch, capsys) -> None:
    monkeypatch.delenv("JOBAGENT_RUNS_DIR", raising=False)
    assert _load("scenario6_transfer").main([]) == 2
    assert "JOBAGENT_RUNS_DIR" in capsys.readouterr().out
