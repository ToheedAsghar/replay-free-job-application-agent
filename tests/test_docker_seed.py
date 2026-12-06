"""The Docker smoke run replays a committed seed playbook; it must stay in step with the test profile and mock form.

If this fails, regenerate the seed: `PYTHONPATH=. python docker/make_seed.py`.
"""

from __future__ import annotations

import shutil
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from jobagent import apply, config
from jobagent.llm.meter import Meter
from mock_ats.app import app as mock_app

SEED = Path(__file__).resolve().parent.parent / "docker" / "seed"


@pytest.fixture
def mock_url():
    mock_app.state.submissions.clear()
    server = uvicorn.Server(uvicorn.Config(mock_app, host="127.0.0.1", port=0, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started
    yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}/"
    server.should_exit = True
    mock_app.state.submissions.clear()


def test_seed_replays_with_zero_model_calls(tmp_path: Path, mock_url: str, monkeypatch, capsys) -> None:
    monkeypatch.chdir(config.REPO_ROOT)  # the seed keeps the resume path relative, as the container sees it
    store = tmp_path / "store"
    shutil.copytree(SEED, store)
    meter_path = tmp_path / "tokens.jsonl"
    monkeypatch.setattr(apply, "Meter", lambda: Meter(path=meter_path))

    def no_model(*_args, **_kwargs):
        pytest.fail("the seeded replay called the model")

    monkeypatch.setattr(apply, "LLMClient", no_model)
    monkeypatch.setattr(apply, "make_ask", lambda *_args: no_model)
    monkeypatch.setattr(apply, "make_repair", lambda **_kwargs: no_model)

    args = [mock_url, "--mock", "--company", "Globex", "--profile", str(config.TEST_PROFILE_PATH)]
    assert apply.main([*args, "--store-root", str(store)]) == 0
    assert "success gate: ok=True" in capsys.readouterr().out
    assert len(mock_app.state.submissions) == 1
    assert not meter_path.exists() or meter_path.read_text() == ""


def test_seed_has_no_machine_specific_path() -> None:
    for playbook in SEED.rglob("*.json"):
        assert str(config.REPO_ROOT) not in playbook.read_text(encoding="utf-8")
