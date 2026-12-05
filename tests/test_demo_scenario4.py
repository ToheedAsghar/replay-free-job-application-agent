from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


def _load_driver():
    spec = importlib.util.spec_from_file_location("scenario4_broken", REPO / "demo" / "scenario4_broken.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_resume_uploaded_matches_only_the_upload_action_line() -> None:
    driver = _load_driver()
    actions = [
        "  First Name (v2): fill_text='Jordan' [playbook]",
        "  Attach (v2): upload_file='test_data/resume.pdf' [playbook]",
    ]
    assert driver.resume_uploaded(actions, "Attach (v2)")
    assert not driver.resume_uploaded(actions[:1], "Attach (v2)")
    assert not driver.resume_uploaded(["  Attach (v2): fill_text='x' [playbook]"], "Attach (v2)")


def test_parse_replay_keeps_upload_lines_in_the_action_log() -> None:
    driver = _load_driver()
    stdout = (
        "--- replay run 1 (ats_family: f) ---\n"
        "  First Name (v2): fill_text='Jordan' [playbook]\n"
        "  Attach (v2): upload_file='test_data/resume.pdf' [playbook]\n"
        "  ok: True\n"
        "REPLAY DETERMINISM: IDENTICAL\n"
    )
    parsed = driver.parse_replay(stdout)
    assert parsed["actions"] == [
        "  First Name (v2): fill_text='Jordan' [playbook]",
        "  Attach (v2): upload_file='test_data/resume.pdf' [playbook]",
    ]
    assert parsed["oks"] == ["True"]
    assert parsed["determinism"] == "IDENTICAL"


def test_learn_and_replay_legs_use_the_test_profile(monkeypatch, tmp_path: Path) -> None:
    """The demo must never read (or upload from) the user's ~/.jobagent folder."""
    driver = _load_driver()
    calls: list[list[str]] = []

    class Stop(Exception):
        pass

    def fake_run_cli(args: list[str]):
        calls.append(args)
        raise Stop

    monkeypatch.setattr(driver, "run_cli", fake_run_cli)
    monkeypatch.setattr(driver.tempfile, "mkdtemp", lambda **_: str(tmp_path))
    with pytest.raises(Stop):
        driver.main()  # first leg: learn
    with pytest.raises(Stop):
        driver.replay("http://x/", tmp_path, "family", "label")
    assert len(calls) == 2
    for args in calls:
        assert args[args.index("--profile") + 1] == str(REPO / "test_data" / "profile.json")
