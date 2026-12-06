"""python -m jobagent.apply <url> — the one command: replay a known family, learn an unknown one.

The OpenAI SDK is mocked at the boundary; the browser is real headless chromium on
localhost only.
"""

from __future__ import annotations

import json
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import uvicorn

from jobagent import apply, config
from jobagent.browser.session import BrowserSession
from jobagent.llm.client import LLMClient
from jobagent.llm.meter import Meter
from jobagent.recorder import PlaybookBuilder, PlaybookStore, ats_family
from mock_ats.app import app as mock_app

PRICING = {
    "gpt-4o-mini": {"input_per_1m": 0.15, "output_per_1m": 0.60},
    "gpt-4o": {"input_per_1m": 2.5, "output_per_1m": 10.0},
}
PROFILE_ARGS = ["--profile", str(config.TEST_PROFILE_PATH)]
PAGE = """<!doctype html><html><head><title>Job Application for Data Engineer at Initech</title></head><body><form>
  <label for="full_name">Full name</label>
  <input id="full_name" name="full_name" type="text" required>
  <label for="why">Why this role?</label>
  <textarea id="why" name="why"></textarea>
  <button type="submit">Submit application</button>
</form></body></html>"""
# a required file field no playbook step covers: replay cannot fill it
BROKEN_PAGE = PAGE.replace("<button", '<label for="cv">Portfolio</label><input id="cv" type="file" required><button')
LEARN_SCRIPT = [
    json.dumps({"action": "fill_text", "field": "Full name", "value": "Jordan Example"}),
    json.dumps({"action": "click", "field": "Submit application"}),
]


@pytest.fixture
def serve(tmp_path: Path):
    servers = []

    def _serve(page: str) -> str:
        site = tmp_path / f"site{len(servers)}"
        site.mkdir()
        (site / "index.html").write_text(page, encoding="utf-8")
        server = ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(site)))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_address[1]}/index.html"

    yield _serve
    for server in servers:
        server.shutdown()


