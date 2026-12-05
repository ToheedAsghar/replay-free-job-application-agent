"""The user's profile folder stays private.

No LLM prompt carries the full resume path (it reveals the username), and the only
file that may be uploaded is the resume the profile names — profile.json, with the
sensitive answers, sits right beside it. SDK mocked; browser on localhost only.
"""

from __future__ import annotations

import json
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from jobagent import config
from jobagent.baseline import agent_a
from jobagent.browser.session import BrowserSession
from jobagent.llm.client import LLMClient
from jobagent.llm.meter import Meter
from jobagent.recorder import PlaybookBuilder, PlaybookStore, ats_family
from jobagent.replay import __main__ as replay_cli
from jobagent.replay.executor import ReplayExecutor
from jobagent.replay.templates import FreeTextTemplates

TEST_PRICING = {"gpt-4o-mini": {"input_per_1m": 0.15, "output_per_1m": 0.60}}
USER = "secretuser"
PAGE = """<!doctype html><html><body><form>
  <label for="resume">Resume</label>
  <input id="resume" name="resume" type="file" aria-required="true">
  <button type="submit">Submit application</button>
</form></body></html>"""


@pytest.fixture
def profile_path(tmp_path: Path) -> Path:
    folder = tmp_path / USER / ".jobagent"
    folder.mkdir(parents=True)
    path = folder / "profile.json"
    path.write_text(config.TEST_PROFILE_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    (folder / "resume.pdf").write_bytes(b"%PDF-1.4")
    return path


@pytest.fixture
def url(tmp_path: Path):
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text(PAGE, encoding="utf-8")
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(site)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/index.html"
    server.shutdown()


def _client(tmp_path: Path, contents: list[str]) -> tuple[LLMClient, MagicMock]:
    sdk = MagicMock()
    sdk.chat.completions.create.side_effect = [
        MagicMock(
            usage=MagicMock(prompt_tokens=100, completion_tokens=50),
            choices=[MagicMock(message=MagicMock(content=content))],
        )
        for content in contents
    ]
    meter = Meter(path=tmp_path / "tokens.jsonl", pricing=TEST_PRICING)
    return LLMClient(meter=meter, run_id="privacy", sdk=sdk), sdk


def _prompts(sdk: MagicMock) -> list[str]:
    return [
        "\n".join(message["content"] for message in call.kwargs["messages"])
        for call in sdk.chat.completions.create.call_args_list
    ]


def _upload(value: str) -> str:
    return json.dumps({"action": "upload_file", "field": "Resume", "value": value})


SUBMIT = json.dumps({"action": "click", "field": "Submit application"})


def test_ask_prompt_names_only_the_resume_file(profile_path: Path) -> None:
    profile = config.load_profile(profile_path)
    resume = profile["standard"]["resume_path"]
    content = replay_cli._ask_messages("Anything else?", profile, feedback=f"V1: upload file missing: {resume!r}")[0][
        "content"
    ]
    assert '"resume_path": "resume.pdf"' in content
    assert USER not in content
    assert profile["standard"]["resume_path"] == resume  # the caller's profile is not rewritten


def test_baseline_a_prompts_never_carry_the_resume_folder(tmp_path: Path, profile_path: Path, url: str) -> None:
    """The model sees and answers with the bare file name; code maps it to the real file."""
    client, sdk = _client(tmp_path, [_upload("resume.pdf"), SUBMIT])
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
        agent = agent_a.BaselineA(client=client, session=session, profile=config.load_profile(profile_path))
        gate = agent.run(url)
    assert gate.ok, gate.failed_checks
    prompts = _prompts(sdk)
    assert len(prompts) == 2  # the second one reports the field as already filled
    assert all("resume.pdf" in prompt and USER not in prompt for prompt in prompts)


def test_baseline_a_retry_feedback_never_carries_the_resume_folder(profile_path: Path) -> None:
    profile = config.load_profile(profile_path)
    agent = agent_a.BaselineA(client=MagicMock(), session=MagicMock(), profile=profile)
    resume = profile["standard"]["resume_path"]
    messages = agent._messages({}, {"Resume": resume}, "next", f"V2: intended {resume!r}")
    assert all(USER not in message["content"] for message in messages)


def test_baseline_a_refuses_to_upload_the_profile_file(tmp_path: Path, profile_path: Path, url: str) -> None:
    bad = _upload(str(profile_path))
    client, _ = _client(tmp_path, [bad, bad])
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
        agent = agent_a.BaselineA(client=client, session=session, profile=config.load_profile(profile_path))
        agent.max_steps = 1
        gate = agent.run(url)
        assert session.page.input_value("#resume") == ""
    assert not gate.ok


def test_replay_runner_refuses_a_recorded_upload_of_another_file(
    tmp_path: Path, profile_path: Path, url: str, capsys
) -> None:
    with BrowserSession(expected_domain="127.0.0.1") as session:
        session.goto(url)
        family = ats_family(url, session.snapshot())
    builder = PlaybookBuilder(family)
    builder.record_success(
        field="Resume",
        action="upload_file",
        value=str(profile_path),
        selector='[id="resume"]',
        selector_type="css",
        verified=True,
    )
    store_root = tmp_path / "store"
    PlaybookStore(root=store_root).save(builder.build())

    code = replay_cli.main([url, "--store-root", str(store_root), "--no-ask", "--profile", str(profile_path)])
    out = capsys.readouterr().out
    assert code == 1
    assert "not the profile's resume" in out
    assert "upload_file=" not in out


def test_replay_executor_uploads_the_allowed_resume(tmp_path: Path, profile_path: Path, url: str) -> None:
    profile = config.load_profile(profile_path)
    resume = Path(profile["standard"]["resume_path"])
    with BrowserSession(expected_domain="127.0.0.1") as session:
        session.goto(url)
        family = ats_family(url, session.snapshot())
        builder = PlaybookBuilder(family)
        builder.record_success(
            field="Resume",
            action="upload_file",
            value=str(resume),
            selector='[id="resume"]',
            selector_type="css",
            verified=True,
        )
        store = PlaybookStore(root=tmp_path / "store")
        store.save(builder.build())
        executor = ReplayExecutor(
            session=session, store=store, templates=FreeTextTemplates(profile["templates"]), allowed_uploads=[resume]
        )
        result = executor.run(url)
    assert result.ok, (result.failed, result.unfilled)


def test_agent_a_cli_records_the_upload_from_the_profile_folder(
    tmp_path: Path, profile_path: Path, url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = _client(tmp_path, [_upload("resume.pdf"), SUBMIT])
    monkeypatch.setattr(agent_a, "LLMClient", lambda meter=None, run_id="": client)
    store_root = tmp_path / "store"
    code = agent_a.main([url, "--record", "--store-root", str(store_root), "--profile", str(profile_path)])
    assert code == 0
    saved = next((store_root / "playbooks").glob("*.json"))
    assert json.loads(saved.read_text())["steps"][0]["value"] == str(profile_path.parent / "resume.pdf")


@pytest.mark.parametrize("entry_point", [agent_a.main, replay_cli.main])
def test_cli_missing_default_profile_is_one_clear_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, entry_point
) -> None:
    expected = tmp_path / ".jobagent" / "profile.json"
    monkeypatch.setattr(config, "DEFAULT_PROFILE_PATH", expected)
    with pytest.raises(SystemExit) as excinfo:
        entry_point(["http://127.0.0.1:1/"])
    assert excinfo.value.code == 2
    assert str(expected) in capsys.readouterr().err