@pytest.fixture
def llm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Scripted learn SDK + a temp meter. `llm.learns` counts learn runs; an empty script means none may happen."""

    class Fake:
        def __init__(self) -> None:
            self.script: list[str] = []
            self.learns = 0
            self.meter_path = tmp_path / "tokens.jsonl"

        def create(self, **_kwargs):
            assert self.script, "unexpected LLM call"
            print("<<LLM CALL>>")
            return MagicMock(
                usage=MagicMock(prompt_tokens=100, completion_tokens=50),
                choices=[MagicMock(message=MagicMock(content=self.script.pop(0)))],
            )

        def client(self, meter: Meter | None = None, *, run_id: str = "") -> LLMClient:
            self.learns += 1
            sdk = MagicMock()
            sdk.chat.completions.create.side_effect = self.create
            return LLMClient(meter=meter, run_id=run_id, sdk=sdk)

        def purposes(self) -> list[str]:
            if not self.meter_path.exists():
                return []
            return [json.loads(line)["purpose"] for line in self.meter_path.read_text().splitlines()]

    fake = Fake()
    monkeypatch.setattr(apply, "Meter", lambda: Meter(path=fake.meter_path, pricing=PRICING))
    monkeypatch.setattr(apply, "LLMClient", fake.client)

    def no_replay_call(*_args, **_kwargs):
        pytest.fail("replay tried to call the model")

    monkeypatch.setattr(apply, "make_ask", lambda *_args: no_replay_call)
    monkeypatch.setattr(apply, "make_repair", lambda **_kwargs: no_replay_call)
    return fake


def _run(url: str, store: Path, *extra: str) -> int:
    return apply.main([url, "--store-root", str(store), *PROFILE_ARGS, *extra])


def _family(url: str) -> str:
    with BrowserSession(expected_domain="127.0.0.1") as session:
        session.goto(url)
        return ats_family(url, session.snapshot())


def _seed(url: str, store: Path, profile_id: str | None = None) -> Path:
    if profile_id is None:
        profile_id = config.profile_fingerprint(config.load_profile(config.TEST_PROFILE_PATH))
    builder = PlaybookBuilder(_family(url), profile_id)
    builder.record_success(
        field="Full name",
        action="fill_text",
        value="Jordan Example",
        selector='[id="full_name"]',
        selector_type="css",
        verified=True,
    )
    return PlaybookStore(root=store).save(builder.build())


def test_unknown_family_prints_the_cost_learns_once_then_replays(tmp_path: Path, serve, llm, capsys) -> None:
    url = serve(PAGE)
    llm.script = list(LEARN_SCRIPT)
    assert _run(url, tmp_path / "store") == 0
    out = capsys.readouterr().out
    assert llm.learns == 1
    assert out.index("$0.002157") < out.index("<<LLM CALL>>")  # the cost is announced before any call
    assert out.index("playbook saved") < out.index("--- replay")
    assert llm.purposes() == ["step-decision", "step-decision"]


def test_known_family_replays_without_learning(tmp_path: Path, serve, llm, capsys) -> None:
    url = serve(PAGE)
    _seed(url, tmp_path / "store")
    assert _run(url, tmp_path / "store") == 0
    out = capsys.readouterr().out
    assert llm.learns == 0 and llm.purposes() == []
    assert "--- replay" in out and "Expected learn cost" not in out
    assert "Full name: fill_text='Jordan Example' [playbook]" in out


def test_failed_replay_reports_and_stops_without_learning(tmp_path: Path, serve, llm, capsys) -> None:
    url = serve(BROKEN_PAGE)
    saved = _seed(url, tmp_path / "store")
    before = saved.read_bytes()
    assert _run(url, tmp_path / "store") == 1
    out = capsys.readouterr().out
    assert llm.learns == 0 and llm.purposes() == []
    assert "UNFILLED: Portfolio" in out and "--relearn" in out
    assert saved.read_bytes() == before


def test_relearn_learns_exactly_once_and_replaces_the_playbook(tmp_path: Path, serve, llm, capsys) -> None:
    url = serve(PAGE)
    saved = _seed(url, tmp_path / "store")
    data = json.loads(saved.read_text())
    data["steps"].append({**data["steps"][0], "field": "Stale field"})
    saved.write_text(json.dumps(data))
    llm.script = list(LEARN_SCRIPT)
    assert _run(url, tmp_path / "store", "--relearn") == 0
    assert llm.learns == 1
    assert "Stale field" not in saved.read_text()


def test_replay_failing_after_relearn_does_not_learn_again(tmp_path: Path, serve, llm, monkeypatch) -> None:
    url = serve(PAGE)
    _seed(url, tmp_path / "store")
    failed = apply.ReplayResult("family", (), ("boom",), ())
    monkeypatch.setattr(apply, "replay_once", lambda *args, **kwargs: failed)
    llm.script = list(LEARN_SCRIPT)
    assert _run(url, tmp_path / "store", "--relearn") == 1
    assert llm.learns == 1


def test_failed_learn_saves_nothing_and_skips_replay(tmp_path: Path, serve, llm, capsys) -> None:
    url = serve(PAGE)
    llm.script = ["not json", "not json", "not json", "not json"]
    assert _run(url, tmp_path / "store") == 1
    out = capsys.readouterr().out
    assert llm.learns == 1
    assert "playbook not saved" in out and "--- replay" not in out
    assert not (tmp_path / "store" / "playbooks").exists()


def test_playbook_of_another_profile_is_not_replayed_or_relearned(tmp_path: Path, serve, llm, capsys) -> None:
    url = serve(PAGE)
    _seed(url, tmp_path / "store", profile_id="someone-else")
    assert _run(url, tmp_path / "store") == 1
    out = capsys.readouterr().out
    assert llm.learns == 0
    assert "different or unrecorded profile" in out and "--relearn" in out


@pytest.mark.parametrize(
    ("url", "title", "expected"),
    [
        (
            "https://job-boards.greenhouse.io/affirm/jobs/1",
            "Job Application for Software Engineer II, Full Stack at Affirm",
            ("Software Engineer II, Full Stack", "Affirm"),
        ),
        ("https://jobs.lever.co/acme-labs/1", "Acme Labs - Backend Engineer", ("Backend Engineer", "Acme Labs")),
        ("https://careers.initech.com/jobs/1", "Data Engineer at Initech", ("Data Engineer", "Initech")),
        ("https://www.initech.co.uk/jobs/1", "Open positions", ("", "Initech")),
        ("https://careers.initech.com/jobs/1", "Careers at Initech", ("", "Initech")),
        # an ATS host never names the company
        ("https://job-boards.greenhouse.io/affirm/jobs/1", "Apply", ("", "Affirm")),
        ("http://127.0.0.1:8000/", "Apply — Mock ATS", ("", "")),
        # " at " inside the role: the company is what follows the last one
        ("https://careers.initech.com/jobs/1", "Engineer at Scale at Initech", ("Engineer at Scale", "Initech")),
        (
            "https://careers.initech.com/jobs/1",
            "Engineer at Scale at Initech | Careers",
            ("Engineer at Scale", "Initech"),
        ),
        (
            "https://job-boards.greenhouse.io/affirm/jobs/1",
            "Job Application for Engineer at Scale at Affirm",
            ("Engineer at Scale", "Affirm"),
        ),
        # only lever.co itself uses the Lever title shape, not a look-alike host
        ("https://notlever.co/jobs/1", "Initech - Backend Engineer", ("", "Notlever")),
    ],
)
def test_role_and_company_come_from_title_and_url(url: str, title: str, expected: tuple[str, str]) -> None:
    context = apply.derive_context(url, title)
    assert (context["role"], context["company"]) == expected


def test_overrides_win_over_derived_role_and_company() -> None:
    context = apply.derive_context(
        "https://careers.initech.com/", "Data Engineer at Initech", role="Chef", company="Globex"
    )
    assert context == {"role": "Chef", "company": "Globex"}


def test_derived_context_reaches_the_templates(tmp_path: Path, serve, llm, capsys) -> None:
    url = serve(PAGE.replace('<textarea id="why" name="why">', '<textarea id="why" name="why" required>'))
    _seed(url, tmp_path / "store")
    assert _run(url, tmp_path / "store", "--company", "Globex") == 0
    assert "about the Data Engineer role at Globex" in capsys.readouterr().out


def test_mock_is_refused_off_localhost(tmp_path: Path, llm, capsys) -> None:
    with pytest.raises(SystemExit) as excinfo:
        _run("https://job-boards.greenhouse.io/affirm/jobs/1", tmp_path / "store", "--mock")
    assert excinfo.value.code == 2
    assert "localhost" in capsys.readouterr().err


def test_leaving_the_domain_is_reported_not_raised(tmp_path: Path, llm, capsys, monkeypatch) -> None:
    def redirected(self, url: str) -> None:
        raise apply.RunLimitExceeded("domain check", observed="elsewhere.example", limit="127.0.0.1")

    monkeypatch.setattr(BrowserSession, "goto", redirected)
    assert _run("http://127.0.0.1:1/", tmp_path / "store") == 1
    assert "domain check" in capsys.readouterr().out


def test_missing_profile_is_one_clear_error(tmp_path: Path, monkeypatch, capsys) -> None:
    expected = tmp_path / ".jobagent" / "profile.json"
    monkeypatch.setattr(config, "DEFAULT_PROFILE_PATH", expected)
    with pytest.raises(SystemExit):
        apply.main(["http://127.0.0.1:1/"])
    assert str(expected) in capsys.readouterr().err


@pytest.fixture
def mock_url():
    mock_app.state.submissions.clear()
    server = uvicorn.Server(uvicorn.Config(mock_app, host="127.0.0.1", port=0, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started
    yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}/"
    server.should_exit = True
    thread.join(timeout=5)
    mock_app.state.submissions.clear()


def _mock_learn_script() -> list[str]:
    resume = str(config.TEST_PROFILE_PATH.parent / "resume.pdf")
    question = "Are you authorized to work in the United States?"
    fills = [
        ("fill_text", "Full name", "Jordan Example"),
        ("fill_text", "Email", "jordan.example@example.com"),
        ("fill_text", "Phone", "(555) 123-4567"),
        ("fill_text", "City", "Springfield"),
        ("upload_file", "Resume", resume),
        ("check", question, "Yes"),
        ("fill_text", "Why do you want to work here?", "Because."),
    ]
    script = [json.dumps({"action": a, "field": f, "value": v}) for a, f, v in fills]
    return [*script, json.dumps({"action": "click", "field": "Submit application"})]


def test_mock_path_learns_fill_only_replays_and_submits_once(tmp_path: Path, mock_url: str, llm, capsys) -> None:
    llm.script = _mock_learn_script()

    company = ["--company", "Globex"]  # the mock page names no company; the free-text answer needs one
    assert _run(mock_url, tmp_path / "store", "--mock", *company) == 0
    assert len(mock_app.state.submissions) == 1  # learn is fill-only; only the replay submits
    out = capsys.readouterr().out
    assert "success gate: ok=True" in out
    assert "join Globex" in mock_app.state.submissions[0]["why_this_role"]  # the template, not the learned text
    assert "Because." not in next((tmp_path / "store" / "playbooks").glob("*.json")).read_text()

    # second run, same family: zero learn calls, one more POST
    assert _run(mock_url, tmp_path / "store", "--mock", *company) == 0
    assert llm.learns == 1
    assert len(mock_app.state.submissions) == 2


def test_missing_company_leaves_the_text_empty_and_says_what_to_pass(
    tmp_path: Path, mock_url: str, llm, capsys
) -> None:
    llm.script = _mock_learn_script()
    assert _run(mock_url, tmp_path / "store", "--mock") == 1
    out = capsys.readouterr().out
    assert "UNFILLED: Why do you want to work here?" in out
    assert "--company" in out
    assert mock_app.state.submissions == []  # nothing is submitted with an empty required answer


def test_apply_writes_a_manifest_row_per_leg_beside_the_meter(tmp_path: Path, mock_url: str, llm) -> None:
    llm.script = _mock_learn_script()
    assert _run(mock_url, tmp_path / "store", "--mock", "--company", "Globex") == 0
    rows = [json.loads(line) for line in (llm.meter_path.parent / "manifests.jsonl").read_text().splitlines()]
    assert [(row["agent"], row["leg"], row["ok"]) for row in rows] == [
        ("ours", "learn", True),
        ("ours", "replay", True),
    ]
    assert all(row["job"] == mock_url and row["wall_seconds"] > 0 for row in rows)
    assert rows[0]["run_id"] != rows[1]["run_id"]


def test_apply_prints_and_records_how_many_required_fields_the_replay_filled(
    tmp_path: Path, mock_url: str, llm, capsys
) -> None:
    # Task 38: the transfer table reports required fields filled of total for every replay
    llm.script = _mock_learn_script()
    assert _run(mock_url, tmp_path / "store", "--mock", "--company", "Globex") == 0
    out = capsys.readouterr().out
    rows = [json.loads(line) for line in (llm.meter_path.parent / "manifests.jsonl").read_text().splitlines()]
    learn, replay = rows
    assert replay["required_total"] > 0 and replay["required_filled"] == replay["required_total"]
    assert f"required fields: {replay['required_total']} of {replay['required_total']} filled" in out
    assert learn["required_total"] is None and learn["required_filled"] is None  # not measured on that leg


def test_a_run_limit_stop_during_replay_still_writes_its_manifest_row(
    tmp_path: Path, mock_url: str, llm, monkeypatch: pytest.MonkeyPatch
) -> None:
    from jobagent.validation.retry import RunLimitExceeded

    llm.script = _mock_learn_script()
    assert _run(mock_url, tmp_path / "store", "--mock", "--company", "Globex") == 0  # learn it, so the next run replays

    def over_budget(*_args, **_kwargs):
        raise RunLimitExceeded("max_tokens", observed=999, limit=100)

    monkeypatch.setattr(apply, "replay_once", over_budget)
    assert _run(mock_url, tmp_path / "store", "--mock", "--company", "Globex") == 1
    rows = [json.loads(line) for line in (llm.meter_path.parent / "manifests.jsonl").read_text().splitlines()]
    last = rows[-1]
    assert (last["agent"], last["leg"], last["ok"]) == ("ours", "replay", False)
    assert last["failed_checks"] == ["run_limit:max_tokens"]
